"""Sign in with GitHub. GitHub itself is replaced by small fake functions, so no internet is needed."""
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from regtrace.config import settings
from regtrace.models import User
from regtrace.web import routes_auth


@pytest.fixture()
def client(db, monkeypatch):
    from regtrace.db import get_db
    from regtrace.web.app import app

    monkeypatch.setattr(settings, "github_client_id", "Iv-test-client")
    monkeypatch.setattr(settings, "base_url", "http://localhost:8000")
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def fake_github(monkeypatch, account={"id": 4242, "login": "aisyah"}, token="user-token"):
    """GitHub accepts the code `good-code` and says the user is `account`."""
    monkeypatch.setattr(routes_auth, "exchange_code", lambda code: token if code == "good-code" else None)
    monkeypatch.setattr(routes_auth, "github_user", lambda t: account)


def start(client) -> str:
    """Click "Sign in with GitHub"; return the state GitHub would send back."""
    r = client.get("/auth/github", follow_redirects=False)
    assert r.status_code == 303
    return parse_qs(urlparse(r.headers["location"]).query)["state"][0]


def message(response) -> str:
    return parse_qs(urlparse(response.headers["location"]).query)["msg"][0]


def test_start_sends_the_user_to_github(client):
    r = client.get("/auth/github", follow_redirects=False)
    url = urlparse(r.headers["location"])
    query = parse_qs(url.query)
    assert f"{url.scheme}://{url.netloc}{url.path}" == "https://github.com/login/oauth/authorize"
    assert query["client_id"] == ["Iv-test-client"]
    assert query["redirect_uri"] == ["http://localhost:8000/auth/github/callback"]
    assert len(query["state"][0]) >= 16


def test_new_user_is_created_and_signed_in(client, db, monkeypatch):
    fake_github(monkeypatch)
    r = client.get("/auth/github/callback", params={"code": "good-code", "state": start(client)}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/cases"
    user = db.scalars(select(User).where(User.github_id == 4242)).one()
    assert user.login == "aisyah"
    assert client.get("/cases").status_code == 200  # signed in now


def test_returning_user_is_updated_not_duplicated(client, db, monkeypatch):
    db.add(User(github_id=4242, login="old-name", commit_emails=["a@example.com"]))
    db.commit()
    fake_github(monkeypatch, account={"id": 4242, "login": "new-name"})
    client.get("/auth/github/callback", params={"code": "good-code", "state": start(client)})
    users = db.scalars(select(User).where(User.github_id == 4242)).all()
    assert len(users) == 1
    assert users[0].login == "new-name" and users[0].commit_emails == ["a@example.com"]


def test_cancel_on_github_goes_back_to_login_with_a_message(client, monkeypatch):
    fake_github(monkeypatch)
    r = client.get("/auth/github/callback", params={"error": "access_denied", "state": start(client)},
                   follow_redirects=False)
    assert r.headers["location"].startswith("/login") and message(r) == "Sign-in was cancelled."


def test_wrong_state_is_refused(client, db, monkeypatch):
    fake_github(monkeypatch)
    start(client)
    r = client.get("/auth/github/callback", params={"code": "good-code", "state": "made-up"}, follow_redirects=False)
    assert message(r).startswith("Sign-in expired")
    assert db.scalars(select(User)).first() is None


def test_state_can_be_used_only_once(client, monkeypatch):
    fake_github(monkeypatch)
    state = start(client)
    client.get("/auth/github/callback", params={"code": "good-code", "state": state})
    client.get("/logout")
    r = client.get("/auth/github/callback", params={"code": "good-code", "state": state}, follow_redirects=False)
    assert message(r).startswith("Sign-in expired")


def test_code_github_does_not_accept(client, monkeypatch):
    fake_github(monkeypatch)
    r = client.get("/auth/github/callback", params={"code": "old-code", "state": start(client)}, follow_redirects=False)
    assert message(r).startswith("GitHub did not accept")


def test_github_down(client, monkeypatch):
    def down(code):
        raise httpx.ConnectError("no network")
    monkeypatch.setattr(routes_auth, "exchange_code", down)
    r = client.get("/auth/github/callback", params={"code": "good-code", "state": start(client)}, follow_redirects=False)
    assert message(r).startswith("Could not reach GitHub")


def test_missing_client_id_shows_a_clear_message(client, monkeypatch):
    monkeypatch.setattr(settings, "github_client_id", "")
    r = client.get("/auth/github", follow_redirects=False)
    assert "GITHUB_CLIENT_ID is missing" in message(r)


def test_callback_follows_base_url(monkeypatch):
    monkeypatch.setattr(settings, "base_url", "https://regtrace.example.com/")
    assert routes_auth.callback_url() == "https://regtrace.example.com/auth/github/callback"
