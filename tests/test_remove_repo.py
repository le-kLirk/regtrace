"""Removing a connected repository, noticing that GitHub no longer has one, and pages on the Cases screen."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from regtrace import github_app, watcher
from regtrace.config import settings
from regtrace.models import (CaseStep, Job, Membership, Notification, RegressionCase, Repository, Team, TestRun,
                             User)
from regtrace.pipeline import repo_path
from regtrace.states import CaseState, JobKind, JobState


@pytest.fixture()
def client(db, monkeypatch, tmp_path):
    from regtrace.db import get_db
    from regtrace.seed import seed
    from regtrace.web.app import app

    seed(db)  # "ali" leads "Sample Team", "mei" is a member
    monkeypatch.setattr(settings, "dev_login", True)
    monkeypatch.setattr(settings, "repos_dir", str(tmp_path / "repos"))  # never touch real copies of code
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def sign_in(client, login="ali"):
    client.post("/dev/login", data={"login": login})


def sample_repo(db) -> Repository:
    db.expire_all()
    return db.scalars(select(Repository).where(Repository.full_name == "sample-team/library-app")).one()


def remove(client, team_id, login="ali") -> str:
    sign_in(client, login)
    reply = client.post("/repos/remove", data={"team_id": team_id}, follow_redirects=False)
    assert reply.status_code == 303
    return parse_qs(urlparse(reply.headers["location"]).query)["msg"][0]


def how_many(db, table) -> int:
    return db.scalar(select(func.count()).select_from(table))


def other_repo_with_a_case(db) -> Repository:
    ali = db.scalars(select(User).where(User.login == "ali")).one()
    team = Team(name="other", leader_id=ali.id)
    db.add(team)
    db.flush()
    db.add(Membership(user_id=ali.id, team_id=team.id, role="leader"))
    repo = Repository(team_id=team.id, full_name="ali/other", branch="main")
    db.add(repo)
    db.flush()
    db.add(RegressionCase(repo_id=repo.id, good_sha="a", bad_sha="b", test_ids=["t.py::test_other"],
                          state=CaseState.FIXED))
    db.commit()
    return repo


# --------------------------------------------------------------------------- removing

def test_the_leader_removes_a_repository_and_everything_that_belongs_to_it(client, db):
    other = other_repo_with_a_case(db)
    repo = sample_repo(db)
    db.add(Job(kind=JobKind.RUN, payload={"repo_id": repo.id, "sha": "x"}))
    db.add(Job(kind=JobKind.RUN, payload={"repo_id": other.id, "sha": "y"}))
    db.commit()
    copy = Path(repo_path(repo.full_name))
    copy.mkdir(parents=True)
    users = how_many(db, User)

    assert remove(client, repo.team_id) == "sample-team/library-app was removed from RegTrace. Nothing changed on GitHub."

    db.expire_all()
    assert [r.full_name for r in db.scalars(select(Repository))] == ["ali/other"]
    assert [c.repo_id for c in db.scalars(select(RegressionCase))] == [other.id]
    assert [j.payload["repo_id"] for j in db.scalars(select(Job))] == [other.id]
    assert how_many(db, CaseStep) == how_many(db, Notification) == how_many(db, TestRun) == 0
    assert how_many(db, Team) == 1 and how_many(db, Membership) == 1
    assert how_many(db, User) == users  # the people stay
    assert not copy.exists()
    assert "ali/other" in client.get("/cases").text  # the screens move on to the repository that is left


def test_a_member_cannot_remove_it(client, db):
    repo = sample_repo(db)
    assert remove(client, repo.team_id, "mei") == "Only the team leader can remove a repository"
    assert sample_repo(db)


def test_it_cannot_be_removed_while_the_worker_is_busy_with_it(client, db):
    repo = sample_repo(db)
    db.add(Job(kind=JobKind.RUN, payload={"repo_id": repo.id, "sha": "x"}, state=JobState.RUNNING,
               lease_until=datetime.now(timezone.utc) + timedelta(minutes=5)))
    db.commit()
    assert remove(client, repo.team_id).startswith("RegTrace is still checking this repository")
    assert sample_repo(db)


def test_the_repository_screen_has_the_button_for_the_leader_only(client):
    sign_in(client, "ali")
    assert "Remove repository" in client.get("/repos/connect").text
    sign_in(client, "mei")
    assert "Remove repository" not in client.get("/repos/connect").text


# --------------------------------------------------------------------------- gone from GitHub

def test_github_saying_not_found_is_its_own_kind_of_error(monkeypatch):
    transport = httpx.MockTransport(lambda request: httpx.Response(404))
    monkeypatch.setattr(github_app, "client", lambda: httpx.Client(base_url=github_app.API, transport=transport))
    monkeypatch.setattr(github_app, "app_jwt", lambda: "fake")
    with pytest.raises(github_app.RepositoryNotFound):
        github_app.installation_token("team-a/deleted")


def poll(db, monkeypatch, problem=None):
    """One round of the watcher where asking GitHub raises `problem`, or finds nothing new."""
    watcher._waits.clear()
    watcher._tokens.clear()

    def token_for(full_name):
        if problem:
            raise problem

    monkeypatch.setattr(watcher, "token_for", token_for)
    monkeypatch.setattr(watcher, "latest_commit", lambda repo, token: (None, "etag"))
    watcher.poll_all(db)


def test_the_watcher_marks_a_repository_github_no_longer_has(client, db, monkeypatch):
    poll(db, monkeypatch, httpx.ConnectError("no internet"))
    assert sample_repo(db).missing_on_github is False  # not being able to ask is not the same as "deleted"
    poll(db, monkeypatch, github_app.RepositoryNotFound("gone"))
    assert sample_repo(db).missing_on_github is True
    assert how_many(db, RegressionCase) > 0  # nothing is deleted by itself
    poll(db, monkeypatch)  # it is back, for example the app was installed again
    assert sample_repo(db).missing_on_github is False


def test_the_notice_offers_to_remove_it(client, db):
    sign_in(client)
    assert "was not found on GitHub" not in client.get("/cases").text
    sample_repo(db).missing_on_github = True
    db.commit()
    page = client.get("/cases").text
    assert "was not found on GitHub" in page and "OK, remove it" in page
    sign_in(client, "mei")
    page = client.get("/cases").text
    assert "was not found on GitHub" in page and "OK, remove it" not in page


# --------------------------------------------------------------------------- pages

def add_cases(db, total):
    """Add closed cases until the sample repository has `total`."""
    repo = sample_repo(db)
    have = db.scalar(select(func.count()).select_from(RegressionCase).where(RegressionCase.repo_id == repo.id))
    for i in range(total - have):
        db.add(RegressionCase(repo_id=repo.id, good_sha="a", bad_sha="b", test_ids=[f"t.py::test_{i}"],
                              state=CaseState.FIXED))
    db.commit()


def rows(page: str) -> int:
    return page.count('class="case-row ')


def test_ten_cases_fit_on_one_page(client, db):
    add_cases(db, 10)
    sign_in(client)
    page = client.get("/cases").text
    assert rows(page) == 10 and "Pages of cases" not in page


def test_more_than_ten_cases_are_split_into_pages(client, db):
    add_cases(db, 23)
    sign_in(client)
    first = client.get("/cases").text
    assert rows(first) == 10 and "Pages of cases" in first and "23 case(s)" in first
    assert "<td>23</td>" in first and "<td>13</td>" not in first  # newest on top
    assert 'href="/cases?page=2">Next</a>' in first
    last = client.get("/cases?page=3").text
    assert rows(last) == 3 and "<td>1</td>" in last
    assert 'href="/cases?page=2">Previous</a>' in last
    assert rows(client.get("/cases?page=99").text) == 3  # past the end shows the last page
    assert rows(client.get("/cases?page=0").text) == 10


def test_page_links_keep_the_tab_and_the_search(client, db):
    add_cases(db, 23)
    sign_in(client)
    page = client.get("/cases?view=fixed&q=t.py").text
    assert "/cases?view=fixed&amp;q=t.py&amp;page=2" in page
