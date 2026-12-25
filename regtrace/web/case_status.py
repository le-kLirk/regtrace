"""One place that says what situation a case is in.

The Cases tabs, the row colours, the Case Detail banner, the dots in the sidebar and the Dashboard all ask here,
so they always agree.
"""
from sqlalchemy import func, select
from sqlalchemy.orm import object_session

from regtrace.models import RegressionCase, User
from regtrace.states import CaseState

# A test is still failing and somebody has to fix it. The other states that are not closed mean the worker is
# still checking.
NEEDS_FIX = {CaseState.NOTIFIED, CaseState.NOTIFY_FAILED, CaseState.INCONCLUSIVE}

TABS = ("open", "fixed", "closed")  # the tabs of the Cases screen


def group_of(state: str) -> str:
    """"open" (needs a fix), "checking" (the worker is on it), "fixed", or "closed" (nothing to fix)."""
    if state == CaseState.FIXED:
        return "fixed"
    if state in CaseState.NOT_OPEN:
        return "closed"
    return "open" if state in NEEDS_FIX else "checking"


def tab_of(state: str) -> str:
    """Which tab a case is listed under. A case that is still being checked counts as open."""
    group = group_of(state)
    return "open" if group == "checking" else group


def case_counts(user: User) -> dict[int, dict[str, int]]:
    """{repository id: {"open": 2, "fixed": 1, "closed": 0}} for every repository the user has connected."""
    repo_ids = [team.repository.id for team in user.teams() if team.repository]
    counts = {repo_id: dict.fromkeys(TABS, 0) for repo_id in repo_ids}
    session = object_session(user)
    if session is None or not repo_ids:
        return counts
    rows = session.execute(select(RegressionCase.repo_id, RegressionCase.state, func.count())
                           .where(RegressionCase.repo_id.in_(repo_ids))
                           .group_by(RegressionCase.repo_id, RegressionCase.state))
    for repo_id, state, number in rows:
        counts[repo_id][tab_of(state)] += number
    return counts
