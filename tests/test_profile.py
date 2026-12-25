"""Profile screen saves data.

Run:  python -m pytest tests/test_profile.py
"""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from regtrace.config import settings
from regtrace.models import User


@pytest.fixture()
def client(db, monkeypatch):
    from regtrace.db import get_db
    from regtrace.seed import seed
    from regtrace.web.app import app

    seed(db)
    monkeypatch.setattr(settings, "dev_login", True)
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as c:
        c.post("/dev/login", data={"login": "ali"})  # sample user ali: ali@example.com, Discord 100000000000000001
        yield c
    app.dependency_overrides.clear()


def ali(db):
    db.expire_all()
    return db.scalars(select(User).where(User.login == "ali")).one()


def test_saves_emails_and_discord_id(client, db):
    r = client.post("/profile", data={
        "commit_emails": " Ali@Example.com \n\nali.home@example.com\nali@example.com",
        "discord_user_id": " 123456789012345678 ",
    }, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/profile")
    assert ali(db).commit_emails == ["ali@example.com", "ali.home@example.com"]  # trimmed, lower case, no blanks, no repeats
    assert ali(db).discord_user_id == "123456789012345678"


def test_empty_discord_id_is_cleared(client, db):
    client.post("/profile", data={"commit_emails": "ali@example.com", "discord_user_id": ""})
    assert ali(db).discord_user_id is None


def test_rejects_email_of_another_user(client, db):
    r = client.post("/profile", data={"commit_emails": "ali@example.com\nMEI@example.com", "discord_user_id": ""},
                    follow_redirects=False)
    assert r.status_code == 303 and "msg=" in r.headers["location"]
    assert ali(db).commit_emails == ["ali@example.com"]          # nothing saved
    assert ali(db).discord_user_id == "100000000000000001"


@pytest.mark.parametrize("bad", ["abc", "12345", "1234567890123456789012", "12345678901234567x"])
def test_rejects_bad_discord_id(client, db, bad):
    r = client.post("/profile", data={"commit_emails": "new@example.com", "discord_user_id": bad}, follow_redirects=False)
    assert "msg=" in r.headers["location"]
    assert ali(db).discord_user_id == "100000000000000001"      # nothing saved
    assert ali(db).commit_emails == ["ali@example.com"]


def test_rejects_text_that_is_not_an_email(client, db):
    client.post("/profile", data={"commit_emails": "not-an-email", "discord_user_id": ""})
    assert ali(db).commit_emails == ["ali@example.com"]
