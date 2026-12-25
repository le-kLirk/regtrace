"""Fix tracker.

After every new full test run, closes cases whose failing tests pass again. A deleted or
skipped test is not counted as fixed (state TEST_REMOVED instead).

States: NOTIFIED / INCONCLUSIVE -> FIXED | TEST_REMOVED. NOTIFY_FAILED cases are
closed too: the student may have fixed the bug after seeing it on the website. A case that the worker
is still working on is never touched, and FLAKY / ENV_DRIFT cases were never anybody's bug.

The team message for flaky and environment cases is sent by the worker with notifier.notify_team().
"""
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from regtrace.models import CaseStep, RegressionCase, Repository, TestRun
from regtrace.states import CaseState

OPEN = [CaseState.NOTIFIED, CaseState.NOTIFY_FAILED, CaseState.INCONCLUSIVE]
FAILING = ("failed", "error")


def new_state(case: RegressionCase, results: dict[str, str]) -> str | None:
    """FIXED when every test of the case passed, TEST_REMOVED when the others passed but one or more
    tests were deleted or skipped, None (stay open) while any test still fails."""
    outcomes = [results.get(test_id) for test_id in case.test_ids]  # None: the test is gone
    if any(outcome in FAILING for outcome in outcomes):
        return None
    if all(outcome == "passed" for outcome in outcomes):
        return CaseState.FIXED
    return CaseState.TEST_REMOVED


def check_fixes(db: Session, repo: Repository, run: TestRun) -> list[int]:
    """Return the ids of the cases that changed to FIXED or TEST_REMOVED."""
    if run.status != "ok" or run.mode != "full":
        return []  # only a complete run says anything about every test
    now = datetime.now(timezone.utc)
    changed = []
    cases = db.scalars(select(RegressionCase).where(RegressionCase.repo_id == repo.id,
                                                    RegressionCase.state.in_(OPEN))).all()
    for case in cases:
        state = new_state(case, run.results)
        if state is None:
            continue
        case.state = state
        if state == CaseState.FIXED:
            case.fixed_at = now
        db.add(CaseStep(case_id=case.id, step_name="fix", started_at=now, finished_at=now, output={
            "state": state, "run_id": run.id, "commit": run.commit_sha,
            "results": {test_id: run.results.get(test_id, "missing") for test_id in case.test_ids},
        }))
        changed.append(case.id)
    db.commit()
    return changed
