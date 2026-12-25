"""Report Regression screen creates a MANUAL job.

Run:  python -m pytest tests/test_report.py
"""
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from regtrace.config import settings
from regtrace.models import Job, RegressionCase, Repository, Team, User
from regtrace.states import CaseState, JobKind, JobState

TEST_ID = "tests/test_fines.py::test_fine_one_day_late"


@pytest.fixture()
def client(db, monkeypatch, tmp_path):
    from regtrace.db import get_db
    from regtrace.seed import seed
    from regtrace.web.app import app

    seed(db)
    monkeypatch.setattr(settings, "dev_login", True)
    monkeypatch.setattr(settings, "repos_dir", str(tmp_path / "repos"))  # no local copy: the commit checks are skipped
    # The sample case 1 is open and tracks TEST_ID, which would block a new report of it. Close it here;
    # the duplicate tests below open it again.
    sample_case(db).state = CaseState.FIXED
    db.commit()
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as c:
        c.post("/dev/login", data={"login": "ali"})  # ali's team has one repository; its last checked commit is "c" * 40
        yield c
    app.dependency_overrides.clear()


def jobs(db):
    db.expire_all()
    return db.scalars(select(Job)).all()


def sample_case(db) -> RegressionCase:
    """The sample case that tracks TEST_ID."""
    return next(c for c in db.scalars(select(RegressionCase)) if TEST_ID in c.test_ids)


def test_creates_manual_job(client, db):
    r = client.post("/report", data={"test_id": f"  {TEST_ID}  ", "good_sha": ""}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/report?msg=")
    [job] = jobs(db)
    ali = db.scalars(select(User).where(User.login == "ali")).one()
    assert job.kind == JobKind.MANUAL and job.state == JobState.QUEUED
    assert job.payload == {"repo_id": 1, "test_id": TEST_ID, "bad_sha": "c" * 40, "good_sha": None, "user_id": ali.id}


def test_keeps_good_commit_when_given(client, db):
    client.post("/report", data={"test_id": TEST_ID, "good_sha": "ABC1234"})
    [job] = jobs(db)
    assert job.payload["good_sha"] == "abc1234"


@pytest.mark.parametrize("test_id", ["", "test_fine_one_day_late", "tests/test_fines.py::", "::test_x", "tests/test fines.py::test_x"])
def test_rejects_bad_test_name(client, db, test_id):
    r = client.post("/report", data={"test_id": test_id, "good_sha": ""}, follow_redirects=False)
    assert "msg=" in r.headers["location"]
    assert jobs(db) == []


@pytest.mark.parametrize("good_sha", ["xyz1234", "abc", "a" * 41])
def test_rejects_bad_good_commit(client, db, good_sha):
    client.post("/report", data={"test_id": TEST_ID, "good_sha": good_sha})
    assert jobs(db) == []


# --------------------------------------------------------------------------- the same test twice

def test_report_of_a_test_with_an_open_case_goes_to_that_case(client, db):
    case = sample_case(db)
    case.state = CaseState.NOTIFIED
    db.commit()
    r = client.post("/report", data={"test_id": TEST_ID, "good_sha": ""}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith(f"/cases/{case.id}?msg=")
    assert jobs(db) == []
    page = client.get(r.headers["location"]).text
    assert f"Case {case.number} already tracks this test. Nothing new was created." in page


@pytest.mark.parametrize("state", sorted(CaseState.NOT_OPEN))
def test_same_test_can_be_reported_again_once_its_case_is_closed(client, db, state):
    sample_case(db).state = state
    db.commit()
    client.post("/report", data={"test_id": TEST_ID, "good_sha": ""})
    assert len(jobs(db)) == 1


@pytest.mark.parametrize("state", [CaseState.DETECTED, CaseState.BISECTING, CaseState.INCONCLUSIVE,
                                   CaseState.NOTIFY_FAILED])
def test_every_other_state_counts_as_open(client, db, state):
    sample_case(db).state = state
    db.commit()
    client.post("/report", data={"test_id": TEST_ID, "good_sha": ""})
    assert jobs(db) == []


def test_pressing_report_twice_makes_one_job(client, db):
    client.post("/report", data={"test_id": TEST_ID, "good_sha": ""})
    page = client.post("/report", data={"test_id": TEST_ID, "good_sha": ""}).text
    assert "reported a moment ago" in page
    assert len(jobs(db)) == 1


@pytest.mark.parametrize("state", [JobState.DONE, JobState.FAILED])
def test_a_finished_report_does_not_block_a_new_one(client, db, state):
    client.post("/report", data={"test_id": TEST_ID, "good_sha": ""})
    jobs(db)[0].state = state
    db.commit()
    client.post("/report", data={"test_id": TEST_ID, "good_sha": ""})
    assert len(jobs(db)) == 2


def test_different_tests_do_not_block_each_other(client, db):
    client.post("/report", data={"test_id": TEST_ID, "good_sha": ""})
    client.post("/report", data={"test_id": "tests/test_fines.py::test_no_fine_on_time", "good_sha": ""})
    assert len(jobs(db)) == 2


def test_an_open_case_in_another_repository_does_not_block(client, db):
    ali = db.scalars(select(User).where(User.login == "ali")).one()
    other_team = Team(name="Other", leader_id=ali.id)
    db.add(other_team)
    db.flush()
    other = Repository(team_id=other_team.id, full_name="other-org/other-app", branch="main")
    db.add(other)
    db.flush()
    db.add(RegressionCase(repo_id=other.id, good_sha="a" * 40, bad_sha="b" * 40, test_ids=[TEST_ID],
                          state=CaseState.NOTIFIED))
    db.commit()
    client.post("/report", data={"test_id": TEST_ID, "good_sha": ""})
    assert len(jobs(db)) == 1


# --------------------------------------------------------------------------- checks against the local copy

@pytest.fixture()
def copy(db, tmp_path):
    """A real little git repository where the system keeps its copy of sample-team/library-app:
    commit `old` has test_ok, commit `new` (the latest checked one) adds test_fine_one_day_late."""
    import os
    import subprocess

    from regtrace.pipeline import repo_path

    path = repo_path("sample-team/library-app")  # inside tmp_path, because the client fixture moved repos_dir there
    os.makedirs(os.path.join(path, "tests"))

    def git(*args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-C", path, *args],
                              capture_output=True, text=True, check=True).stdout.strip()

    git("init", "-q")
    with open(os.path.join(path, "tests", "test_fines.py"), "w") as f:
        f.write("def test_ok():\n    pass\n")
    git("add", "."), git("commit", "-q", "-m", "old")
    old = git("rev-parse", "HEAD")
    with open(os.path.join(path, "tests", "test_fines.py"), "a") as f:
        f.write("\ndef test_fine_one_day_late():\n    assert False\n")
    git("commit", "-qam", "new")
    new = git("rev-parse", "HEAD")
    db.scalars(select(Repository)).first().last_checked_sha = new
    db.commit()
    return {"old": old, "new": new}


def report(client, test_id=TEST_ID, good_sha="") -> str:
    """Send a report and return the notice text the screen shows afterwards."""
    return client.post("/report", data={"test_id": test_id, "good_sha": good_sha}).text


def test_good_report_is_accepted_with_a_short_commit(client, db, copy):
    report(client, good_sha=copy["old"][:7])
    [job] = jobs(db)
    assert job.payload["good_sha"] == copy["old"][:7] and job.payload["bad_sha"] == copy["new"]


def test_good_commit_that_does_not_exist_is_refused(client, db, copy):
    right = copy["old"][:7]
    page = report(client, good_sha=right[:-1] + ("1" if right[-1] == "0" else "0"))  # last character wrong, as typed by hand
    assert "does not exist in sample-team/library-app" in page
    assert jobs(db) == []


def test_good_commit_must_come_before_the_latest_commit(client, db, copy):
    assert "is the latest commit" in report(client, good_sha=copy["new"])
    db.scalars(select(Repository)).first().last_checked_sha = copy["old"]  # now "old" is the latest, "new" is later
    db.commit()
    assert "must come before the latest commit" in report(client, good_sha=copy["new"])
    assert jobs(db) == []


def test_test_from_another_repository_is_refused(client, db, copy):
    page = report(client, test_id="tests/test_members.py::test_new_card_is_valid", good_sha=copy["old"][:7])
    assert "tests/test_members.py does not exist in sample-team/library-app" in page
    assert "highlighted on the left" in page and jobs(db) == []


def test_misspelt_test_name_is_refused(client, db, copy):
    page = report(client, test_id="tests/test_fines.py::test_fine_one_day_lat", good_sha=copy["old"][:7])
    assert "has no test called test_fine_one_day_lat" in page and jobs(db) == []


def test_parametrized_test_name_is_accepted(client, db, copy):
    report(client, test_id="tests/test_fines.py::test_fine_one_day_late[5]", good_sha=copy["old"][:7])
    assert len(jobs(db)) == 1


def test_good_commit_can_be_left_empty(client, db, copy):
    report(client)
    assert len(jobs(db)) == 1


def test_repository_not_checked_yet_asks_to_wait(client, db):
    db.scalars(select(Repository)).first().last_checked_sha = None
    db.commit()
    assert "has not looked at this repository yet" in report(client) and jobs(db) == []


def test_a_broken_checker_does_not_block_the_report(client, db, copy, monkeypatch):
    from regtrace.web import report_check
    monkeypatch.setattr(report_check, "git", lambda *a, **k: (_ for _ in ()).throw(OSError("git is missing")))
    report(client)
    assert len(jobs(db)) == 1


def test_user_without_repository_gets_message(client, db):
    client.post("/dev/login", data={"login": "stranger"})  # not in any team
    r = client.post("/report", data={"test_id": TEST_ID, "good_sha": ""}, follow_redirects=False)
    assert r.status_code == 303 and "msg=" in r.headers["location"]
    assert jobs(db) == []
