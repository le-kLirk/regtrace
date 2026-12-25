"""Connect Repository, Team Settings and Profile."""
import re
from urllib.parse import quote_plus

import httpx
from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from regtrace import github_app, secret_box
from regtrace.db import get_db
from regtrace.models import Membership, Repository, Team, User
from regtrace.pipeline import notifier
from regtrace.web import past_cases, repo_removal
from regtrace.web.deps import current_user, is_leader, render, select_team, team_of

router = APIRouter()


@router.get("/repos/connect")
def connect_repo_page(request: Request, user=Depends(current_user), db: Session = Depends(get_db)):
    team = team_of(db, user)
    return render(request, "connect_repo.html", user, team=team, repo=team.repository if team else None)


REPO_NAME = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")
BRANCH_NAME = re.compile(r"[A-Za-z0-9_./-]+")


def clean_repo_name(text: str) -> str:
    """Accept "owner/name" or a GitHub link like https://github.com/owner/name.git"""
    name = text.strip().removeprefix("https://").removeprefix("http://").removeprefix("github.com/")
    return name.rstrip("/").removesuffix(".git")


@router.post("/repos/connect")
def connect_repo(
    user=Depends(current_user),
    full_name: str = Form(""),
    branch: str = Form("main"),
    db: Session = Depends(get_db),
):
    def back(msg):
        return RedirectResponse(f"/repos/connect?msg={quote_plus(msg)}", status_code=303)

    # 1. Check what was typed
    full_name, branch = clean_repo_name(full_name), branch.strip()
    if not REPO_NAME.fullmatch(full_name):
        return back("Enter the repository as owner/name, for example my-team/library-app")
    if not BRANCH_NAME.fullmatch(branch) or ".." in branch:
        return back("That is not a valid branch name")

    # 2. Is this a repository the user is already in? Then only the leader may change its branch.
    #    A repository the user has not connected yet becomes a new team, so a user can have several.
    team = next((t for t in user.teams() if t.repository and t.repository.full_name.lower() == full_name.lower()), None)
    if team is not None and not is_leader(db, user, team):
        return back("Only the team leader can change the repository")
    other = db.scalars(select(Repository).where(Repository.full_name.ilike(full_name))).first()
    if other is not None and team is None:
        return back(f"{full_name} is already connected by another team")

    # 3. Ask GitHub (through our app) whether we can read it
    try:
        contributors = github_app.check_repository(full_name, branch)
    except github_app.GitHubAppError as problem:
        return back(str(problem))
    except httpx.HTTPError:
        return back("Could not reach GitHub. Please try again.")

    # 4. New repository: a new team with the current user as leader. Known repository: update its branch.
    if team is None:
        team = Team(name=full_name.split("/")[1], leader_id=user.id)
        db.add(team)
        db.flush()
        db.add(Membership(user_id=user.id, team_id=team.id, role="leader"))
        repo = Repository(team_id=team.id, full_name=full_name, branch=branch)
        db.add(repo)
        db.flush()
        past_cases.queue_load(db, repo.id)  # Also show what broke before today
    elif (team.repository.full_name, team.repository.branch) != (full_name, branch):
        team.repository.full_name, team.repository.branch = full_name, branch
        team.repository.last_checked_sha = team.repository.etag = None  # start from the branch's latest commit
    team.repository.missing_on_github = False  # GitHub just answered for it
    user.selected_team_id = team.id  # the sidebar opens the repository that was just connected

    # 5. Contributors become members. Someone who has not signed in yet gets a user row from their GitHub ID;
    #    when they sign in later, sign-in finds that row by the same ID.
    added = 0
    for person in contributors:
        member = db.scalars(select(User).where(User.github_id == person["id"])).first()
        if member is None:
            member = User(github_id=person["id"], login=person["login"], commit_emails=[])
            db.add(member)
            db.flush()
        already = db.scalars(select(Membership).where(
            Membership.user_id == member.id, Membership.team_id == team.id)).first()
        if already is None:
            db.add(Membership(user_id=member.id, team_id=team.id, role="member"))
            added += 1
    db.commit()
    return back(f"Connected {full_name}, branch {branch}. {added} contributor(s) added to the team.")


# The pages the sidebar may send the user back to after picking a repository (nothing else, so no open redirect)
SIDEBAR_PAGES = ("/cases", "/dashboard", "/report", "/repos/connect", "/team/settings", "/profile")


@router.post("/repos/select")
def select_repo(team_id: int = Form(0), page: str = Form("/cases"),
                user=Depends(current_user), db: Session = Depends(get_db)):
    """The sidebar. Open another repository the user has connected, then show the same screen for it."""
    team = next((t for t in user.teams() if t.id == team_id and t.repository), None)
    if team is None:
        return RedirectResponse(f"/cases?msg={quote_plus('That repository is not in your list')}", status_code=303)
    select_team(db, user, team)
    return RedirectResponse(page if page in SIDEBAR_PAGES else "/cases", status_code=303)


@router.post("/repos/remove")
def remove_repo(team_id: int = Form(0), user=Depends(current_user), db: Session = Depends(get_db)):
    """The leader takes a repository out of RegTrace, with its cases. Nothing changes on GitHub."""
    def back(msg):
        return RedirectResponse(f"/cases?msg={quote_plus(msg)}", status_code=303)

    team = next((t for t in user.teams() if t.id == team_id and t.repository), None)
    if team is None:
        return back("That repository is not in your list")
    if not is_leader(db, user, team):
        return back("Only the team leader can remove a repository")
    if repo_removal.being_checked(db, team.repository.id):
        return back("RegTrace is still checking this repository. Try again in a few minutes.")
    name = team.repository.full_name
    repo_removal.remove(db, team)
    return back(f"{name} was removed from RegTrace. Nothing changed on GitHub.")


# A Discord webhook link: https://discord.com/api/webhooks/<channel webhook id>/<secret token>
DISCORD_WEBHOOK = re.compile(
    r"https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/api/webhooks/\d{17,20}/[A-Za-z0-9_-]{30,100}")


def back_to_settings(msg: str) -> RedirectResponse:
    return RedirectResponse(f"/team/settings?msg={quote_plus(msg)}", status_code=303)


@router.get("/team/settings")
def team_settings_page(request: Request, user=Depends(current_user), db: Session = Depends(get_db)):
    team = team_of(db, user)
    # Say where the saved link posts to, and which of the user's other repositories post there too
    link = notifier.webhook_of(team) if team else None
    discord = notifier.webhook_info(link) if link else None
    shared_with = [t.repository.full_name for t in user.teams()
                   if link and t.id != team.id and t.repository and notifier.webhook_of(t) == link]
    return render(request, "team_settings.html", user, team=team, leader=is_leader(db, user, team),
                  webhook_saved=bool(team and team.webhook_url), discord=discord, shared_with=shared_with)


@router.post("/team/settings")
def save_team_settings(
    user=Depends(current_user),
    webhook_url: str = Form(""),
    tagging_enabled: str = Form(""),
    remove_webhook: str = Form(""),
    db: Session = Depends(get_db),
):
    team = team_of(db, user)
    if team is None:
        return back_to_settings("Connect a repository first")
    if not is_leader(db, user, team):
        return back_to_settings("Only the team leader can change these settings")

    # 1. The webhook link: a new one replaces the old one, empty keeps the old one
    link = webhook_url.strip()
    if link:
        if not DISCORD_WEBHOOK.fullmatch(link):
            return back_to_settings("That is not a Discord webhook link. Nothing was saved.")
        team.webhook_url = secret_box.encrypt(link)  # only the encrypted text is stored
    elif remove_webhook:
        team.webhook_url = None

    # 2. Mentions on or off (an unticked checkbox sends nothing)
    team.tagging_enabled = tagging_enabled == "on"
    db.commit()
    return back_to_settings("Team settings saved")


@router.post("/team/settings/test")
def send_test_message(user=Depends(current_user), db: Session = Depends(get_db)):
    """Posts a short test message to the team's Discord channel, so the leader can see the link works."""
    team = team_of(db, user)
    if team is None or not is_leader(db, user, team):
        return back_to_settings("Only the team leader can send a test message")
    result = notifier.send_test_message(team)
    if result.sent:
        return back_to_settings("Test message sent. Check your Discord channel.")
    return back_to_settings(f"Test message not sent: {result.error}")


@router.post("/team/members/{user_id}/remove")
def remove_member(user_id: int, user=Depends(current_user), db: Session = Depends(get_db)):
    """The leader removes someone who is not really in the team."""
    team = team_of(db, user)
    if team is None or not is_leader(db, user, team):
        return back_to_settings("Only the team leader can remove members")
    if user_id == user.id:
        return back_to_settings("The team leader cannot remove themselves")
    membership = db.scalars(select(Membership).where(
        Membership.user_id == user_id, Membership.team_id == team.id)).first()
    if membership is None:
        return back_to_settings("That person is not in this team")
    login = membership.user.login
    db.delete(membership)
    db.commit()
    return back_to_settings(f"{login} was removed from the team")


@router.get("/profile")
def profile_page(request: Request, user=Depends(current_user)):
    return render(request, "profile.html", user)


@router.post("/profile")
def save_profile(
    user=Depends(current_user),
    commit_emails: str = Form(""),
    discord_user_id: str = Form(""),
    db: Session = Depends(get_db),
):
    def back(msg):
        return RedirectResponse(f"/profile?msg={quote_plus(msg)}", status_code=303)

    # 1. Clean the emails: trim, lower case, skip blanks, drop repeats, keep order
    emails = []
    for line in commit_emails.splitlines():
        email = line.strip().lower()
        if email and email not in emails:
            emails.append(email)

    # 2. Every email must look like name@place.domain
    for email in emails:
        if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            return back(f"{email} is not a valid email")

    # 3. No email may belong to another user
    others = db.scalars(select(User).where(User.id != user.id)).all()
    for other in others:
        taken = {e.lower() for e in (other.commit_emails or [])}
        if taken & set(emails):
            return back("One of these emails belongs to another user")

    # 4. Discord ID: empty clears it, otherwise 17 to 20 digits only
    discord = discord_user_id.strip()
    if discord and not re.fullmatch(r"\d{17,20}", discord):
        return back("Discord ID must be 17 to 20 digits")

    # 5. Save to the signed-in user only
    me = db.get(User, user.id)
    me.commit_emails = emails
    me.discord_user_id = discord or None
    db.commit()
    return RedirectResponse("/profile?msg=Profile+saved", status_code=303)