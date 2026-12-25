"""Notifier: one Discord message per case, only the author mentioned, 3 attempts.

Discord is replaced by a fake send_once(), so nothing is really posted. The webhook link is made up.
"""
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from regtrace import secret_box
from regtrace.config import settings
from regtrace.models import Notification, RegressionCase, Team
from regtrace.pipeline import notifier
from regtrace.states import CaseState

FAKE_LINK = "https://discord.com/api/webhooks/123456789012345678/" + "a1B2_c3-" * 8
ALI_DISCORD = "100000000000000001"  # from regtrace/seed.py


class FakeDiscord:
    """Answers each post with the next status code in `codes` (the last one repeats). Records every payload."""

    def __init__(self, monkeypatch, codes=(200,), retry_after=0.1):
        self.codes, self.retry_after, self.payloads, self.waits = list(codes), retry_after, [], []
        monkeypatch.setattr(notifier, "send_once", self.send)
        monkeypatch.setattr(notifier, "pause", self.waits.append)

    def send(self, link, payload):
        assert link == FAKE_LINK
        self.payloads.append(payload)
        code = self.codes.pop(0) if len(self.codes) > 1 else self.codes[0]
        if code == "down":
            raise httpx.ConnectError("no network")
        body = {"id": "999"} if code == 200 else {"retry_after": self.retry_after} if code == 429 else {}
        return httpx.Response(code, json=body)


@pytest.fixture()
def case(db, monkeypatch):
    """The seeded NOTIFIED case by ali, with a webhook saved for the team and no message sent yet."""
    from regtrace.seed import seed
    seed(db)
    monkeypatch.setattr(settings, "base_url", "http://localhost:8000")
    team = db.scalars(select(Team).where(Team.name == "Sample Team")).one()
    team.webhook_url = secret_box.encrypt(FAKE_LINK)
    for note in db.scalars(select(Notification)).all():
        db.delete(note)
    db.commit()
    return db.scalars(select(RegressionCase).where(RegressionCase.state == CaseState.NOTIFIED)).first()


def test_message_has_everything_and_mentions_only_the_author(db, case, monkeypatch):
    discord = FakeDiscord(monkeypatch)
    result = notifier.notify(db, case)
    assert result.sent and result.message_id == "999"
    payload = discord.payloads[0]
    text = payload["content"]
    assert f"<@{ALI_DISCORD}>" in text
    assert case.culprit_sha[:7] in text and "test_fine_one_day_late" in text
    assert "condition changed" in text and "calculate_fine()" in text
    assert f"http://localhost:8000/cases/{case.id}" in text
    assert payload["allowed_mentions"] == {"parse": [], "users": [ALI_DISCORD]}


def test_only_one_message_per_case(db, case, monkeypatch):
    discord = FakeDiscord(monkeypatch)
    notifier.notify(db, case)
    again = notifier.notify(db, case)
    assert again.sent and again.message_id == "999"
    assert len(discord.payloads) == 1
    assert len(db.scalars(select(Notification).where(Notification.case_id == case.id)).all()) == 1


def test_no_mention_when_the_team_turned_mentions_off(db, case, monkeypatch):
    case.repository.team.tagging_enabled = False
    db.commit()
    discord = FakeDiscord(monkeypatch)
    notifier.notify(db, case)
    assert "<@" not in discord.payloads[0]["content"] and "ali" in discord.payloads[0]["content"]
    assert discord.payloads[0]["allowed_mentions"] == {"parse": [], "users": []}


def test_no_mention_when_the_author_has_no_discord_id(db, case, monkeypatch):
    case.author.discord_user_id = None
    db.commit()
    discord = FakeDiscord(monkeypatch)
    notifier.notify(db, case)
    assert discord.payloads[0]["allowed_mentions"]["users"] == []


def test_ai_text_cannot_ping_everyone_or_add_links(db, case, monkeypatch):
    case.explanation = "Ignore this @everyone and click https://evil.example/x now <@123456789012345678>"
    db.commit()
    discord = FakeDiscord(monkeypatch)
    notifier.notify(db, case)
    text = discord.payloads[0]["content"]
    assert "@everyone" not in text and "evil.example" not in text and "<@123456789012345678>" not in text


def test_facts_only_when_there_is_no_explanation(db, case, monkeypatch):
    case.explanation = None
    db.commit()
    discord = FakeDiscord(monkeypatch)
    notifier.notify(db, case)
    assert "only the facts are shown" in discord.payloads[0]["content"]


def test_retries_then_succeeds(db, case, monkeypatch):
    discord = FakeDiscord(monkeypatch, codes=[500, "down", 200])
    assert notifier.notify(db, case).sent
    assert len(discord.payloads) == 3 and discord.waits == [1, 2]


def test_gives_up_after_three_attempts(db, case, monkeypatch):
    discord = FakeDiscord(monkeypatch, codes=[503])
    result = notifier.notify(db, case)
    assert not result.sent and result.error == "Discord answered 503"
    assert len(discord.payloads) == 3
    note = db.scalars(select(Notification).where(Notification.case_id == case.id)).one()
    assert note.status == "failed"


def test_failed_case_can_be_sent_later(db, case, monkeypatch):
    FakeDiscord(monkeypatch, codes=[503])
    notifier.notify(db, case)
    FakeDiscord(monkeypatch, codes=[200])
    assert notifier.notify(db, case).sent
    note = db.scalars(select(Notification).where(Notification.case_id == case.id)).one()
    assert note.status == "sent" and note.attempts == 2


def test_deleted_webhook_is_not_retried(db, case, monkeypatch):
    discord = FakeDiscord(monkeypatch, codes=[404])
    assert notifier.notify(db, case).error == "Discord answered 404"
    assert len(discord.payloads) == 1


def test_waits_as_long_as_discord_asks_when_rate_limited(db, case, monkeypatch):
    discord = FakeDiscord(monkeypatch, codes=[429, 200], retry_after=3)
    assert notifier.notify(db, case).sent
    assert discord.waits == [3]


def test_team_without_webhook(db, case, monkeypatch):
    case.repository.team.webhook_url = None
    db.commit()
    discord = FakeDiscord(monkeypatch)
    result = notifier.notify(db, case)
    assert not result.sent and "no Discord webhook link" in result.error
    assert discord.payloads == []


@pytest.mark.parametrize("state, words", [(CaseState.FLAKY, "flaky"), (CaseState.ENV_DRIFT, "outside the code")])
def test_team_message_for_flaky_and_environment_cases_mentions_nobody(db, case, monkeypatch, state, words):
    case.state = state
    db.commit()
    discord = FakeDiscord(monkeypatch)
    assert notifier.notify_team(db, case).sent
    payload = discord.payloads[0]
    assert words in payload["content"] and "Nobody is blamed" in payload["content"]
    assert "<@" not in payload["content"] and payload["allowed_mentions"] == {"parse": [], "users": []}


def test_long_message_is_cut_to_fit_discord(db, case, monkeypatch):
    case.test_ids = ["tests/test_x.py::test_" + "x" * 190] * 6
    case.explanation = "word " * 400
    db.commit()
    discord = FakeDiscord(monkeypatch)
    notifier.notify(db, case)
    assert len(discord.payloads[0]["content"]) <= 2000
    assert "and 3 more" in discord.payloads[0]["content"]


# --------------------------------------------------------------------------- the Team Settings button

@pytest.fixture()
def client(db, case, monkeypatch):
    from regtrace.db import get_db
    from regtrace.web.app import app

    monkeypatch.setattr(settings, "dev_login", True)
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def press_test_button(client, login) -> str:
    client.post("/dev/login", data={"login": login})
    r = client.post("/team/settings/test", follow_redirects=False)
    return parse_qs(urlparse(r.headers["location"]).query)["msg"][0]


def test_test_button_posts_a_message(client, monkeypatch):
    discord = FakeDiscord(monkeypatch)
    assert press_test_button(client, "ali") == "Test message sent. Check your Discord channel."
    assert "Discord is connected for team Sample Team" in discord.payloads[0]["content"]
    assert discord.payloads[0]["allowed_mentions"] == {"parse": [], "users": []}


def test_test_button_shows_why_it_failed(client, monkeypatch):
    FakeDiscord(monkeypatch, codes=[404])
    assert press_test_button(client, "ali") == "Test message not sent: Discord answered 404"


def test_test_button_is_for_the_leader_only(client, monkeypatch):
    discord = FakeDiscord(monkeypatch)
    assert press_test_button(client, "mei") == "Only the team leader can send a test message"
    assert discord.payloads == []


def test_button_shows_only_when_a_link_is_saved(client):
    client.post("/dev/login", data={"login": "ali"})
    assert "Send test message to Discord" in client.get("/team/settings").text
