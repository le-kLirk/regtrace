"""Team Settings: webhook link saved encrypted, mentions switch, leader removes members.

The webhook links here are made up: they have the right shape but point nowhere.
"""
from urllib.parse import parse_qs, urlparse

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from regtrace import secret_box
from regtrace.config import settings
from regtrace.models import Membership, Team, User
from regtrace.pipeline import notifier

FAKE_LINK = "https://discord.com/api/webhooks/123456789012345678/" + "a1B2_c3-" * 8


@pytest.fixture()
def client(db, monkeypatch):
    from regtrace.db import get_db
    from regtrace.seed import seed
    from regtrace.web.app import app

    seed(db)  # "ali" leads "Sample Team", "mei" is a member
    monkeypatch.setattr(settings, "dev_login", True)
    # The screen asks Discord where a saved link goes. The tests never call the real Discord.
    monkeypatch.setattr(notifier, "webhook_info", lambda link: None)
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def team(db) -> Team:
    db.expire_all()
    return db.scalars(select(Team).where(Team.name == "Sample Team")).one()


def post(client, login, path, data=None) -> str:
    client.post("/dev/login", data={"login": login})
    r = client.post(path, data=data or {}, follow_redirects=False)
    assert r.status_code == 303
    return parse_qs(urlparse(r.headers["location"]).query)["msg"][0]


def save(client, login="ali", **form) -> str:
    return post(client, login, "/team/settings", form)


def test_webhook_is_saved_encrypted(client, db):
    assert save(client, webhook_url=FAKE_LINK, tagging_enabled="on") == "Team settings saved"
    stored = team(db).webhook_url
    assert stored and "discord.com" not in stored  # never the plain link
    assert secret_box.decrypt(stored) == FAKE_LINK
    assert team(db).tagging_enabled is True


def test_page_says_a_link_is_saved_but_never_shows_it(client, db):
    save(client, webhook_url=FAKE_LINK)
    page = client.get("/team/settings").text
    assert "A webhook link is saved" in page
    assert FAKE_LINK not in page and "a1B2_c3-" not in page


@pytest.mark.parametrize("bad", [
    "https://example.com/api/webhooks/123456789012345678/" + "x" * 40,
    "http://discord.com/api/webhooks/123456789012345678/" + "x" * 40,
    "https://discord.com/api/webhooks/123/short",
    "not a link",
])
def test_bad_link_is_refused_and_nothing_changes(client, db, bad):
    save(client, webhook_url=FAKE_LINK, tagging_enabled="on")
    assert save(client, webhook_url=bad) == "That is not a Discord webhook link. Nothing was saved."
    assert secret_box.decrypt(team(db).webhook_url) == FAKE_LINK
    assert team(db).tagging_enabled is True  # the switch was not saved either


def test_empty_box_keeps_the_saved_link_and_switch_can_be_turned_off(client, db):
    save(client, webhook_url=FAKE_LINK, tagging_enabled="on")
    save(client)  # empty box, switch unticked
    assert secret_box.decrypt(team(db).webhook_url) == FAKE_LINK
    assert team(db).tagging_enabled is False


def test_leader_can_remove_the_link(client, db):
    save(client, webhook_url=FAKE_LINK)
    save(client, remove_webhook="on")
    assert team(db).webhook_url is None


def test_the_page_has_no_only_my_pushes_switch(client):  # Taken out, every push sends one message
    save(client, webhook_url=FAKE_LINK)  # also signs in as the leader
    page = client.get("/team/settings").text
    assert "Remove the saved webhook link" in page and "Save settings" in page  # these stay
    assert "only_my_pushes" not in page and "my own push broke it" not in page


def test_member_cannot_change_settings(client, db):
    assert save(client, "mei", webhook_url=FAKE_LINK) == "Only the team leader can change these settings"
    assert team(db).webhook_url is None


def test_user_without_team(client):
    assert save(client, "stranger", webhook_url=FAKE_LINK) == "Connect a repository first"


def member_ids(db) -> set[int]:
    return {m.user_id for m in db.scalars(select(Membership).where(Membership.team_id == team(db).id))}


def user_id(db, login) -> int:
    return db.scalars(select(User).where(User.login == login)).one().id


def test_leader_removes_a_member(client, db):
    mei = user_id(db, "mei")
    assert post(client, "ali", f"/team/members/{mei}/remove") == "mei was removed from the team"
    assert mei not in member_ids(db)
    assert db.get(User, mei) is not None  # only the membership goes, not the user


def test_member_cannot_remove_anyone(client, db):
    ali = user_id(db, "ali")
    assert post(client, "mei", f"/team/members/{ali}/remove") == "Only the team leader can remove members"
    assert ali in member_ids(db)


def test_leader_cannot_remove_themselves(client, db):
    ali = user_id(db, "ali")
    assert post(client, "ali", f"/team/members/{ali}/remove") == "The team leader cannot remove themselves"


def test_removing_someone_not_in_the_team(client):
    assert post(client, "ali", "/team/members/999/remove") == "That person is not in this team"


def test_secret_box_cannot_read_a_changed_token():
    token = secret_box.encrypt(FAKE_LINK)
    assert secret_box.decrypt(token[:-4] + "AAAA") is None
    assert secret_box.decrypt(None) is None
