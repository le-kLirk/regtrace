"""Case Detail: the steps of the search in plain English, and the guilty commit's message."""
import os
import subprocess
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from regtrace import worker
from regtrace.config import settings
from regtrace.models import CaseStep, RegressionCase
from regtrace.web import case_steps

T0 = datetime(2026, 12, 7, 2, 28, 0)


def step(name, output=None, error=None, after=0.0):
    return CaseStep(step_name=name, output=output, error=error, started_at=T0, finished_at=T0 + timedelta(seconds=after))


# --------------------------------------------------------------------------- each step in plain English

@pytest.mark.parametrize("name, output, summary", [
    ("detect", {"failures": {"tests/test_fines.py::test_a": {"message": "assert 0.0 == 0.5"}}},
     "1 test that passed before now fails."),
    ("triage", {"result": "REAL"}, "Real failure: it fails every time on the new commit"),
    ("triage", {"result": "FLAKY"}, "Flaky: it passed and failed on the same commit"),
    ("triage", {"result": "ENV_DRIFT"}, "Environment changed"),
    ("bisect", {"culprit": "ddf57cb3fe07", "confirmed": True, "author_name": "Ali"},
     "Guilty commit ddf57cb by Ali."),
    ("bisect", {"culprit": None, "skipped": ["x", "y"]}, "The guilty commit could not be found."),
    ("context", {"tokens": 1262, "dropped": [], "parts": ["failure", "call_path"]},
     "Evidence for the AI: 1262 tokens (failure, call path)."),
    ("rules", {"bug_type": "condition_changed"}, "Rule found the bug type: condition changed."),
    ("rules", {"bug_type": "unknown"}, "No rule matched, so the AI chooses the bug type."),
    ("explain", {"bug_type": "off_by_one", "suspect_function": "can_borrow", "explanation": "x"},
     "AI says: off by one, in can_borrow."),
    ("verify", {"level": "unverified", "checks": {"format": True}}, "Evidence level: unverified."),
    ("notify", {"sent": True}, "Discord message sent to the team."),
    ("notify_team", {"sent": True}, "Team message sent. It mentions nobody."),
    ("fix", {"state": "FIXED", "commit": "16af47b15eed"}, "The test passes again on commit 16af47b"),
    ("fix", {"state": "TEST_REMOVED", "commit": "16af47b15eed"}, "the test was deleted or skipped"),
])
def test_every_step_reads_as_plain_english(name, output, summary):
    view = case_steps.describe(step(name, output))
    assert summary in view.summary and view.ok
    assert view.title == case_steps.TITLES[name]


def test_details_say_what_matters():
    bisect = case_steps.describe(step("bisect", {"culprit": "abc", "confirmed": False, "skipped": ["s1"]}))
    assert bisect.details[0].startswith("Not confirmed") and "1 commit(s) skipped" in bisect.details[1]
    verify = case_steps.describe(step("verify", {"level": "facts_only",
                                                 "checks": {"format": True, "names_exist": False}}))
    assert verify.details == ["Passed: answer format.", "Failed: every name is in the evidence."]
    mixed = case_steps.describe(step("triage", {"result": "REAL", "tests": {"t1": "REAL", "t2": "FLAKY"}}))
    assert mixed.details[:2] == ["t1: real", "t2: flaky"] and "case of their own" in mixed.details[2]
    same = case_steps.describe(step("triage", {"result": "REAL", "tests": {"t1": "REAL", "t2": "REAL"}}))
    assert same.details == []


def test_problems_are_marked():
    failed = case_steps.describe(step("bisecting", error="RuntimeError: git bisect start failed"))
    assert not failed.ok and failed.title == "Bisecting" and "git bisect start failed" in failed.summary
    no_ai = case_steps.describe(step("explain", error="no usable answer after 2 tries"))
    assert not no_ai.ok and no_ai.summary.startswith("No AI answer, so the message has the facts only")
    not_sent = case_steps.describe(step("notify", {"sent": False, "error": "webhook deleted"}))
    assert not not_sent.ok and not_sent.details == ["webhook deleted"]


def test_each_step_takes_the_time_since_the_one_before():
    views = case_steps.describe_all([step("detect", {}, after=2), step("triage", {"result": "REAL"}, after=12),
                                     step("explain", {}, after=20.5), step("fix", {"state": "FIXED"}, after=90000)])
    assert [v.seconds for v in views] == [2, 10, 8.5, 90000]  # the fix check comes later: its own time only


def test_long_text_is_kept_to_one_short_line():
    view = case_steps.describe(step("detect", {"failures": {"t": {"message": "line one\nline two " + "x" * 500}}}))
    assert "\n" not in view.details[0] and view.details[0].endswith("...") and len(view.details[0]) < 200


# --------------------------------------------------------------------------- the page

@pytest.fixture()
def client(db, monkeypatch):
    from regtrace.db import get_db
    from regtrace.seed import seed
    from regtrace.web.app import app

    seed(db)
    monkeypatch.setattr(settings, "dev_login", True)
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as c:
        c.post("/dev/login", data={"login": "ali"})  # case 1 is ali's team's NOTIFIED case with every step
        yield c
    app.dependency_overrides.clear()


def test_case_detail_tells_the_story_of_the_search(client):
    page = client.get("/cases/1").text
    assert "Only fine books more than one day late" in page  # the guilty commit's message
    order = ["Detect", "Triage", "Bisect", "Evidence", "Rules", "AI explanation", "Verify", "Notify"]
    positions = [page.index(f"<strong>{title}</strong>") for title in order]
    assert positions == sorted(positions)
    assert "Guilty commit bbbbbbb by Ali." in page and "Confirmed: it fails 3 of 3 times" in page
    assert "Evidence for the AI: 1262 tokens" in page and "Raw data" in page
    assert "Problem" not in page


def test_student_text_is_escaped(client, db):
    case = db.get(RegressionCase, 1)
    case.commit_message = "<script>alert(1)</script> fix"
    db.commit()
    page = client.get("/cases/1").text
    assert "<script>alert(1)" not in page and "&lt;script&gt;alert(1)" in page


def test_case_with_no_steps_yet(client, db):
    db.add(RegressionCase(repo_id=1, good_sha="g" * 40, bad_sha="h" * 40, test_ids=["tests/test_x.py::test_y"]))
    db.commit()
    page = client.get("/cases/4").text
    assert "No steps yet" in page


# --------------------------------------------------------------------------- the worker saves the message

def test_worker_reads_the_guilty_commit_message(tmp_path):
    env = {**os.environ, "GIT_AUTHOR_NAME": "T", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": "t@example.com"}
    for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "Only fine books\n\nmore than one day late"]):
        subprocess.run(["git", *args], cwd=tmp_path, env=env, check=True)
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=tmp_path, capture_output=True, text=True).stdout.strip()
    assert worker.commit_message(str(tmp_path), sha) == "Only fine books\n\nmore than one day late"
    assert worker.commit_message(str(tmp_path), "0" * 40) is None            # unknown commit
    assert worker.commit_message(str(tmp_path / "missing"), sha) is None     # no local copy
