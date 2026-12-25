"""Load past cases". GitHub, Docker and the AI are replaced by fakes; only past_commits() reads a small
real repository.
"""
import subprocess
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from regtrace import github_app, watcher, worker
from regtrace.config import settings
from regtrace.models import Job, Membership, RegressionCase, Repository, Team, User
from regtrace.pipeline import bisector, context, explainer, hunk_undo, notifier, rules, runner, triage, verifier
from regtrace.pipeline.types import BisectResult, Bundle, Explanation, RunResult, Verdict
from regtrace.states import CaseState, EvidenceLevel, JobKind, JobState, TriageResult
from regtrace.web import case_steps

TEST = "test_calculator.py::test_total_price"
BROKE_TWICE = {"c1": "passed", "c2": "failed", "c3": "passed", "c4": "failed"}  # oldest commit first


def make_repo(db) -> Repository:
    ali = User(github_id=1, login="ali", commit_emails=[])
    db.add(ali)
    db.flush()
    team = Team(name="T", leader_id=ali.id)
    db.add(team)
    db.flush()
    db.add(Membership(user_id=ali.id, team_id=team.id, role="leader"))
    repo = Repository(team_id=team.id, full_name="t/app", branch="main")
    db.add(repo)
    db.commit()
    return repo


def fake_everything(monkeypatch, outcomes: dict[str, str], triage_result=TriageResult.REAL) -> list:
    """`outcomes` is how the test does on each commit. Returns the list of Discord messages sent."""
    messages = []
    monkeypatch.setattr(watcher, "token_for", lambda name: None)
    monkeypatch.setattr(watcher, "update_copy", lambda name, token: "no-such-folder")
    monkeypatch.setattr(worker, "past_commits", lambda path, newest, count: [
        (sha, datetime(2026, 12, day, 10, tzinfo=timezone.utc)) for day, sha in enumerate(outcomes, start=1)])
    monkeypatch.setattr(runner, "run_tests", lambda path, sha, test_ids=None, mode="full":
                        RunResult(status="ok", results={TEST: outcomes[sha]}))
    monkeypatch.setattr(triage, "triage_each", lambda path, good, bad, tests: {t: triage_result for t in tests})
    monkeypatch.setattr(bisector, "bisect", lambda path, good, bad, test: BisectResult(culprit=bad, confirmed=True))
    monkeypatch.setattr(context, "build_context", lambda *a: Bundle(parts={"diff": "..."}))
    monkeypatch.setattr(rules, "classify", lambda bundle: "unknown")
    monkeypatch.setattr(explainer, "explain", lambda bundle, rule: Explanation(
        bug_type="wrong_calculation", explanation="It adds instead of multiplying.", suspect_function="total_price"))
    monkeypatch.setattr(verifier, "verify", lambda bundle, e, r: Verdict(level=EvidenceLevel.UNVERIFIED, explanation=e))
    monkeypatch.setattr(hunk_undo, "undo_fixes_test", lambda *a: True)
    monkeypatch.setattr(notifier, "notify", lambda db, case: messages.append(case.id))
    monkeypatch.setattr(notifier, "notify_team", lambda db, case: messages.append(case.id))
    return messages


def cases(db, repo) -> list[RegressionCase]:
    return sorted(worker.cases_of(db, repo.id), key=lambda c: c.number)


def test_old_breaks_become_cases_and_nobody_gets_a_message(db, monkeypatch):
    repo = make_repo(db)
    messages = fake_everything(monkeypatch, BROKE_TWICE)
    assert worker.process_history(db, repo.id) == {"commits": 4, "added": 2}
    first, second = cases(db, repo)
    assert (first.number, first.bad_sha, first.state) == (1, "c2", CaseState.FIXED)
    assert (first.opened_at.day, first.fixed_at.day) == (2, 3)  # the dates of the commits, not today
    assert (second.number, second.bad_sha, second.state) == (2, "c4", CaseState.NOTIFY_FAILED)  # still broken
    assert second.evidence_level == EvidenceLevel.VERIFIED  # old cases are checked like new ones
    assert messages == []


def test_cases_are_numbered_by_date_even_when_older_ones_are_loaded_later(db, monkeypatch):
    repo = make_repo(db)
    fake_everything(monkeypatch, BROKE_TWICE)  # breaks on 2 and 4 December
    db.add(RegressionCase(repo_id=repo.id, good_sha="x", bad_sha="y", test_ids=["tests/test_other.py::test_it"],
                          state=CaseState.NOTIFIED, opened_at=datetime(2026, 12, 9, tzinfo=timezone.utc)))
    db.commit()  # found by the watcher before the past was loaded, so it was case 1
    worker.process_history(db, repo.id)
    assert [(c.number, c.bad_sha) for c in cases(db, repo)] == [(1, "c2"), (2, "c4"), (3, "y")]


def test_loading_twice_adds_nothing_new(db, monkeypatch):
    repo = make_repo(db)
    fake_everything(monkeypatch, BROKE_TWICE)
    worker.process_history(db, repo.id)
    assert worker.process_history(db, repo.id)["added"] == 0
    assert len(cases(db, repo)) == 2


def test_a_break_the_watcher_already_found_is_left_alone(db, monkeypatch):
    repo = make_repo(db)
    fake_everything(monkeypatch, {"c1": "passed", "c2": "failed", "c3": "failed"})
    # two commits were pushed together, so the watcher saw the break on c3 and bisect blamed c2
    db.add(RegressionCase(repo_id=repo.id, good_sha="c1", bad_sha="c3", culprit_sha="c2", test_ids=[TEST],
                          state=CaseState.NOTIFIED))
    db.commit()
    assert worker.process_history(db, repo.id)["added"] == 0
    assert [c.state for c in cases(db, repo)] == [CaseState.NOTIFIED]


def test_only_the_missed_commits_are_tested_when_we_saw_the_older_ones(db, monkeypatch):
    repo = make_repo(db)
    fake_everything(monkeypatch, BROKE_TWICE)
    assert worker.process_history(db, repo.id, since="c3") == {"commits": 2, "added": 1}
    assert [c.bad_sha for c in cases(db, repo)] == ["c4"]


def test_a_new_push_is_done_before_loading_the_past(db):
    repo = make_repo(db)
    db.add(Job(kind=JobKind.HISTORY, payload={"repo_id": repo.id}))
    db.commit()
    db.add(Job(kind=JobKind.RUN, payload={"repo_id": repo.id, "sha": "new"}))  # added later
    db.commit()
    assert worker.claim_job(db).kind == JobKind.RUN
    assert worker.claim_job(db).kind == JobKind.HISTORY


def test_a_random_test_gets_only_one_case(db, monkeypatch):
    repo = make_repo(db)
    messages = fake_everything(monkeypatch, BROKE_TWICE, triage_result=TriageResult.FLAKY)
    assert worker.process_history(db, repo.id)["added"] == 1
    assert messages == []


def test_the_worker_does_the_job_and_notes_the_counts(db, monkeypatch):
    repo = make_repo(db)
    fake_everything(monkeypatch, {"c1": "passed", "c2": "passed"})
    db.add(Job(kind=JobKind.HISTORY, payload={"repo_id": repo.id}))
    db.commit()
    job = worker.claim_job(db)
    worker.handle_job(db, job)
    assert job.state == JobState.DONE
    assert job.payload == {"repo_id": repo.id, "commits": 2, "added": 0}


def git(path, *args) -> str:
    return subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.com", *args], cwd=path,
                          capture_output=True, text=True, check=True).stdout.strip()


def test_past_commits_are_the_newest_ones_oldest_first(tmp_path):
    path = str(tmp_path)
    git(path, "init", "-q")
    shas = []
    for number in range(3):
        git(path, "commit", "-q", "--allow-empty", "-m", f"commit {number}")
        shas.append(git(path, "rev-parse", "HEAD"))
    found = worker.past_commits(path, "HEAD", 2)
    assert [sha for sha, _ in found] == shas[1:]
    assert all(date.tzinfo is not None for _, date in found)


def test_the_steps_say_the_case_came_from_past_commits():
    assert case_steps.detect({"history": True, "failures": {TEST: {}}})[0].startswith("Found in past commits:")
    assert case_steps.notify({"sent": False, "history": True})[0].startswith("No Discord message")


# --------------------------------------------------------------------------- the website

@pytest.fixture()
def client(db, monkeypatch):
    from regtrace.db import get_db
    from regtrace.seed import seed
    from regtrace.web.app import app

    seed(db)  # "ali" leads sample-team/library-app (repository 1)
    monkeypatch.setattr(settings, "dev_login", True)
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def history_jobs(db) -> list[Job]:
    return db.scalars(select(Job).where(Job.kind == JobKind.HISTORY)).all()


def test_the_button_asks_once_and_the_screen_shows_how_it_went(client, db):
    client.post("/dev/login", data={"login": "ali"})
    page = client.get("/cases").text
    assert 'action="/cases/load-history"' in page and "Loading past cases:" not in page

    client.post("/cases/load-history")
    client.post("/cases/load-history")  # pressed twice
    [job] = history_jobs(db)
    assert job.payload == {"repo_id": 1}
    assert "Loading past cases:" in client.get("/cases").text

    job.state, job.payload = JobState.DONE, {"repo_id": 1, "commits": 5, "added": 2}
    db.commit()
    page = client.get("/cases").text
    assert "Past cases loaded: 5 earlier commit(s) tested" in page and "2 case(s) added" in page


def test_connecting_a_new_repository_loads_its_past_cases(client, db, monkeypatch):
    monkeypatch.setattr(github_app, "check_repository", lambda name, branch: [])
    client.post("/dev/login", data={"login": "aisyah"})
    client.post("/repos/connect", data={"full_name": "campus-org/library-app", "branch": "main"})
    repo = db.scalars(select(Repository).where(Repository.full_name == "campus-org/library-app")).one()
    [job] = history_jobs(db)
    assert job.payload == {"repo_id": repo.id}
