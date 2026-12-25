"""Check a manual report (Report Regression) against the system's own copy of the repository.

Before this, a wrong commit or a test from another repository gave an ERROR case a minute later.
Now the screen says what is wrong at once. This file only reads the copy with git; it changes nothing.

It also stops the same test being reported twice: while a case for the test is open, or a report for it is
still waiting in the queue, a new report is refused. Once that case is closed (fixed, error, flaky, ...) the same
test can be reported again.
"""
import os
import re
import subprocess

from sqlalchemy import select
from sqlalchemy.orm import Session

from regtrace.models import Job, RegressionCase
from regtrace.pipeline import repo_path
from regtrace.states import CaseState, JobKind, JobState

GIT_TIMEOUT = 10  # seconds


def open_case_for(db: Session, repo, test_id: str) -> RegressionCase | None:
    """The newest open case of this repository that tracks the test, or None."""
    cases = db.scalars(select(RegressionCase).where(RegressionCase.repo_id == repo.id,
                                                    RegressionCase.state.not_in(CaseState.NOT_OPEN))
                       .order_by(RegressionCase.id.desc()))
    return next((c for c in cases if test_id in c.test_ids), None)


def report_is_waiting(db: Session, repo, test_id: str) -> bool:
    """True when an earlier report of this test has not been processed yet (the worker is busy or has not run)."""
    jobs = db.scalars(select(Job).where(Job.kind == JobKind.MANUAL, Job.state.in_([JobState.QUEUED, JobState.RUNNING])))
    return any(j.payload.get("repo_id") == repo.id and j.payload.get("test_id") == test_id for j in jobs)


def git(path: str, *args: str) -> subprocess.CompletedProcess:
    """Run one read-only git command inside the copy."""
    return subprocess.run(["git", "-C", path, *args], capture_output=True, timeout=GIT_TIMEOUT)


def full_sha(path: str, sha: str) -> str | None:
    """The full 40-character commit for what the user typed, or None when there is no such commit."""
    result = git(path, "rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}")
    return result.stdout.decode().strip() if result.returncode == 0 else None


def problem_with_report(repo, test_id: str, good_sha: str) -> str | None:
    """A plain-English message about the first thing wrong with the report, or None when it looks fine.
    `good_sha` is "" when the user left it empty. If the system has no copy of the repository yet, nothing
    can be checked, so the report goes through as before."""
    if repo.last_checked_sha is None:
        return "RegTrace has not looked at this repository yet. Try again in a minute."
    path = repo_path(repo.full_name)
    if not os.path.isdir(os.path.join(path, ".git")):
        return None
    try:
        bad = full_sha(path, repo.last_checked_sha)  # the latest commit the system checked: the "bad" one
        if bad is None:
            return f"RegTrace's copy of {repo.full_name} is not ready yet. Try again in a minute."

        if good_sha:
            good = full_sha(path, good_sha)
            if good is None:
                return (f"Commit {good_sha} does not exist in {repo.full_name}. "
                        "Copy it from git log or from the commits page on GitHub.")
            if good == bad:
                return "The known good commit is the latest commit. Use an older commit, one where the test still passed."
            if git(path, "merge-base", "--is-ancestor", good, bad).returncode != 0:
                return (f"The known good commit must come before the latest commit ({bad[:7]}). "
                        "Use an older commit where the test still passed.")

        # The test must be in this repository: its file must exist at the latest commit and mention the test
        file, name = test_id.split("::")[0], test_id.split("::")[-1].split("[")[0]
        shown = git(path, "show", f"{bad}:{file}")
        if shown.returncode != 0:
            return (f"{file} does not exist in {repo.full_name}. "
                    "Check that the test belongs to the repository highlighted on the left.")
        if not re.search(rf"\b{re.escape(name)}\b", shown.stdout.decode(errors="replace")):  # whole word only
            return (f"{file} has no test called {name}. Check the spelling, and that the test belongs to "
                    "the repository highlighted on the left.")
    except (OSError, subprocess.SubprocessError):
        return None  # git is missing or too slow: do not block the report because of the checker
    return None
