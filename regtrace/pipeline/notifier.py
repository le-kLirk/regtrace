"""Step 8: Notifier.

Posts exactly one Discord message per confirmed case through the team's webhook, mentioning
only the author (Discord allowed_mentions), with @everyone, @here and links removed from AI
text. Retries up to 3 times.
"""
import re
import time

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from regtrace import secret_box
from regtrace.config import settings
from regtrace.models import Notification, RegressionCase, Team
from regtrace.pipeline.types import NotifyResult
from regtrace.states import CaseState

ATTEMPTS = 3          # retry a failed post up to three times
MAX_LENGTH = 1990     # Discord refuses messages over 2000 characters
pause = time.sleep    # tests replace this so they do not really wait


# --------------------------------------------------------------------------- sending

def send_once(link: str, payload: dict) -> httpx.Response:
    """One POST to the webhook. `wait=true` makes Discord answer with the message (and its ID)."""
    return httpx.post(link, params={"wait": "true"}, json=payload, timeout=10)


def post(link: str, content: str, mention: str | None = None) -> NotifyResult:
    """Post `content` with up to 3 attempts. Only the user ID in `mention` can be pinged, nobody else."""
    payload = {
        "content": content[:MAX_LENGTH],
        # parse=[] means Discord ignores every @everyone, @here, role and user mention in the text,
        # except the user IDs listed here
        "allowed_mentions": {"parse": [], "users": [mention] if mention else []},
    }
    error = "not sent"
    for attempt in range(1, ATTEMPTS + 1):
        try:
            reply = send_once(link, payload)
        except httpx.HTTPError as exc:
            error = f"Discord could not be reached ({type(exc).__name__})"
        else:
            if reply.status_code in (200, 204):
                data = reply.json() if reply.content else {}
                return NotifyResult(sent=True, message_id=str(data["id"]) if data.get("id") else None)
            error = f"Discord answered {reply.status_code}"
            if reply.status_code == 429:  # too many messages: Discord says how long to wait
                wait = float((reply.json() if reply.content else {}).get("retry_after", 2))
                pause(min(wait, 10))
                continue
            if reply.status_code < 500:  # e.g. 404 webhook deleted: trying again will not help
                break
        if attempt < ATTEMPTS:
            pause(2 ** (attempt - 1))  # wait 1 s, then 2 s
    return NotifyResult(sent=False, error=error)


def webhook_of(team: Team) -> str | None:
    return secret_box.decrypt(team.webhook_url)


def webhook_info(link: str) -> dict | None:
    """Where a webhook link posts to, for the Team Settings screen. Reading it posts nothing.

    Returns {"name": "RegTrace Hook", "channel_url": "https://discord.com/channels/<server>/<channel>"}, or None when
    Discord cannot be reached or the webhook was deleted. The link is secret, so nothing here prints it.
    """
    try:
        reply = httpx.get(link, timeout=4)  # short: the screen waits for this
        data = reply.json() if reply.status_code == 200 else None
    except (httpx.HTTPError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    server, channel = str(data.get("guild_id") or ""), str(data.get("channel_id") or "")
    known = server.isdigit() and channel.isdigit()
    return {"name": str(data.get("name") or "unnamed webhook"),
            "channel_url": f"https://discord.com/channels/{server}/{channel}" if known else None}


def short(sha: str | None) -> str:
    return (sha or "")[:7]


# --------------------------------------------------------------------------- the messages

def case_message(case: RegressionCase, mention: str | None) -> str:
    """Guilty commit, author, failing test, bug type, explanation, link to the case page.

    Everything that comes from student code or from the AI goes through sanitise(). Our own link is added after.
    """
    if mention:
        author = f"<@{mention}>"
    elif case.author is not None:
        author = sanitise(case.author.login, 100)
    else:
        author = sanitise(case.author_email or "unknown", 100)
    tests = ", ".join(f"`{sanitise(t, 200)}`" for t in case.test_ids[:3])
    if len(case.test_ids) > 3:
        tests += f" and {len(case.test_ids) - 3} more"
    lines = [
        f"**A test that used to pass now fails** in {sanitise(case.repository.full_name, 200)}",
        f"Guilty commit: `{short(case.culprit_sha)}` by {author}",
        f"Failing test: {tests}",
        f"Bug type: {(case.bug_type or 'unknown').replace('_', ' ')}",
    ]
    if case.explanation:
        lines.append(f"Why: {sanitise(case.explanation)}")
    else:
        lines.append("Why: the AI explanation was not available, so only the facts are shown.")
    lines.append(f"Details: {settings.base_url.rstrip('/')}/cases/{case.id}")
    return "\n".join(lines)


def team_message(case: RegressionCase) -> str:
    """Short message for a Flaky or Environment changed case, mentioning no student."""
    test = sanitise(case.test_ids[0], 200) if case.test_ids else "a test"
    if case.state == CaseState.ENV_DRIFT:
        reason = ("now also fails on the last good commit, so something outside the code changed "
                  "(for example the date or a library). Nobody is blamed.")
    else:
        reason = "passed and failed on the same commit when re-run, so it is flaky. Nobody is blamed."
    return (f"**Heads up** in {sanitise(case.repository.full_name, 200)}: `{test}` {reason}\n"
            f"Details: {settings.base_url.rstrip('/')}/cases/{case.id}")


# --------------------------------------------------------------------------- one message per case

def _send_for_case(db: Session, case: RegressionCase, content: str, mention: str | None) -> NotifyResult:
    """Shared by notify() and notify_team(): the Notification row makes sure a case gets only one message."""
    note = db.scalars(select(Notification).where(Notification.case_id == case.id)).first()
    if note is not None and note.status == "sent":
        return NotifyResult(sent=True, message_id=note.message_id)  # already sent: do nothing
    if note is None:
        note = Notification(case_id=case.id, attempts=0)
        db.add(note)

    link = webhook_of(case.repository.team)
    if not link:
        result = NotifyResult(sent=False, error="The team has no Discord webhook link (Team Settings)")
    else:
        result = post(link, content, mention)
        note.attempts = (note.attempts or 0) + 1
    note.status = "sent" if result.sent else "failed"
    note.message_id = result.message_id
    db.commit()
    return result


def notify(db: Session, case: RegressionCase) -> NotifyResult:
    """Must be safe to call twice: if the case already has a sent Notification row, do nothing."""
    team = case.repository.team
    mention = None
    if team.tagging_enabled and case.author is not None and case.author.discord_user_id:
        mention = case.author.discord_user_id  # only the author, only when the team allows it
    return _send_for_case(db, case, case_message(case, mention), mention)


def notify_team(db: Session, case: RegressionCase) -> NotifyResult:
    """Short message for a FLAKY or ENV_DRIFT case. Mentions nobody."""
    return _send_for_case(db, case, team_message(case), None)


def send_test_message(team: Team) -> NotifyResult:
    """The "Send test message" button on Team Settings. Not linked to a case; mentions nobody."""
    link = webhook_of(team)
    if not link:
        return NotifyResult(sent=False, error="Save a Discord webhook link first")
    repo = f" (repository {sanitise(team.repository.full_name, 200)})" if team.repository else ""
    return post(link, f"RegTrace test message: Discord is connected for team {sanitise(team.name, 100)}{repo}.")

def sanitise(text, limit=1500) -> str:
    """Clean text before it is posted to Discord."""
    if not text:
        return ""
    # Remove pings and mentions. Repeat, because removing one can join the pieces into another.
    found = 1
    while found:
        text, found = re.subn(r"@everyone|@here|<(?:@[!&]?|#)\d+>", "", text, flags=re.IGNORECASE)
    # Replace links, up to the next space.
    text = re.sub(r"(?:https?://|www\.)\S+", "[link removed]", text, flags=re.IGNORECASE)
    # Cut long text.
    if len(text) > limit:
        text = text[: limit - 3] + "..."
    return text
