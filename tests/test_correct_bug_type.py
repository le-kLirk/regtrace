"""Correct Bug Type saves with source "human".

Run:  python -m pytest tests/test_correct_bug_type.py
"""
import pytest
from fastapi.testclient import TestClient

from regtrace.config import settings
from regtrace.models import RegressionCase


@pytest.fixture()
def client(db, monkeypatch):
    from regtrace.db import get_db
    from regtrace.seed import seed
    from regtrace.web.app import app

    seed(db)
    monkeypatch.setattr(settings, "dev_login", True)
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as c:
        c.post("/dev/login", data={"login": "ali"})  # case 1 belongs to ali's team: bug type condition_changed, source rule
        yield c
    app.dependency_overrides.clear()


def case1(db):
    db.expire_all()
    return db.get(RegressionCase, 1)


def test_saves_bug_type_as_human(client, db):
    r = client.post("/cases/1/label", data={"bug_type": "off_by_one"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/cases/1?msg=")
    assert case1(db).bug_type == "off_by_one"
    assert case1(db).bug_type_source == "human"


def test_new_type_is_shown_on_case_detail(client, db):
    client.post("/cases/1/label", data={"bug_type": "wrong_calculation"})
    page = client.get("/cases/1").text
    assert "wrong_calculation" in page and "(human)" in page


@pytest.mark.parametrize("bad", ["banana", "", "OFF_BY_ONE"])
def test_rejects_unknown_bug_type(client, db, bad):
    r = client.post("/cases/1/label", data={"bug_type": bad}, follow_redirects=False)
    assert "msg=" in r.headers["location"]
    assert case1(db).bug_type == "condition_changed" and case1(db).bug_type_source == "rule"


def test_other_team_cannot_change_case(client, db):
    client.post("/dev/login", data={"login": "stranger"})  # not in ali's team
    r = client.post("/cases/1/label", data={"bug_type": "off_by_one"}, follow_redirects=False)
    assert r.status_code == 404
    assert case1(db).bug_type == "condition_changed"


def test_missing_case_gives_404(client):
    assert client.post("/cases/999/label", data={"bug_type": "off_by_one"}).status_code == 404
