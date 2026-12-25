"""Tests for the worker's state machine, with every module replaced by a fake.

When you finish your module, add your own tests in a new file (e.g. tests/test_rules.py).
"""
from sqlalchemy import select

from regtrace import worker
from regtrace.models import Job, Membership, Notification, RegressionCase, Repository, Team, TestRun, User
from regtrace.pipeline import bisector, context, explainer, fixer, hunk_undo, notifier, rules, runner, triage, verifier
from regtrace.pipeline.types import BisectResult, Bundle, Explanation, NotifyResult, RunResult, Verdict
from regtrace.states import CaseState, EvidenceLevel, JobKind, JobState, TriageResult

TEST = "tests/test_fines.py::test_fine_one_day_late"


def make_repo(db):
    ali = User(github_id=1, login="ali", commit_emails=["ali@example.com"])
    db.add(ali)
    db.flush()
    team = Team(name="T", leader_id=ali.id)
    db.add(team)
    db.flush()
    db.add(Membership(user_id=ali.id, team_id=team.id, role="leader"))
    repo = Repository(team_id=team.id, full_name="t/app", branch="main")
    db.add(repo)
    db.add(TestRun(repo_id=1, commit_sha="good", status="ok", results={TEST: "passed"}))
    db.commit()
    return repo, ali


def fake_all(monkeypatch, triage_result=TriageResult.REAL, explain_fails=False):
    sent = []
    monkeypatch.setattr(runner, "run_tests", lambda path, sha, test_ids=None, mode="full":
                        RunResult(status="ok", results={TEST: "failed"}, details={TEST: {"message": "assert 0 == 0.5"}}))
    monkeypatch.setattr(fixer, "check_fixes", lambda db, repo, run: [])
    monkeypatch.setattr(triage, "triage_each", lambda path, good, bad, tests: {t: triage_result for t in tests})
    monkeypatch.setattr(bisector, "bisect", lambda *a: BisectResult(culprit="culprit", confirmed=True,
                                                                    author_email="ALI@example.com"))
    monkeypatch.setattr(context, "build_context", lambda *a: Bundle(parts={"diff": "..."}, names={"calculate_fine"}))
    monkeypatch.setattr(rules, "classify", lambda b: "unknown")

    def fake_explain(bundle, rule_type):
        if explain_fails:
            raise explainer.ExplainError("Ollama is down")
        return Explanation(bug_type="condition_changed", explanation="The condition changed.",
                           suspect_function="calculate_fine")
    monkeypatch.setattr(explainer, "explain", fake_explain)
    monkeypatch.setattr(verifier, "verify", lambda bundle, e, r: Verdict(
        level=EvidenceLevel.SUPPORTED if e else EvidenceLevel.FACTS_ONLY, explanation=e))

    def fake_notify(db, case):
        sent.append(case.id)
        return NotifyResult(sent=True, message_id="m1")
    monkeypatch.setattr(notifier, "notify", fake_notify)
    monkeypatch.setattr(notifier, "notify_team", lambda db, case: NotifyResult(sent=True))
    return sent


def test_full_flow_reaches_notified(db, monkeypatch):
    repo, ali = make_repo(db)
    sent = fake_all(monkeypatch)
    case = worker.process_push(db, repo.id, "bad")
    assert case.state == CaseState.NOTIFIED
    assert case.culprit_sha == "culprit"
    assert case.author_id == ali.id                  # email matched without caring about upper/lower case
    assert case.bug_type == "condition_changed" and case.bug_type_source == "ai"
    assert sent == [case.id]
    assert [s.step_name for s in case.steps] == ["detect", "triage", "bisect", "context", "rules", "explain", "verify", "notify"]


def test_an_answer_proven_by_undoing_it_is_verified(db, monkeypatch):
    repo, _ = make_repo(db)
    fake_all(monkeypatch)
    monkeypatch.setattr(verifier, "verify", lambda bundle, e, r: Verdict(level=EvidenceLevel.UNVERIFIED, explanation=e))
    monkeypatch.setattr(hunk_undo, "undo_fixes_test", lambda path, sha, test_id, function: True)
    case = worker.process_push(db, repo.id, "bad")
    assert case.evidence_level == EvidenceLevel.VERIFIED
    checked = next(s for s in case.steps if s.step_name == "verify")
    assert checked.output == {"level": "verified", "checks": {"undo_fixes_test": True}}


def test_flaky_case_stops_and_blames_nobody(db, monkeypatch):
    repo, _ = make_repo(db)
    sent = fake_all(monkeypatch, triage_result=TriageResult.FLAKY)
    case = worker.process_push(db, repo.id, "bad")
    assert case.state == CaseState.FLAKY
    assert case.author_id is None and sent == []


FINE_2 = "tests/test_fines.py::test_fine_several_days_late"
RANDOM = "tests/test_books.py::test_recommend_gives_an_available_book"
OLD_DATE = "tests/test_members.py::test_new_card_is_valid"


def fake_mixed_push(monkeypatch, verdicts: dict[str, str]):
    """A push that breaks every test in `verdicts`; triage then gives each test its own verdict."""
    team_sent = []
    monkeypatch.setattr(runner, "run_tests", lambda path, sha, test_ids=None, mode="full": RunResult(
        status="ok", results={t: "failed" for t in verdicts}, details={t: {"message": f"{t} failed"} for t in verdicts}))
    monkeypatch.setattr(triage, "triage_each", lambda path, good, bad, tests: {t: verdicts[t] for t in tests})
    monkeypatch.setattr(notifier, "notify_team", lambda db, case: (team_sent.append(case.id), NotifyResult(sent=True))[1])
    return team_sent


def test_one_random_test_does_not_hide_real_failures(db, monkeypatch):
    """Found in testing: 4 broken fine tests and the random recommend test in one case made it all FLAKY."""
    repo, ali = make_repo(db)
    db.add(TestRun(repo_id=repo.id, commit_sha="good", status="ok", results={TEST: "passed", FINE_2: "passed",
                                                                             RANDOM: "passed"}))
    db.commit()
    sent = fake_all(monkeypatch)
    team_sent = fake_mixed_push(monkeypatch, {TEST: TriageResult.REAL, FINE_2: TriageResult.REAL,
                                              RANDOM: TriageResult.FLAKY})
    case = worker.process_push(db, repo.id, "bad")

    assert case.state == CaseState.NOTIFIED and case.test_ids == [TEST, FINE_2]
    assert case.author_id == ali.id and sent == [case.id]  # the author is told about the real failures
    triage_step = next(s for s in case.steps if s.step_name == "triage")
    assert triage_step.output["result"] == "REAL" and triage_step.output["tests"][RANDOM] == "FLAKY"

    flaky = db.scalars(select(RegressionCase).where(RegressionCase.id != case.id)).one()
    assert flaky.state == CaseState.FLAKY and flaky.test_ids == [RANDOM] and flaky.author_id is None
    assert team_sent == [flaky.id]                        # a team message that blames nobody
    detect = next(s for s in flaky.steps if s.step_name == "detect")
    assert detect.output == {"failures": {RANDOM: {"message": f"{RANDOM} failed"}}, "split_from": case.id}


def test_flaky_and_environment_tests_get_one_case_each(db, monkeypatch):
    repo, _ = make_repo(db)
    db.add(TestRun(repo_id=repo.id, commit_sha="good", status="ok", results={RANDOM: "passed", OLD_DATE: "passed"}))
    db.commit()
    sent = fake_all(monkeypatch)
    team_sent = fake_mixed_push(monkeypatch, {RANDOM: TriageResult.FLAKY, OLD_DATE: TriageResult.ENV_DRIFT})
    case = worker.process_push(db, repo.id, "bad")
    assert case.state == CaseState.FLAKY and case.test_ids == [RANDOM]
    other = db.scalars(select(RegressionCase).where(RegressionCase.id != case.id)).one()
    assert other.state == CaseState.ENV_DRIFT and other.test_ids == [OLD_DATE]
    assert sorted(team_sent) == sorted([case.id, other.id]) and sent == []


def test_ai_down_still_sends_facts(db, monkeypatch):
    repo, _ = make_repo(db)
    sent = fake_all(monkeypatch, explain_fails=True)
    case = worker.process_push(db, repo.id, "bad")
    assert case.state == CaseState.NOTIFIED
    assert case.evidence_level == EvidenceLevel.FACTS_ONLY and case.explanation is None
    assert sent == [case.id]


def test_unbuilt_ai_module_still_sends_facts(db, monkeypatch):
    repo, _ = make_repo(db)
    fake_all(monkeypatch)
    def not_built(*a):
        raise NotImplementedError("context not built")
    monkeypatch.setattr(context, "build_context", not_built)
    case = worker.process_push(db, repo.id, "bad")
    assert case.state == CaseState.NOTIFIED and case.evidence_level == EvidenceLevel.FACTS_ONLY


def test_unbuilt_step_marks_case_error(db, monkeypatch):
    repo, _ = make_repo(db)
    fake_all(monkeypatch)
    def not_built(*a):
        raise NotImplementedError("bisect not built")
    monkeypatch.setattr(bisector, "bisect", not_built)
    case = worker.process_push(db, repo.id, "bad")
    assert case.state == CaseState.ERROR and "bisect not built" in case.error_message


def test_same_failure_does_not_open_a_second_case(db, monkeypatch):
    repo, _ = make_repo(db)
    fake_all(monkeypatch)
    assert worker.process_push(db, repo.id, "bad") is not None
    assert worker.process_push(db, repo.id, "bad2") is None   # still failing: no new case
    assert db.query(RegressionCase).count() == 1


def manual_payload(repo, ali):
    return {"repo_id": repo.id, "test_id": TEST, "bad_sha": "bad", "good_sha": "good", "user_id": ali.id}


def test_second_manual_report_of_an_open_test_makes_no_second_case(db, monkeypatch):
    repo, ali = make_repo(db)
    fake_all(monkeypatch)
    assert worker.process_manual_report(db, manual_payload(repo, ali)) is not None
    assert worker.process_manual_report(db, manual_payload(repo, ali)) is None   # two reports at the same moment
    assert db.query(RegressionCase).count() == 1


def test_manual_report_after_the_case_ended_in_error_opens_a_new_case(db, monkeypatch):
    repo, ali = make_repo(db)
    fake_all(monkeypatch)
    first = worker.process_manual_report(db, manual_payload(repo, ali))
    first.state = CaseState.ERROR
    db.commit()
    second = worker.process_manual_report(db, manual_payload(repo, ali))
    assert second is not None and second.id != first.id
    assert [c.number for c in db.query(RegressionCase).order_by(RegressionCase.id)] == [1, 2]


def test_push_that_finds_the_test_first_blocks_a_late_manual_report(db, monkeypatch):
    repo, ali = make_repo(db)
    fake_all(monkeypatch)
    assert worker.process_push(db, repo.id, "bad") is not None
    assert worker.process_manual_report(db, manual_payload(repo, ali)) is None
    assert db.query(RegressionCase).count() == 1


def test_job_queue_runs_a_job(db, monkeypatch):
    repo, _ = make_repo(db)
    fake_all(monkeypatch)
    db.add(Job(kind=JobKind.RUN, payload={"repo_id": repo.id, "sha": "bad"}))
    db.commit()
    worker.run_forever(once=True)
    db.expire_all()
    job = db.query(Job).one()
    assert job.state == JobState.DONE and job.attempts == 1
    assert db.query(RegressionCase).one().state == CaseState.NOTIFIED


def test_unbuilt_runner_fails_job_without_retry(db, monkeypatch):
    repo, _ = make_repo(db)
    db.add(Job(kind=JobKind.RUN, payload={"repo_id": repo.id, "sha": "bad"}))
    db.commit()

    def unbuilt(*args, **kwargs):
        raise NotImplementedError("runner.run_tests is not built yet")
    monkeypatch.setattr(runner, "run_tests", unbuilt)  # the real runner is built now, so pretend it is not
    worker.run_forever(once=True)
    db.expire_all()
    job = db.query(Job).one()
    assert job.state == JobState.FAILED and "not built yet" in job.last_error


def test_webhook_links_are_not_written_to_the_log(caplog):
    """httpx logs each request URL at INFO; a Discord webhook URL holds its secret token."""
    import logging
    worker.setup_logging()
    caplog.set_level(logging.INFO)  # pytest's own level for the root logger; httpx keeps its own WARNING
    logging.getLogger("httpx").info('HTTP Request: POST https://discord.com/api/webhooks/1/SECRET "200 OK"')
    worker.log.info("case 1: NOTIFYING -> NOTIFIED (notify)")
    assert "SECRET" not in caplog.text and "NOTIFIED" in caplog.text
    assert logging.getLogger("httpcore").getEffectiveLevel() == logging.WARNING


def test_syntax_error_in_a_file_opens_a_case_for_its_tests(db, monkeypatch):
    """Found in testing: a missing "]" in fines.py made pytest skip the whole test file, and no case opened."""
    repo, ali = make_repo(db)
    sent = fake_all(monkeypatch)
    file_error = "tests/test_fines.py::tests.test_fines"
    monkeypatch.setattr(runner, "run_tests", lambda path, sha, test_ids=None, mode="full": RunResult(
        status="ok", results={file_error: "error"},
        details={file_error: {"message": "collection failure", "traceback": ["E   SyntaxError"]}}))
    case = worker.process_push(db, repo.id, "bad")
    assert case is not None and case.test_ids == [TEST] and case.state == CaseState.NOTIFIED
    assert sent == [case.id]
    saved = db.scalars(select(TestRun).where(TestRun.commit_sha == "bad")).one()
    assert saved.results[TEST] == "error"  # saved too, so the next push compares against it


def test_open_case_in_a_file_that_cannot_be_imported_stays_open(db, monkeypatch):
    repo, ali = make_repo(db)
    db.add(TestRun(repo_id=repo.id, commit_sha="bad", status="ok", results={TEST: "failed"}))
    case = RegressionCase(repo_id=repo.id, good_sha="good", bad_sha="bad", test_ids=[TEST],
                          state=CaseState.NOTIFIED)
    db.add(case)
    db.commit()
    file_error = "tests/test_fines.py::tests.test_fines"
    monkeypatch.setattr(runner, "run_tests", lambda path, sha, test_ids=None, mode="full": RunResult(
        status="ok", results={file_error: "error"}, details={file_error: {"message": "collection failure"}}))
    worker.process_push(db, repo.id, "worse")
    assert db.get(RegressionCase, case.id).state == CaseState.NOTIFIED  # not TEST_REMOVED


def test_guilty_commit_message_is_saved_on_the_case(db, monkeypatch):
    repo, _ = make_repo(db)
    fake_all(monkeypatch)
    asked = []
    monkeypatch.setattr(worker, "commit_message", lambda path, sha: (asked.append(sha), "Only fine late books")[1])
    case = worker.process_push(db, repo.id, "bad")
    assert case.commit_message == "Only fine late books" and asked == ["culprit"]
