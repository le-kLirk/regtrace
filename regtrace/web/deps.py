"""Shared helpers for all web pages: templates, the signed-in user and their team."""
from pathlib import Path

from fastapi import Depends, Request
from fastapi.templating import Jinja2Templates
from sqlalchemy import select
from sqlalchemy.orm import Session

from regtrace.db import get_db
from regtrace.models import Membership, Team, User
from regtrace.web import case_status, local_time

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
templates.env.filters["local"] = local_time.show  # {{ some_time | local }} shows Malaysia time
# Open, checking, fixed or closed, and how many cases of each every repository has
templates.env.globals.update(case_group=case_status.group_of, case_counts=case_status.case_counts)


class LoginRequired(Exception):
    """Raised when a page needs a signed-in user. app.py turns it into a redirect to /login."""


def current_user_or_none(request: Request, db: Session = Depends(get_db)) -> User | None:
    user_id = request.session.get("user_id")
    return db.get(User, user_id) if user_id else None


def current_user(user: User | None = Depends(current_user_or_none)) -> User:
    if user is None:
        raise LoginRequired()
    return user


def team_of(db: Session, user: User) -> Team | None:
    """The team (and so the repository) the user is looking at now: the one picked in the sidebar.
    A user can be in several teams, one per repository, so every screen works on this one."""
    return user.active_team()


def team_for_repo(user: User, repo_id: int) -> Team | None:
    """The user's team that owns this repository, or None when the user is not in that team."""
    for team in user.teams():
        if team.repository is not None and team.repository.id == repo_id:
            return team
    return None


def select_team(db: Session, user: User, team: Team) -> None:
    """Open this team's repository in the sidebar. It stays selected until the user picks another."""
    if user.selected_team_id != team.id:
        user.selected_team_id = team.id
        db.commit()


def is_leader(db: Session, user: User, team: Team | None) -> bool:
    if team is None:
        return False
    m = db.scalars(select(Membership).where(Membership.user_id == user.id, Membership.team_id == team.id)).first()
    return m is not None and m.role == "leader"


def render(request: Request, name: str, user: User | None, **context):
    """Render a page. Every page gets `user` and an optional `msg` (shown as a notice at the top)."""
    context.update(user=user, msg=request.query_params.get("msg"))
    return templates.TemplateResponse(request, name, context)
