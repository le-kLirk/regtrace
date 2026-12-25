"""Watcher: polls GitHub for the newest commit, fetches it and adds a RUN job.

GitHub's API is a fake (httpx MockTransport) and "GitHub" for git is a local repository in the test
folder, so no internet is needed.
"""
import subprocess

import httpx
import pytest
from sqlalchemy import select

from regtrace import github_app, watcher
from regtrace.config import settings
from regtrace.models import Job, Repository, Team, User
from regtrace.pipeline import repo_path
from regtrace.states import JobKind, JobState


def git(path, *args) -> str:
    return subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.com", *args], cwd=path,
                          capture_output=True, text=True, check=True).stdout.strip()


class Origin:
    """The student's repository "on GitHub": a real local git repository."""

    def __init__(self, path):
        self.path = path
        path.mkdir()
        git(path, "init", "-q", "-b", "main")
        self.commit("first")

    def commit(self, text) -> str:
        (self.path / "app.py").write_text(f"VALUE = {text!r}\n")
        git(self.path, "add", "-A")
        git(self.path, "commit", "-q", "-m", text)
        return self.head()

    def head(self) -> str:
        return git(self.path, "rev-parse", "HEAD")


class FakeGitHub:
    """Answers GET /repos/{name}/commits/{branch} like GitHub does with the SHA media type."""

    def __init__(self, monkeypatch, origins: dict):
        self.origins, self.requests, self.down = origins, [], set()
        transport = httpx.MockTransport(self.answer)
        monkeypatch.setattr(github_app, "client",
                            lambda: httpx.Client(base_url=github_app.API, transport=transport))

    def answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        name = request.url.path.split("/commits/")[0].removeprefix("/repos/")
        if name in self.down:
            return httpx.Response(502)
        if name not in self.origins or not request.url.path.endswith("/commits/main"):
            return httpx.Response(404)
        sha = self.origins[name].head()
        etag = f'"{sha[:12]}"'
        if request.headers.get("If-None-Match") == etag:
            return httpx.Response(304)
        assert request.headers["Accept"] == "application/vnd.github.sha"
        return httpx.Response(200, text=sha, headers={"ETag": etag})


@pytest.fixture()
def setup(db, tmp_path, monkeypatch):
    """One connected repository, team-a/app, whose "GitHub" copy is a local repository."""
    watcher._tokens.clear()
    watcher._waits.clear()
    monkeypatch.setattr(settings, "repos_dir", str(tmp_path / "repos"))
    monkeypatch.setattr(settings, "github_app_id", "")
    origins = {"team-a/app": Origin(tmp_path / "origin-a")}
    monkeypatch.setattr(watcher, "clone_url", lambda name: str(origins[name].path))
    github = FakeGitHub(monkeypatch, origins)
    add_repo(db, "team-a/app")
    return github, origins


def add_repo(db, full_name, branch="main") -> Repository:
    leader = User(github_id=hash(full_name) % 10**6, login=full_name.split("/")[0])
    db.add(leader)
    db.flush()
    team = Team(name=full_name, leader_id=leader.id)
    db.add(team)
    db.flush()
    repo = Repository(team_id=team.id, full_name=full_name, branch=branch)
    db.add(repo)
    db.commit()
    return repo


def jobs(db, kind=JobKind.RUN) -> list[Job]:
    return db.scalars(select(Job).where(Job.kind == kind).order_by(Job.id)).all()


def finish(db, job):
    job.state = JobState.DONE
    db.commit()


def test_past_cases_load_by_themselves_once(db, setup):
    watcher.poll_all(db)
    (load,) = jobs(db, JobKind.HISTORY)
    assert load.payload == {"repo_id": db.scalars(select(Repository)).one().id}
    finish(db, load)
    watcher.poll_all(db)
    assert len(jobs(db, JobKind.HISTORY)) == 1


def test_a_repository_connected_before_this_existed_loads_them_too(db, setup):
    watcher.poll_all(db)
    db.delete(jobs(db, JobKind.HISTORY)[0])  # as if it was connected with the older code
    db.commit()
    watcher.poll_all(db)  # nothing new on GitHub
    assert len(jobs(db, JobKind.HISTORY)) == 1 and len(jobs(db)) == 1


def test_several_commits_at_once_are_all_checked(db, setup):
    _, origins = setup
    watcher.poll_all(db)
    finish(db, jobs(db, JobKind.HISTORY)[0])
    seen = origins["team-a/app"].head()
    origins["team-a/app"].commit("broke it")  # both pushed while this computer was off
    newest = origins["team-a/app"].commit("fixed it")
    watcher.poll_all(db)
    assert jobs(db)[-1].payload["sha"] == newest
    assert jobs(db, JobKind.HISTORY)[-1].payload["since"] == seen


def test_one_new_commit_needs_no_loading(db, setup):
    _, origins = setup
    watcher.poll_all(db)
    finish(db, jobs(db, JobKind.HISTORY)[0])
    origins["team-a/app"].commit("second")
    watcher.poll_all(db)
    assert len(jobs(db, JobKind.HISTORY)) == 1


def test_first_poll_clones_and_adds_a_run_job(db, setup):
    github, origins = setup
    assert watcher.poll_all(db) == 1
    sha = origins["team-a/app"].head()
    (job,) = jobs(db)
    repo = db.scalars(select(Repository)).one()
    assert job.kind == JobKind.RUN and job.state == JobState.QUEUED
    assert job.payload == {"repo_id": repo.id, "sha": sha}
    assert repo.last_checked_sha == sha and repo.etag == f'"{sha[:12]}"'
    assert git(repo_path("team-a/app"), "rev-parse", "HEAD") == sha  # the worker can use the local copy


def test_nothing_new_is_cheap_and_adds_no_job(db, setup):
    github, _ = setup
    watcher.poll_all(db)
    assert watcher.poll_all(db) == 0
    assert len(jobs(db)) == 1
    assert github.requests[-1].headers["If-None-Match"] == db.scalars(select(Repository)).one().etag


def test_new_push_is_fetched_and_gets_a_job(db, setup):
    github, origins = setup
    watcher.poll_all(db)
    new_sha = origins["team-a/app"].commit("second")
    assert watcher.poll_all(db) == 1
    assert jobs(db)[-1].payload["sha"] == new_sha
    git(repo_path("team-a/app"), "cat-file", "-e", new_sha)  # the new commit is in the local copy


def test_missing_branch_waits_longer_after_each_failure(db, setup, monkeypatch):
    github, _ = setup
    repo = db.scalars(select(Repository)).one()
    repo.branch = "develop"  # does not exist
    db.commit()
    clock = [1000.0]
    monkeypatch.setattr(watcher.time, "monotonic", lambda: clock[0])

    assert watcher.poll_all(db) == 0 and len(github.requests) == 1
    assert watcher._waits[repo.id][0] == 60
    clock[0] += 30
    watcher.poll_all(db)
    assert len(github.requests) == 1  # still waiting: GitHub is not asked again
    waits = []
    for _ in range(6):
        clock[0] += 16 * 60
        watcher.poll_all(db)
        waits.append(watcher._waits[repo.id][0] // 60)
    assert waits == [2, 4, 8, 15, 15, 15]  # minutes, at most 15
    assert jobs(db) == []


def test_one_broken_repository_does_not_hold_up_the_others(db, setup, tmp_path):
    github, origins = setup
    origins["team-b/app"] = Origin(tmp_path / "origin-b")
    add_repo(db, "team-b/app")
    github.down.add("team-a/app")
    assert watcher.poll_all(db) == 1
    assert [j.payload["sha"] for j in jobs(db)] == [origins["team-b/app"].head()]


def test_private_repository_uses_the_app_token_without_saving_it(db, setup, monkeypatch):
    github, _ = setup
    monkeypatch.setattr(settings, "github_app_id", "12345")
    made = []

    def installation_token(full_name):
        made.append(full_name)
        return "ghs_secretTOKEN123"
    monkeypatch.setattr(github_app, "installation_token", installation_token)
    calls = []
    real_git = watcher.git
    monkeypatch.setattr(watcher, "git", lambda *args: (calls.append(args), real_git(*args)))

    watcher.poll_all(db)
    watcher.poll_all(db)
    assert made == ["team-a/app"]  # one token, reused
    assert all(r.headers["Authorization"] == "Bearer ghs_secretTOKEN123" for r in github.requests)
    header = next(a for a in calls[0] if a.startswith("http.https://github.com/.extraheader="))
    assert "ghs_secretTOKEN123" not in header and "AUTHORIZATION: basic " in header  # sent as a header only
    config = (watcher.repo_path("team-a/app") + "/.git/config")
    assert "ghs_secret" not in open(config).read()


def test_app_not_installed_waits_and_tries_again(db, setup, monkeypatch):
    monkeypatch.setattr(settings, "github_app_id", "12345")

    def not_installed(full_name):
        raise github_app.GitHubAppError("RegTrace cannot read team-a/app")
    monkeypatch.setattr(github_app, "installation_token", not_installed)
    assert watcher.poll_all(db) == 0
    assert watcher._waits[db.scalars(select(Repository)).one().id][0] == 60
