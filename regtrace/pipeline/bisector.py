"""Step 3: Bisector.

Uses `git bisect --first-parent` between the good and the bad commit to find the commit
that broke the test, skips commits that cannot be installed (build error), then confirms
the result (culprit fails 3/3, its parent passes 3/3).

How it works: git bisect picks a commit in the middle, the runner tests it, and we tell git
"good", "bad" or "skip". git then halves the range again, until one commit is left. We drive
git bisect from Python (instead of `git bisect run` with a script) so the runner is called
directly and its result is easy to check and test.
"""
import os
import re
import subprocess

from regtrace.pipeline import runner
from regtrace.pipeline.types import BisectResult

CONFIRM_RUNS = 3
MAX_STEPS = 50  # git needs about log2(number of commits) steps; this only stops a broken loop


def git(repo_path: str, *args: str) -> tuple[int, str]:
    """Runs git and returns (exit code, output). Bisect commands use non-zero codes for normal answers."""
    env = {**os.environ, "LC_ALL": "C"}  # English messages, so "is the first bad commit" can be found
    result = subprocess.run(["git", *args], cwd=repo_path, capture_output=True, text=True, env=env)
    return result.returncode, result.stdout + result.stderr


def judge(repo_path: str, sha: str, test_id: str) -> str:
    """Tests one commit for git bisect: "good" (test passes), "bad" (fails) or "skip" (cannot install)."""
    result = runner.run_tests(repo_path, sha, [test_id], mode="bisect")
    if result.status == "build_error":
        return "skip"
    return "good" if test_id in result.passed() else "bad"


def fails_every_time(repo_path: str, sha: str, test_id: str) -> bool:
    return all(judge(repo_path, sha, test_id) == "bad" for _ in range(CONFIRM_RUNS))


def passes_every_time(repo_path: str, sha: str, test_id: str) -> bool:
    return all(judge(repo_path, sha, test_id) == "good" for _ in range(CONFIRM_RUNS))


def find_first_bad(repo_path: str, good_sha: str, bad_sha: str, test_id: str) -> tuple[str | None, list[str]]:
    """Runs git bisect. Returns (first bad commit or None, commits that were skipped)."""
    git(repo_path, "bisect", "reset")  # clear a bisect left over from a crash
    code, output = git(repo_path, "bisect", "start", "--first-parent", bad_sha, good_sha)
    if code != 0:
        git(repo_path, "bisect", "reset")
        raise RuntimeError(f"git bisect start failed: {output.strip()}")
    skipped = []
    try:
        for _ in range(MAX_STEPS):
            found = re.search(r"([0-9a-f]{40}) is the first bad commit", output)
            if found:
                return found.group(1), skipped
            if "only 'skip'ped commits left" in output:
                return None, skipped  # every commit that could be guilty cannot be installed
            _, head = git(repo_path, "rev-parse", "HEAD")
            sha = head.strip()
            verdict = judge(repo_path, sha, test_id)
            if verdict == "skip":
                skipped.append(sha)
            code, output = git(repo_path, "bisect", verdict)
        return None, skipped
    finally:
        git(repo_path, "bisect", "reset")


def bisect(repo_path: str, good_sha: str, bad_sha: str, test_id: str) -> BisectResult:
    culprit, skipped = find_first_bad(repo_path, good_sha, bad_sha, test_id)
    if culprit is None:
        return BisectResult(culprit=None, skipped=skipped)

    _, parent = git(repo_path, "rev-parse", f"{culprit}^1")
    confirmed = (fails_every_time(repo_path, culprit, test_id)
                 and passes_every_time(repo_path, parent.strip(), test_id))
    _, author = git(repo_path, "log", "-1", "--format=%ae%n%an", culprit)
    email, name = (author.splitlines() + ["", ""])[:2]
    return BisectResult(culprit=culprit, confirmed=confirmed, skipped=skipped,
                        author_email=email or None, author_name=name or None)
