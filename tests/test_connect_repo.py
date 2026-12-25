"""Connect Repository and the GitHub App helper. GitHub is replaced by fakes, so no internet is needed."""
from urllib.parse import parse_qs, urlparse

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from sqlalchemy import select

from regtrace import github_app
from regtrace.config import settings
from regtrace.models import Membership, Repository, Team, User

PEOPLE = [{"id": 501, "login": "mei-gh"}, {"id": 502, "login": "sam-gh"}]


# --------------------------------------------------------------------------- the screen

@pytest.fixture()
def client(db, monkeypatch):
    from regtrace.db import get_db
    from regtrace.seed import seed
    from regtrace.web.app import app

    seed(db)  # "ali" leads "Sample Team" (sample-team/library-app), "mei" is a member
    monkeypatch.setattr(settings, "dev_login", True)
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def github_says(monkeypatch, contributors=PEOPLE, problem=None):
    def check(full_name, branch):
        if problem:
            raise problem
        return contributors
    monkeypatch.setattr(github_app, "check_repository", check)


def connect(client, login, full_name, branch="main") -> str:
    client.post("/dev/login", data={"login": login})
    r = client.post("/repos/connect", data={"full_name": full_name, "branch": branch}, follow_redirects=False)
    assert r.status_code == 303
    return parse_qs(urlparse(r.headers["location"]).query)["msg"][0]


def test_new_user_connects_and_becomes_leader(client, db, monkeypatch):
    github_says(monkeypatch)
    msg = connect(client, "aisyah", "campus-org/library-app", "develop")
    assert msg == "Connected campus-org/library-app, branch develop. 2 contributor(s) added to the team."
    repo = db.scalars(select(Repository).where(Repository.full_name == "campus-org/library-app")).one()
    assert repo.branch == "develop" and repo.team.name == "library-app"
    roles = {m.user.login: m.role for m in repo.team.memberships}
    assert roles == {"aisyah": "leader", "mei-gh": "member", "sam-gh": "member"}


def test_contributor_who_signs_in_later_gets_the_same_user(client, db, monkeypatch):
    github_says(monkeypatch)
    connect(client, "aisyah", "campus-org/library-app")
    users = db.scalars(select(User).where(User.github_id == 501)).all()
    assert len(users) == 1 and users[0].login == "mei-gh"  # sign-in looks users up by github_id


def test_github_link_is_accepted(client, db, monkeypatch):
    github_says(monkeypatch)
    msg = connect(client, "aisyah", "https://github.com/campus-org/library-app.git")
    assert msg.startswith("Connected campus-org/library-app,")


def test_no_access_shows_install_message(client, db, monkeypatch):
    github_says(monkeypatch, problem=github_app.GitHubAppError("RegTrace cannot read x/y. Install the GitHub App"))
    msg = connect(client, "aisyah", "x/y")
    assert msg.startswith("RegTrace cannot read x/y")
    assert db.scalars(select(Team).where(Team.name == "y")).first() is None  # nothing saved


def test_github_down(client, monkeypatch):
    github_says(monkeypatch, problem=httpx.ConnectError("no network"))
    assert connect(client, "aisyah", "x/y") == "Could not reach GitHub. Please try again."


@pytest.mark.parametrize("full_name, branch, message", [
    ("library-app", "main", "Enter the repository as owner/name"),
    ("a/b/c", "main", "Enter the repository as owner/name"),
    ("a/b", "bad branch", "That is not a valid branch name"),
    ("a/b", "../x", "That is not a valid branch name"),
])
def test_bad_input(client, monkeypatch, full_name, branch, message):
    github_says(monkeypatch)
    assert connect(client, "aisyah", full_name, branch).startswith(message)


def test_member_cannot_change_the_repository_of_the_team(client, db, monkeypatch):
    github_says(monkeypatch)
    msg = connect(client, "mei", "sample-team/library-app", "develop")
    assert msg == "Only the team leader can change the repository"
    repo = db.scalars(select(Repository).where(Repository.full_name == "sample-team/library-app")).one()
    assert repo.branch == "main"  # unchanged


def test_member_can_connect_a_repository_of_their_own(client, db, monkeypatch):
    """A repository the user has not connected yet becomes a new team, led by that user."""
    github_says(monkeypatch, contributors=[])
    assert connect(client, "mei", "x/y").startswith("Connected x/y,")
    repo = db.scalars(select(Repository).where(Repository.full_name == "x/y")).one()
    assert {m.user.login: m.role for m in repo.team.memberships} == {"mei": "leader"}
    assert db.scalars(select(Team)).all().__len__() == 2  # Sample Team is untouched


def test_leader_changes_branch_and_watching_restarts(client, db, monkeypatch):
    github_says(monkeypatch, contributors=[])
    msg = connect(client, "ali", "sample-team/library-app", "develop")
    assert msg.startswith("Connected sample-team/library-app, branch develop")
    repo = db.scalars(select(Repository).where(Repository.full_name == "sample-team/library-app")).one()
    assert repo.branch == "develop" and repo.last_checked_sha is None
    assert db.scalars(select(Team)).all().__len__() == 1  # same team, no new one


def test_repository_of_another_team_is_refused(client, monkeypatch):
    github_says(monkeypatch)
    assert connect(client, "aisyah", "Sample-Team/Library-App") == \
        "Sample-Team/Library-App is already connected by another team"


def test_connecting_twice_does_not_add_members_twice(client, db, monkeypatch):
    github_says(monkeypatch)
    connect(client, "aisyah", "campus-org/library-app")
    assert connect(client, "aisyah", "campus-org/library-app").endswith("0 contributor(s) added to the team.")
    team = db.scalars(select(Team).where(Team.name == "library-app")).one()
    assert len(db.scalars(select(Membership).where(Membership.team_id == team.id)).all()) == 3


# --------------------------------------------------------------------------- the GitHub App helper

@pytest.fixture()
def app_key(tmp_path, monkeypatch):
    """A throwaway private key, like secrets/github-app.pem, made just for this test."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    path = tmp_path / "app.pem"
    path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                       serialization.NoEncryption()))
    monkeypatch.setattr(settings, "github_app_id", "12345")
    monkeypatch.setattr(settings, "github_app_private_key_path", str(path))
    return key.public_key()


def fake_github_api(monkeypatch, installed=True, branch_exists=True):
    """A pretend api.github.com. Returns the list of requests it got."""
    seen = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(f"{request.method} {request.url.path}")
        path = request.url.path
        if path == "/repos/org/app/installation":
            return httpx.Response(200, json={"id": 77}) if installed else httpx.Response(404)
        if path == "/app/installations/77/access_tokens":
            return httpx.Response(201, json={"token": "install-token"})
        if path.startswith("/repos/org/app/branches/"):
            return httpx.Response(200 if branch_exists else 404, json={})
        if path == "/repos/org/app/contributors":
            assert request.headers["Authorization"] == "Bearer install-token"
            return httpx.Response(200, json=[{"id": 1, "login": "ali", "type": "User"},
                                             {"id": 2, "login": "dependabot[bot]", "type": "Bot"}])
        return httpx.Response(404)

    monkeypatch.setattr(github_app, "client", lambda: httpx.Client(
        base_url=github_app.API, transport=httpx.MockTransport(answer)))
    return seen


def test_app_jwt_is_signed_with_the_private_key(app_key):
    claims = jwt.decode(github_app.app_jwt(), app_key, algorithms=["RS256"])
    assert claims["iss"] == "12345" and claims["exp"] - claims["iat"] <= 600


def test_app_jwt_without_set_up(monkeypatch):
    monkeypatch.setattr(settings, "github_app_id", "")
    with pytest.raises(github_app.GitHubAppError, match="not set up"):
        github_app.app_jwt()


def test_check_repository_returns_people_only(app_key, monkeypatch):
    seen = fake_github_api(monkeypatch)
    assert github_app.check_repository("org/app", "main") == [{"id": 1, "login": "ali"}]
    assert seen == ["GET /repos/org/app/installation", "POST /app/installations/77/access_tokens",
                    "GET /repos/org/app/branches/main", "GET /repos/org/app/contributors"]


def test_app_not_installed(app_key, monkeypatch):
    fake_github_api(monkeypatch, installed=False)
    with pytest.raises(github_app.GitHubAppError, match="install the GitHub App"):
        github_app.check_repository("org/app", "main")


def test_missing_branch(app_key, monkeypatch):
    fake_github_api(monkeypatch, branch_exists=False)
    with pytest.raises(github_app.GitHubAppError, match="has no branch called develop"):
        github_app.check_repository("org/app", "develop")
