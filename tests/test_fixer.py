"""Fix tracker: a case closes when its test passes again; a deleted or skipped test is TEST_REMOVED."""
import pytest
from sqlalchemy import select

from regtrace import worker
from regtrace.models import CaseStep, RegressionCase, Repository, Team, TestRun, User
from regtrace.pipeline import fixer, runner
from regtrace.pipeline.types import RunResult
from regtrace.states import CaseState

A = "tests/test_fines.py::test_one_day_late"
B = "tests/test_fines.py::test_student_discount"


@pytest.fixture()
def repo(db):
    ali = User(github_id=1, login="ali")
    db.add(ali)
    db.flush()
    team = Team(name="T", leader_id=ali.id)
    db.add(team)
    db.flush()
    repo = Repository(team_id=team.id, full_name="t/app", branch="main")
    db.add(repo)
    db.commit()
    return repo


def add_case(db, repo, tests, state=CaseState.NOTIFIED) -> RegressionCase:
    case = RegressionCase(repo_id=repo.id, good_sha="good", bad_sha="bad", test_ids=tests, state=state)
    db.add(case)
    db.commit()
    return case


def new_run(db, repo, results, status="ok", mode="full") -> TestRun:
    run = TestRun(repo_id=repo.id, commit_sha="fix1", status=status, mode=mode, results=results)
    db.add(run)
    db.commit()
    return run


def test_case_is_fixed_when_its_test_passes_again(db, repo):
    case = add_case(db, repo, [A])
    run = new_run(db, repo, {A: "passed", B: "failed"})
    assert fixer.check_fixes(db, repo, run) == [case.id]
    assert case.state == CaseState.FIXED and case.fixed_at is not None
    step = db.scalars(select(CaseStep).where(CaseStep.case_id == case.id)).one()
    assert step.step_name == "fix"
    assert step.output == {"state": "FIXED", "run_id": run.id, "commit": "fix1", "results": {A: "passed"}}


@pytest.mark.parametrize("results, expected", [
    ({A: "passed", B: "passed"}, CaseState.FIXED),
    ({A: "passed", B: "failed"}, None),          # one test still fails: stays open
    ({A: "error", B: "passed"}, None),
    ({A: "passed"}, CaseState.TEST_REMOVED),     # B was deleted
    ({A: "passed", B: "skipped"}, CaseState.TEST_REMOVED),
    ({}, CaseState.TEST_REMOVED),
])
def test_every_test_of_the_case_counts(db, repo, results, expected):
    case = add_case(db, repo, [A, B])
    fixer.check_fixes(db, repo, new_run(db, repo, results))
    assert case.state == (expected or CaseState.NOTIFIED)
    assert (case.fixed_at is not None) == (expected == CaseState.FIXED)


@pytest.mark.parametrize("state", [CaseState.NOTIFIED, CaseState.NOTIFY_FAILED, CaseState.INCONCLUSIVE])
def test_finished_cases_can_be_fixed(db, repo, state):
    case = add_case(db, repo, [A], state)
    fixer.check_fixes(db, repo, new_run(db, repo, {A: "passed"}))
    assert case.state == CaseState.FIXED


@pytest.mark.parametrize("state", [CaseState.BISECTING, CaseState.EXPLAINING, CaseState.FLAKY,
                                   CaseState.ENV_DRIFT, CaseState.FIXED, CaseState.TEST_REMOVED])
def test_other_cases_are_left_alone(db, repo, state):
    case = add_case(db, repo, [A], state)
    assert fixer.check_fixes(db, repo, new_run(db, repo, {A: "passed"})) == []
    assert case.state == state


def test_runs_that_did_not_finish_say_nothing(db, repo):
    case = add_case(db, repo, [A])
    assert fixer.check_fixes(db, repo, new_run(db, repo, {}, status="build_error")) == []
    assert fixer.check_fixes(db, repo, new_run(db, repo, {A: "passed"}, mode="single")) == []
    assert case.state == CaseState.NOTIFIED


def test_other_repositories_are_not_touched(db, repo):
    other = Repository(team_id=repo.team_id + 1, full_name="u/app", branch="main")
    db.add(other)
    db.commit()
    case = add_case(db, other, [A])
    assert fixer.check_fixes(db, repo, new_run(db, repo, {A: "passed"})) == []
    assert case.state == CaseState.NOTIFIED


def test_worker_closes_the_case_on_the_next_push(db, repo, monkeypatch):
    db.add(TestRun(repo_id=repo.id, commit_sha="bad", status="ok", results={A: "failed"}))
    case = add_case(db, repo, [A])
    monkeypatch.setattr(runner, "run_tests", lambda path, sha, test_ids=None, mode="full":
                        RunResult(status="ok", results={A: "passed"}))
    assert worker.process_push(db, repo.id, "fix1") is None  # nothing new fails, so no new case
    assert db.get(RegressionCase, case.id).state == CaseState.FIXED
