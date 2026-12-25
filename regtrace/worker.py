"""The worker: takes jobs from the `jobs` table and moves each case through the 8 steps.

Run it with:
    python -m regtrace.worker          (keeps running, checks for work every 2 seconds)
    python -m regtrace.worker --once   (does all waiting jobs, then stops; handy for testing)

Case states, in order:
    DETECTED -> TRIAGING -> FLAKY | ENV_DRIFT | CONFIRMED
    CONFIRMED -> BISECTING -> CULPRIT_FOUND | INCONCLUSIVE
    CULPRIT_FOUND -> EXPLAINING -> NOTIFYING -> NOTIFIED | NOTIFY_FAILED
    NOTIFIED -> FIXED | TEST_REMOVED (done later by the fix tracker)
    any step that crashes -> ERROR (the message is saved on the case)
"""
import argparse
import dataclasses
import logging
import subprocess
import time
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from regtrace import watcher
from regtrace.config import settings
from regtrace.db import SessionLocal
from regtrace.models import CaseStep, Job, Membership, RegressionCase, Repository, TestRun, User
from regtrace.pipeline import (bisector, context, explainer, fixer, hunk_undo, notifier, repo_path, rules, runner,
                               triage, verifier)
from regtrace.states import CaseState, EvidenceLevel, JobKind, JobState, TriageResult

log = logging.getLogger("regtrace.worker")

LEASE = timedelta(minutes=30)   # a job not finished in this time goes back to the queue
MAX_ATTEMPTS = 3
MAX_COMMIT_MESSAGE = 2000  # characters kept of the guilty commit's message


def utcnow():
    return datetime.now(timezone.utc)


def to_jsonable(value):
    """Turn dataclasses and sets into plain JSON values so they can be saved in case_steps.output."""
    if dataclasses.is_dataclass(value):
        return to_jsonable(dataclasses.asdict(value))
    if isinstance(value, dict):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [to_jsonable(v) for v in value]
    return value


# --------------------------------------------------------------------------- job queue

def claim_job(db: Session) -> Job | None:
    """Take the oldest waiting job (or one whose lease ran out). SKIP LOCKED lets two workers run safely.
    Loading past cases waits until new pushes and reports are done: those are what people are waiting for."""
    now = utcnow()
    query = (
        select(Job)
        .where(or_(Job.state == JobState.QUEUED, and_(Job.state == JobState.RUNNING, Job.lease_until < now)))
        .where(Job.attempts < MAX_ATTEMPTS)
        .order_by(Job.kind == JobKind.HISTORY, Job.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    job = db.scalars(query).first()
    if job is None:
        return None
    job.state = JobState.RUNNING
    job.lease_until = now + LEASE
    job.attempts += 1
    db.commit()
    return job


def handle_job(db: Session, job: Job) -> None:
    try:
        if job.kind == JobKind.RUN:
            process_push(db, job.payload["repo_id"], job.payload["sha"])
        elif job.kind == JobKind.MANUAL:
            process_manual_report(db, job.payload)
        elif job.kind == JobKind.HISTORY:
            counts = process_history(db, job.payload["repo_id"], job.payload.get("since"))
            job.payload = {**job.payload, **counts}  # shown on the Cases screen
        else:
            raise ValueError(f"unknown job kind {job.kind}")
        job.state = JobState.DONE
        job.last_error = None
    except NotImplementedError as exc:
        # A module is not built yet: retrying will not help.
        log.warning("job %s stopped: %s", job.id, exc)
        db.rollback()
        job.state = JobState.FAILED
        job.last_error = str(exc)
    except Exception as exc:  # our own bug or a temporary problem: try again later
        log.exception("job %s failed", job.id)
        db.rollback()
        job.state = JobState.FAILED if job.attempts >= MAX_ATTEMPTS else JobState.QUEUED
        job.last_error = f"{type(exc).__name__}: {exc}"
    db.commit()


# --------------------------------------------------------------------------- detection

def process_push(db: Session, repo_id: int, sha: str) -> RegressionCase | None:
    """Run the full suite on the new push and open a case for tests that passed before and fail now."""
    repo = db.get(Repository, repo_id)
    path = repo_path(repo.full_name)

    result = runner.run_tests(path, sha)
    previous = db.scalars(
        select(TestRun)
        .where(TestRun.repo_id == repo.id, TestRun.status == "ok", TestRun.mode == "full",
               TestRun.commit_sha != sha)
        .order_by(TestRun.id.desc())
        .limit(1)
    ).first()
    if result.status == "ok":
        # A test file that cannot be imported has no result per test. Tests we already know about (from the
        # last run and from open cases) get "error" instead of looking deleted.
        known = set(previous.results) if previous else set()
        runner.spread_load_errors(result, sorted(known | open_case_tests(db, repo.id)))
    run = TestRun(repo_id=repo.id, commit_sha=sha, mode="full", status=result.status,
                  results=result.results, env_image=result.env_image, duration=result.duration)
    db.add(run)
    db.commit()
    if result.status != "ok":
        log.info("run %s on %s: %s, no case opened", run.id, sha[:8], result.status)
        return None

    try:
        fixer.check_fixes(db, repo, run)
    except NotImplementedError as exc:
        log.info("%s", exc)

    if previous is None:
        log.info("first run for %s: saved as the starting point", repo.full_name)
        return None

    passed_before = {t for t, r in previous.results.items() if r == "passed"}
    newly_failing = sorted(result.failed() & passed_before)
    still_open = open_case_tests(db, repo.id)
    newly_failing = [t for t in newly_failing if t not in still_open]
    if not newly_failing:
        return None

    case = RegressionCase(repo_id=repo.id, good_sha=previous.commit_sha, bad_sha=sha,
                          test_ids=newly_failing, state=CaseState.DETECTED)
    db.add(case)
    db.flush()
    save_step(db, case, "detect", {"failures": {t: result.details.get(t, {}) for t in newly_failing}})
    db.commit()
    advance_case(db, case)
    return case


def process_manual_report(db: Session, payload: dict) -> RegressionCase | None:
    """A student used the Report Regression screen. Payload: repo_id, test_id, bad_sha, good_sha (optional)."""
    repo = db.get(Repository, payload["repo_id"])
    if payload["test_id"] in open_case_tests(db, repo.id):
        # An open case already tracks this test: a second report of it (the screen also checks, but two reports
        # sent at the same moment, or a push that found it first, can still arrive here). No second case.
        log.info("report for %s skipped: an open case already tracks it", payload["test_id"])
        return None
    good = payload.get("good_sha")
    if not good:
        good = last_commit_where_passed(db, repo.id, payload["test_id"])
    if not good:
        raise ValueError("no known good commit for this test; ask the student to enter one")
    case = RegressionCase(repo_id=repo.id, good_sha=good, bad_sha=payload["bad_sha"],
                          test_ids=[payload["test_id"]], state=CaseState.DETECTED)
    db.add(case)
    db.flush()
    save_step(db, case, "detect", {"manual": True, "reported_by": payload.get("user_id")})
    db.commit()
    advance_case(db, case)
    return case


# --------------------------------------------------------------------------- past commits ("Load past cases")

def process_history(db: Session, repo_id: int, since: str | None = None) -> dict:
    """Run the tests on the last commits, oldest first, and open the cases RegTrace would have opened had it
    been watching at the time. So someone who connects a repository today also sees what broke before.
    `since` is the last commit already seen: then only that one and the newer ones are tested.
    Nothing is sent to Discord. Returns {"commits": how many were tested, "added": how many cases are new}."""
    repo = db.get(Repository, repo_id)
    path = watcher.update_copy(repo.full_name, watcher.token_for(repo.full_name))
    commits = past_commits(path, repo.last_checked_sha or f"origin/{repo.branch}", settings.history_commits)
    shas = [sha for sha, _ in commits]
    if since in shas:
        commits = commits[shas.index(since):]

    # 1. Test every commit
    history = []  # (commit, its date, RunResult), oldest first. A commit whose tests cannot run is left out.
    for sha, date in commits:
        result = runner.run_tests(path, sha)
        if result.status != "ok":
            continue
        if history:
            runner.spread_load_errors(result, sorted(history[-1][2].results))
        history.append((sha, date, result))
    for sha, _, result in history:  # saved together, newest last: the next push is compared with the newest one
        db.add(TestRun(repo_id=repo.id, commit_sha=sha, mode="full", status="ok", results=result.results,
                       env_image=result.env_image, duration=result.duration))
    db.commit()

    # 2. Open a case wherever a test went from passing to failing
    known = cases_of(db, repo.id)  # cases we had before: their breaks are not added a second time
    for i in range(1, len(history)):
        (good, _, before), (bad, date, after) = history[i - 1], history[i]
        flaky = {t for c in cases_of(db, repo.id) if c.state == CaseState.FLAKY for t in c.test_ids}  # one is enough
        broke = [t for t in sorted(after.failed() & before.passed())
                 if t not in flaky and not already_has_case(known, t, history[i:])]
        if not broke:
            continue
        case = RegressionCase(repo_id=repo.id, good_sha=good, bad_sha=bad, test_ids=broke,
                              state=CaseState.DETECTED, opened_at=date.astimezone(timezone.utc))
        db.add(case)
        db.flush()
        save_step(db, case, "detect", {"history": True, "failures": {t: after.details.get(t, {}) for t in broke}})
        db.commit()
        advance_case(db, case)
        _close_if_fixed_later(db, case, history[i + 1:])

    number_by_date(db, repo.id)
    added = len(cases_of(db, repo.id)) - len(known)
    log.info("past cases for %s: %s commits tested, %s cases added", repo.full_name, len(history), added)
    return {"commits": len(history), "added": added}


def past_commits(path: str, newest: str, count: int) -> list[tuple[str, datetime]]:
    """(commit, its date) of the last `count` commits up to `newest`, oldest first. Like the bisector, it follows
    only the watched branch's own line, so a merged pull request is one step."""
    done = subprocess.run(["git", "log", "--first-parent", f"--max-count={count}", "--format=%H %cI", newest, "--"],
                          cwd=path, capture_output=True, text=True, check=True, timeout=60)
    lines = [line.split() for line in done.stdout.splitlines()]
    return [(sha, datetime.fromisoformat(date)) for sha, date in reversed(lines)]


def cases_of(db: Session, repo_id: int) -> list[RegressionCase]:
    return list(db.scalars(select(RegressionCase).where(RegressionCase.repo_id == repo_id)))


def number_by_date(db: Session, repo_id: int) -> None:
    """Case 1 is the oldest, case 2 the next one, and so on. Cases loaded from past commits can be older than
    ones we already had, so the numbers are given again. Web addresses use the case id, so no link breaks."""
    cases = list(db.scalars(select(RegressionCase).where(RegressionCase.repo_id == repo_id)
                            .order_by(RegressionCase.opened_at, RegressionCase.id)))
    if [c.number for c in cases] == list(range(1, len(cases) + 1)):
        return
    for case in cases:
        case.number = -case.number  # out of the way first: two cases may never share a number, not even briefly
    db.flush()
    for number, case in enumerate(cases, start=1):
        case.number = number
    db.commit()


def already_has_case(cases: list[RegressionCase], test_id: str, history_from_break: list) -> bool:
    """Do we already have a case for this break? `history_from_break` starts at the commit that broke the test."""
    broken = set()  # the commits in a row on which the test fails
    for sha, _, result in history_from_break:
        if test_id not in result.failed():
            break
        broken.add(sha)
    still_failing = len(broken) == len(history_from_break)  # not fixed even on the newest commit
    return any(test_id in c.test_ids
               and (broken & {c.bad_sha, c.culprit_sha} or (still_failing and c.state not in CaseState.NOT_OPEN))
               for c in cases)


def _close_if_fixed_later(db: Session, case: RegressionCase, later: list) -> None:
    """A later commit in the history may already have fixed it. Same rules as the fix tracker."""
    if case.state not in fixer.OPEN:
        return
    for sha, date, result in later:
        state = fixer.new_state(case, result.results)
        if state is None:
            continue
        case.state = state
        if state == CaseState.FIXED:
            case.fixed_at = date.astimezone(timezone.utc)
        save_step(db, case, "fix", {"state": state, "commit": sha,
                                    "results": {t: result.results.get(t, "missing") for t in case.test_ids}})
        db.commit()
        return


def from_history(case: RegressionCase) -> bool:
    """Was this case made by "Load past cases"? Then it is old news and nobody gets a message about it."""
    return any(s.step_name == "detect" and (s.output or {}).get("history") for s in case.steps)


def open_case_tests(db: Session, repo_id: int) -> set[str]:
    cases = db.scalars(select(RegressionCase).where(RegressionCase.repo_id == repo_id,
                                                    RegressionCase.state.not_in(CaseState.NOT_OPEN)))
    return {t for c in cases for t in c.test_ids}


def last_commit_where_passed(db: Session, repo_id: int, test_id: str) -> str | None:
    runs = db.scalars(select(TestRun).where(TestRun.repo_id == repo_id, TestRun.status == "ok")
                      .order_by(TestRun.id.desc()))
    for run in runs:
        if run.results.get(test_id) == "passed":
            return run.commit_sha
    return None


# --------------------------------------------------------------------------- the case state machine

def save_step(db: Session, case: RegressionCase, name: str, output=None, error: str | None = None,
              started: datetime | None = None) -> CaseStep:
    attempt = sum(1 for s in case.steps if s.step_name == name) + 1
    step = CaseStep(case_id=case.id, step_name=name, attempt=attempt, output=to_jsonable(output),
                    started_at=started or utcnow(), finished_at=utcnow(), error=error)
    db.add(step)
    case.steps.append(step)
    return step


def commit_message(path: str, sha: str) -> str | None:
    """The guilty commit's message, for Case Detail and the Cases search. None if git cannot read it."""
    try:
        done = subprocess.run(["git", "log", "-1", "--format=%B", sha], cwd=path,
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    text = done.stdout.strip() if done.returncode == 0 else ""
    return text[:MAX_COMMIT_MESSAGE] or None


def find_author(db: Session, repo: Repository, email: str | None) -> User | None:
    """Match the commit email to a team member's commit emails (set on the Profile screen)."""
    if not email:
        return None
    members = db.scalars(select(User).join(Membership).where(Membership.team_id == repo.team_id))
    for user in members:
        if email.lower() in [e.lower() for e in (user.commit_emails or [])]:
            return user
    return None


def failure_details(case: RegressionCase, test_id: str) -> dict:
    for step in case.steps:
        if step.step_name == "detect" and step.output and "failures" in step.output:
            return step.output["failures"].get(test_id, {})
    return {}


def advance_case(db: Session, case: RegressionCase) -> None:
    """Move the case forward one state at a time until it reaches a finished state.

    Every state change is committed before the next step starts, so if the worker stops,
    the case continues from its last saved state.
    """
    while case.state not in CaseState.FINISHED:
        before = case.state
        started = utcnow()
        try:
            step_name = _do_one_step(db, case, started)
        except NotImplementedError as exc:
            _fail(db, case, before, str(exc), started)
            return
        except Exception as exc:
            log.exception("case %s failed in state %s", case.id, before)
            _fail(db, case, before, f"{type(exc).__name__}: {exc}", started)
            return
        db.commit()
        log.info("case %s: %s -> %s (%s)", case.id, before, case.state, step_name)


def _fail(db: Session, case: RegressionCase, state: str, message: str, started: datetime) -> None:
    db.rollback()
    save_step(db, case, state.lower(), error=message, started=started)
    case.state = CaseState.ERROR
    case.error_message = f"Stopped in {state}: {message}"
    db.commit()


def _do_one_step(db: Session, case: RegressionCase, started: datetime) -> str:
    repo = case.repository
    path = repo_path(repo.full_name)
    test_id = case.test_ids[0]

    if case.state == CaseState.DETECTED:
        case.state = CaseState.TRIAGING
        return "start"

    if case.state == CaseState.TRIAGING:
        # Each test is judged on its own, so one random test cannot make real failures look FLAKY.
        verdicts = triage.triage_each(path, case.good_sha, case.bad_sha, case.test_ids)
        groups = {}
        for test in case.test_ids:
            groups.setdefault(verdicts[test], []).append(test)
        # This case keeps the real failures if there are any. Every other group becomes a case of its own.
        keep = next(v for v in (TriageResult.REAL, TriageResult.FLAKY, TriageResult.ENV_DRIFT) if v in groups)
        for verdict, tests in groups.items():
            if verdict != keep:
                _split_off(db, case, tests, verdict)
        case.test_ids = groups[keep]
        save_step(db, case, "triage", {"result": keep, "tests": verdicts}, started=started)
        if keep == TriageResult.REAL:
            case.state = CaseState.CONFIRMED
        else:
            case.state = CLOSED_BY_TRIAGE[keep]
            _team_message(db, case)
        return "triage"

    if case.state == CaseState.CONFIRMED:
        case.state = CaseState.BISECTING
        return "start bisect"

    if case.state == CaseState.BISECTING:
        result = bisector.bisect(path, case.good_sha, case.bad_sha, test_id)
        save_step(db, case, "bisect", result, started=started)
        if result.culprit and result.confirmed:
            case.culprit_sha = result.culprit
            case.author_email = result.author_email
            case.commit_message = commit_message(path, result.culprit)
            author = find_author(db, repo, result.author_email)
            case.author_id = author.id if author else None
            case.state = CaseState.CULPRIT_FOUND
        else:
            case.state = CaseState.INCONCLUSIVE
            _team_message(db, case)
        return "bisect"

    if case.state == CaseState.CULPRIT_FOUND:
        case.state = CaseState.EXPLAINING
        return "start explain"

    if case.state == CaseState.EXPLAINING:
        _explain(db, case, path, test_id, started)
        case.state = CaseState.NOTIFYING
        return "explain"

    if case.state == CaseState.NOTIFYING:
        if from_history(case):
            save_step(db, case, "notify", {"sent": False, "history": True}, started=started)
            case.state = CaseState.NOTIFY_FAILED  # shown as "Open, message not sent", which is the truth
            return "notify"
        result = notifier.notify(db, case)
        save_step(db, case, "notify", result, started=started)
        case.state = CaseState.NOTIFIED if result.sent else CaseState.NOTIFY_FAILED
        return "notify"

    raise ValueError(f"no step for state {case.state}")


def _explain(db: Session, case: RegressionCase, path: str, test_id: str, started: datetime) -> None:
    """Steps 4 to 7. If any of them fails, the student still gets the facts (NFR-4): never stop the case here."""
    try:
        bundle = context.build_context(path, case.culprit_sha, test_id, failure_details(case, test_id))
        save_step(db, case, "context", {"tokens": bundle.tokens, "dropped": bundle.dropped,
                                        "parts": list(bundle.parts)}, started=started)
        rule_type = rules.classify(bundle)
        save_step(db, case, "rules", {"bug_type": rule_type})
        try:
            answer = explainer.explain(bundle, rule_type)
            save_step(db, case, "explain", answer)
        except explainer.ExplainError as exc:
            answer = None
            save_step(db, case, "explain", error=str(exc))
        verdict = verifier.verify(bundle, answer, rule_type)
        verdict = hunk_undo.prove(path, case.culprit_sha, test_id, verdict)  # "verified" needs a test run
        save_step(db, case, "verify", {"level": verdict.level, "checks": verdict.checks})
    except Exception as exc:  # includes NotImplementedError while the AI part is being built
        log.warning("case %s: explanation skipped, facts only (%s)", case.id, exc)
        save_step(db, case, "explain", error=f"facts only: {exc}", started=started)
        case.evidence_level = EvidenceLevel.FACTS_ONLY
        case.bug_type = case.bug_type or "other"
        case.bug_type_source = case.bug_type_source or "rule"
        return

    if rule_type != "unknown":
        case.bug_type, case.bug_type_source = rule_type, "rule"
    elif verdict.explanation is not None:
        case.bug_type, case.bug_type_source = verdict.explanation.bug_type, "ai"
    else:
        case.bug_type, case.bug_type_source = "other", "rule"
    if verdict.explanation is not None:
        case.explanation = verdict.explanation.explanation
        case.suspect_function = verdict.explanation.suspect_function
    case.evidence_level = verdict.level


CLOSED_BY_TRIAGE = {TriageResult.FLAKY: CaseState.FLAKY, TriageResult.ENV_DRIFT: CaseState.ENV_DRIFT}


def _split_off(db: Session, case: RegressionCase, tests: list[str], verdict: str) -> RegressionCase:
    """Flaky or environment tests found inside a case get a case of their own with a team message."""
    other = RegressionCase(repo_id=case.repo_id, good_sha=case.good_sha, bad_sha=case.bad_sha,
                           test_ids=tests, state=CLOSED_BY_TRIAGE[verdict])
    db.add(other)
    db.flush()
    save_step(db, other, "detect", {"failures": {t: failure_details(case, t) for t in tests},
                                    "split_from": case.id, **({"history": True} if from_history(case) else {})})
    save_step(db, other, "triage", {"result": verdict})
    _team_message(db, other)
    log.info("case %s: %s split off into case %s (%s)", case.id, ", ".join(tests), other.id, verdict)
    return other


def _team_message(db: Session, case: RegressionCase) -> None:
    """FLAKY, ENV_DRIFT and INCONCLUSIVE cases: tell the team without blaming anyone."""
    if from_history(case):
        return  # No messages about old breaks
    try:
        result = notifier.notify_team(db, case)
        save_step(db, case, "notify_team", result)
    except NotImplementedError as exc:
        save_step(db, case, "notify_team", error=str(exc))


# --------------------------------------------------------------------------- main loop

def run_forever(once: bool = False) -> None:
    last_poll = float("-inf")
    watcher_warned = False
    while True:
        with SessionLocal() as db:
            if not once and time.monotonic() - last_poll >= settings.poll_seconds:
                last_poll = time.monotonic()
                try:
                    created = watcher.poll_all(db)
                    if created:
                        log.info("watcher created %s job(s)", created)
                except NotImplementedError as exc:
                    if not watcher_warned:
                        log.warning("%s", exc)
                        watcher_warned = True
            job = claim_job(db)
            if job is not None:
                log.info("job %s (%s) started", job.id, job.kind)
                handle_job(db, job)
                continue
        if once:
            return
        time.sleep(2)


def setup_logging() -> None:
    """Our own steps at INFO. httpx would log every request URL at INFO, and a Discord webhook URL contains its
    secret token (seen in testing), so httpx and httpcore only log warnings and errors."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)


def main() -> None:
    parser = argparse.ArgumentParser(description="Regression tracing worker")
    parser.add_argument("--once", action="store_true", help="do all waiting jobs, then stop")
    args = parser.parse_args()
    setup_logging()
    run_forever(once=args.once)


if __name__ == "__main__":
    main()
