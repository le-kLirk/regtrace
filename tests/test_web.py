"""Every screen opens without errors, using the sample data from regtrace/seed.py."""
import pytest
from fastapi.testclient import TestClient

from regtrace.config import settings


@pytest.fixture()
def client(db, monkeypatch):
    from regtrace.db import get_db
    from regtrace.seed import seed
    from regtrace.web.app import app

    seed(db)
    monkeypatch.setattr(settings, "dev_login", True)
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def test_pages_need_sign_in(client):
    r = client.get("/cases", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"


@pytest.mark.parametrize("path", ["/cases", "/cases/1", "/dashboard", "/report", "/repos/connect", "/team/settings", "/profile"])
def test_every_screen_opens(client, path):
    client.post("/dev/login", data={"login": "ali"})
    r = client.get(path)
    assert r.status_code == 200, r.text


def test_login_page(client):
    assert client.get("/login").status_code == 200


def test_other_team_cannot_see_case(client):
    client.post("/dev/login", data={"login": "stranger"})
    assert client.get("/cases/1").status_code == 404


def test_layout_works_without_internet(client):
    """Every screen must load its styles from our own server, so the demo works with no Wi-Fi."""
    client.post("/dev/login", data={"login": "ali"})
    page = client.get("/cases").text
    assert "/static/vendor/bootstrap-5.3.3/bootstrap.min.css" in page
    assert "cdn.jsdelivr.net" not in page
    assert client.get("/static/vendor/bootstrap-5.3.3/bootstrap.min.css").status_code == 200


def test_menu_highlights_current_page(client):
    """The menu item for the page you are on is marked active (also on a case's detail page)."""
    client.post("/dev/login", data={"login": "ali"})
    for path in ["/cases", "/cases/1"]:
        page = client.get(path).text
        assert 'class="nav-link active" href="/cases"' in page
        assert 'class="nav-link active" href="/dashboard"' not in page
    assert 'class="nav-link active" href="/dashboard"' in client.get("/dashboard").text
