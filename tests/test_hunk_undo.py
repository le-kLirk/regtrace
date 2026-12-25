"""The "verified" evidence level. A real small git repository; the sandbox is replaced by a fake that
imports calculator.py from whatever version it is asked to run.
"""
import subprocess

import pytest

from regtrace.pipeline import hunk_undo, runner
from regtrace.pipeline.types import Explanation, RunResult, Verdict
from regtrace.states import EvidenceLevel

TEST = "test_calculator.py::test_total_price"

GOOD = """def add(a, b):
    return a + b


def total_price(price, quantity):
    return price * quantity


def label():
    return "price"
"""
# The bad commit changes three functions. Only the change in total_price breaks the test.
BAD = GOOD.replace("return a + b", "return b + a").replace("price * quantity", "price + quantity") \
          .replace('return "price"', 'return "Price"')


def git(path, *args) -> str:
    return subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.com", *args], cwd=path,
                          capture_output=True, text=True, check=True).stdout.strip()


def make_repo(folder, good: str, bad: str) -> tuple[str, str]:
    """A repository with a good commit, then a bad one. Returns (folder, the guilty commit)."""
    path = str(folder)
    git(path, "init", "-q")
    git(path, "config", "core.autocrlf", "false")
    for code in (good, bad):
        (folder / "calculator.py").write_text(code, encoding="utf-8", newline="\n")
        git(path, "add", "calculator.py")
        git(path, "commit", "-q", "-m", "change")
    return path, git(path, "rev-parse", "HEAD")


@pytest.fixture()
def repo(tmp_path):
    return make_repo(tmp_path, GOOD, BAD)


@pytest.fixture()
def sandbox(monkeypatch):
    """Runs "the test" on the asked version and remembers the code it saw."""
    seen = []

    def run_tests(path, sha, test_ids=None, mode="full"):
        code = git(path, "show", f"{sha}:calculator.py")
        seen.append(code)
        names = {}
        exec(code, names)
        outcome = "passed" if names["total_price"](10, 3) == 30 else "failed"
        return RunResult(status="ok", results={TEST: outcome})

    monkeypatch.setattr(runner, "run_tests", run_tests)
    return seen


def unverified(function: str) -> Verdict:
    return Verdict(level=EvidenceLevel.UNVERIFIED, checks={"format": True},
                   explanation=Explanation(bug_type="wrong_calculation", explanation="x", suspect_function=function))


@pytest.mark.parametrize("function", ["total_price", "total_price()", "Shop.total_price"])
def test_the_right_function_is_proven(repo, sandbox, function):
    path, culprit = repo
    verdict = hunk_undo.prove(path, culprit, TEST, unverified(function))
    assert verdict.level == EvidenceLevel.VERIFIED
    assert verdict.checks == {"format": True, "undo_fixes_test": True}


def test_only_the_suspect_function_is_changed_back(repo, sandbox):
    path, culprit = repo
    hunk_undo.prove(path, culprit, TEST, unverified("total_price"))
    assert "return price * quantity" in sandbox[0]                        # put back
    assert "return b + a" in sandbox[0] and 'return "Price"' in sandbox[0]  # the other changes stay


def test_the_copy_of_the_repository_is_not_touched(repo, sandbox):
    path, culprit = repo
    hunk_undo.prove(path, culprit, TEST, unverified("total_price"))
    assert git(path, "rev-parse", "HEAD") == culprit
    assert git(path, "status", "--porcelain") == ""


@pytest.mark.parametrize("function", ["add", "label"])
def test_a_wrong_function_stays_unverified(repo, sandbox, function):
    path, culprit = repo
    verdict = hunk_undo.prove(path, culprit, TEST, unverified(function))
    assert verdict.level == EvidenceLevel.UNVERIFIED and verdict.checks["undo_fixes_test"] is False


def test_a_function_the_commit_did_not_change_is_not_even_run(repo, sandbox):
    path, culprit = repo
    verdict = hunk_undo.prove(path, culprit, TEST, unverified("made_up"))
    assert verdict.level == EvidenceLevel.UNVERIFIED and verdict.checks["undo_fixes_test"] is False
    assert sandbox == []


def test_removed_lines_go_back_in_the_right_place_when_lines_were_added_above(tmp_path, sandbox):
    good = GOOD.replace("    return price * quantity\n",
                        "    total = price\n    total = total * quantity\n    return total\n")
    # the bad commit adds two lines to add(), and removes one from total_price()
    bad = good.replace("    return a + b\n", "    # add\n    # two numbers\n    return a + b\n") \
              .replace("    total = total * quantity\n", "")
    path, culprit = make_repo(tmp_path, good, bad)
    assert hunk_undo.prove(path, culprit, TEST, unverified("total_price")).level == EvidenceLevel.VERIFIED


def test_a_dropped_answer_is_left_alone(repo, sandbox):
    path, culprit = repo
    facts = Verdict(level=EvidenceLevel.FACTS_ONLY, checks={"answer": False})
    assert hunk_undo.prove(path, culprit, TEST, facts) == facts
    assert sandbox == []


def test_trouble_with_docker_only_means_unverified(repo, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("Docker is not running")

    monkeypatch.setattr(runner, "run_tests", broken)
    path, culprit = repo
    verdict = unverified("total_price")
    assert hunk_undo.prove(path, culprit, TEST, verdict) == verdict
