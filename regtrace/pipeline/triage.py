"""Step 2: Triage.

Reruns the failing tests several times on the good and the bad commit to decide whether
the failure is real, random (flaky) or caused by a changed environment.

A run "passes" only when the runner finished normally and every test in the list passed.
A build error or a time-out counts as not passing.

triage_each() gives the same answer for each test on its own, from the same reruns. The worker uses it so
that one random test does not make a whole group of real failures FLAKY (seen in testing: one
commit broke 4 fine tests, the planted random test failed at the same time, and the case became FLAKY).
"""
from regtrace.config import settings
from regtrace.pipeline import runner
from regtrace.states import TriageResult  # REAL, FLAKY, ENV_DRIFT


def run_passes(repo_path: str, sha: str, test_ids: list[str]) -> bool:
    return set(test_ids) <= passed_tests(repo_path, sha, test_ids)


def passed_tests(repo_path: str, sha: str, test_ids: list[str]) -> set[str]:
    """The tests that passed in one rerun. A build error or a time-out means none passed."""
    result = runner.run_tests(repo_path, sha, test_ids, mode="triage")
    return result.passed() if result.status == "ok" else set()


def decide(bad_passes: list[bool], good_passes: list[bool]) -> str:
    """REAL: bad fails every time and good passes every time.
    ENV_DRIFT: the good commit also fails every time now (date or library change), so nobody is blamed.
    FLAKY: anything mixed."""
    bad_always_fails = not any(bad_passes)
    if bad_always_fails and all(good_passes):
        return TriageResult.REAL
    if bad_always_fails and not any(good_passes):
        return TriageResult.ENV_DRIFT  # the old commit breaks too, so the new commits are not to blame
    return TriageResult.FLAKY


def triage(repo_path: str, good_sha: str, bad_sha: str, test_ids: list[str]) -> str:
    """Return TriageResult.REAL, TriageResult.FLAKY or TriageResult.ENV_DRIFT for the tests as one group.
    Reruns = settings.flaky_reruns."""
    reruns = settings.flaky_reruns
    bad_passes = [run_passes(repo_path, bad_sha, test_ids) for _ in range(reruns)]
    good_passes = [run_passes(repo_path, good_sha, test_ids) for _ in range(reruns)]
    return decide(bad_passes, good_passes)


def triage_each(repo_path: str, good_sha: str, bad_sha: str, test_ids: list[str]) -> dict[str, str]:
    """{test id: REAL, FLAKY or ENV_DRIFT}, decided for each test on its own.

    Same number of reruns as triage(): every rerun still runs all the tests together, and the answer
    is read per test from the results.
    """
    reruns = settings.flaky_reruns
    bad_runs = [passed_tests(repo_path, bad_sha, test_ids) for _ in range(reruns)]
    good_runs = [passed_tests(repo_path, good_sha, test_ids) for _ in range(reruns)]
    return {test_id: decide([test_id in run for run in bad_runs], [test_id in run for run in good_runs])
            for test_id in test_ids}
