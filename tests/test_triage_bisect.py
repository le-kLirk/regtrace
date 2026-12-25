"""Triage and Bisector.

Most tests replace the runner with a pretend one, so they are fast and need no Docker: each commit has a
file state.txt that says what the pretend test does there ("pass", "fail" or "broken" = cannot install).
The last tests use the real runner on the planted project and are skipped when Docker is not running.
"""
import json
import os
import subprocess

import docker
import pytest

from planted import build
from regtrace.config import settings
from regtrace.pipeline import bisector, runner, triage
from regtrace.pipeline.types import RunResult
from regtrace.states import TriageResult

TEST = "tests/test_x.py::test_x"


# --------------------------------------------------------------------------- triage

def fake_runs(monkeypatch, outcomes: dict[str, list[str]]):
    """outcomes["good"] = ["pass", "fail", ...]: what each rerun on that commit gives, in order."""
    left = {sha: list(results) for sha, results in outcomes.items()}

    def run_tests(repo_path, sha, test_ids=None, mode="full"):
        outcome = left[sha].pop(0)
        if outcome == "timeout":
            return RunResult(status="timeout")
        return RunResult(status="ok", results={TEST: "passed" if outcome == "pass" else "failed"})
    monkeypatch.setattr(runner, "run_tests", run_tests)
    monkeypatch.setattr(settings, "flaky_reruns", 5)


@pytest.mark.parametrize("good, bad, expected", [
    (["pass"] * 5, ["fail"] * 5, TriageResult.REAL),
    (["pass"] * 5, ["timeout"] * 5, TriageResult.REAL),                    # an endless loop is a real bug too
    (["fail"] * 5, ["fail"] * 5, TriageResult.ENV_DRIFT),                  # the old commit breaks now as well
    (["pass"] * 5, ["fail", "fail", "pass", "fail", "fail"], TriageResult.FLAKY),
    (["pass", "fail", "pass", "pass", "pass"], ["fail"] * 5, TriageResult.FLAKY),
    (["fail", "pass", "fail", "fail", "fail"], ["fail"] * 5, TriageResult.FLAKY),
])
def test_triage(monkeypatch, good, bad, expected):
    fake_runs(monkeypatch, {"good": good, "bad": bad})
    assert triage.triage("repo", "good", "bad", [TEST]) == expected


RANDOM = "tests/test_books.py::test_recommend"
OLD = "tests/test_members.py::test_card"


def fake_three_tests(monkeypatch):
    """TEST is a real bug, RANDOM passes or fails by chance on any commit, OLD now fails everywhere."""
    calls = []
    random_outcomes = {"good": iter(["passed", "failed", "passed", "passed", "failed"]),
                       "bad": iter(["failed", "passed", "failed", "failed", "passed"])}

    def run_tests(repo_path, sha, test_ids=None, mode="full"):
        calls.append((sha, tuple(test_ids)))
        return RunResult(status="ok", results={TEST: "passed" if sha == "good" else "failed",
                                               RANDOM: next(random_outcomes[sha]), OLD: "failed"})
    monkeypatch.setattr(runner, "run_tests", run_tests)
    monkeypatch.setattr(settings, "flaky_reruns", 5)
    return calls


def test_triage_each_judges_every_test_on_its_own(monkeypatch):
    calls = fake_three_tests(monkeypatch)
    verdicts = triage.triage_each("repo", "good", "bad", [TEST, RANDOM, OLD])
    assert verdicts == {TEST: TriageResult.REAL, RANDOM: TriageResult.FLAKY, OLD: TriageResult.ENV_DRIFT}
    assert len(calls) == 10 and all(tests == (TEST, RANDOM, OLD) for _, tests in calls)  # no extra reruns


def test_triage_as_a_group_is_hidden_by_one_random_test(monkeypatch):
    """Why the worker uses triage_each(): as one group, the real bug in TEST looks FLAKY."""
    fake_three_tests(monkeypatch)
    assert triage.triage("repo", "good", "bad", [TEST, RANDOM]) == TriageResult.FLAKY


def test_triage_each_counts_a_build_error_as_not_passing(monkeypatch):
    monkeypatch.setattr(runner, "run_tests", lambda repo_path, sha, test_ids=None, mode="full":
                        RunResult(status="build_error") if sha == "bad" else RunResult(status="ok", results={TEST: "passed"}))
    monkeypatch.setattr(settings, "flaky_reruns", 3)
    assert triage.triage_each("repo", "good", "bad", [TEST]) == {TEST: TriageResult.REAL}


# --------------------------------------------------------------------------- bisector

def git(repo, *args, author="Ali <ali@example.com>"):
    name, email = author[:-1].split(" <")
    env = {**os.environ, "GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email,
           "GIT_COMMITTER_NAME": name, "GIT_COMMITTER_EMAIL": email}
    return subprocess.run(["git", *args], cwd=repo, env=env, capture_output=True, text=True, check=True).stdout.strip()


def commit(repo, state, author="Ali <ali@example.com>", file="state.txt"):
    (repo / file).write_text(state, encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "--allow-empty", "-m", f"{file} {state}", author=author)  # same state twice is fine
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture()
def repo(tmp_path, monkeypatch):
    """An empty git repository, and a pretend runner that reads state.txt at the commit."""
    folder = tmp_path / "repo"
    folder.mkdir()
    git(folder, "init", "-q", "-b", "main")

    def run_tests(repo_path, sha, test_ids=None, mode="full"):
        state = git(folder, "show", f"{sha}:state.txt")
        if state == "broken":
            return RunResult(status="build_error")
        return RunResult(status="ok", results={TEST: "passed" if state == "pass" else "failed"})
    monkeypatch.setattr(runner, "run_tests", run_tests)
    return folder


def test_finds_the_guilty_commit_and_its_author(repo):
    shas = [commit(repo, s) for s in ["pass", "pass", "pass"]]
    culprit = commit(repo, "fail", author="Mei <mei@example.com>")
    bad = [commit(repo, s) for s in ["fail", "fail"]][-1]
    result = bisector.bisect(str(repo), shas[0], bad, TEST)
    assert result.culprit == culprit and result.confirmed
    assert result.author_email == "mei@example.com" and result.author_name == "Mei"
    assert git(repo, "status", "--porcelain", "--branch").startswith("## main")  # bisect was reset


def test_skips_commits_that_cannot_be_installed(repo):
    good = commit(repo, "pass")
    commit(repo, "broken")
    commit(repo, "pass")
    culprit = commit(repo, "fail")
    commit(repo, "broken")
    bad = commit(repo, "fail")
    result = bisector.bisect(str(repo), good, bad, TEST)
    assert result.culprit == culprit and result.confirmed


def test_good_and_bad_next_to_each_other(repo):
    good = commit(repo, "pass")
    bad = commit(repo, "fail")
    assert bisector.bisect(str(repo), good, bad, TEST).culprit == bad


def test_no_answer_when_only_uninstallable_commits_could_be_guilty(repo):
    good = commit(repo, "pass")
    commit(repo, "broken")
    bad = commit(repo, "fail")
    result = bisector.bisect(str(repo), good, bad, TEST)
    assert result.culprit is None and not result.confirmed


def test_first_parent_blames_the_merge_not_the_side_branch(repo):
    good = commit(repo, "pass")
    git(repo, "switch", "-q", "-c", "side")
    commit(repo, "fail", author="Sam <sam@example.com>")       # the bug is made on a side branch
    git(repo, "switch", "-q", "main")
    commit(repo, "other change", file="notes.txt")
    git(repo, "merge", "-q", "--no-ff", "-m", "Merge side", "side")
    merge = git(repo, "rev-parse", "HEAD")
    bad = commit(repo, "more", file="notes.txt")
    assert bisector.bisect(str(repo), good, bad, TEST).culprit == merge


def test_not_confirmed_when_the_parent_also_fails_sometimes(repo, monkeypatch):
    good = commit(repo, "pass")
    culprit = commit(repo, "fail")
    calls = {"n": 0}
    real_judge = bisector.judge

    def shaky_judge(repo_path, sha, test_id):
        if sha == good:
            calls["n"] += 1
            return "bad" if calls["n"] == 2 else "good"  # the parent fails once during the 3 checks
        return real_judge(repo_path, sha, test_id)
    monkeypatch.setattr(bisector, "judge", shaky_judge)
    result = bisector.bisect(str(repo), good, culprit, TEST)
    assert result.culprit == culprit and not result.confirmed


# --------------------------------------------------------------------------- with Docker, on the planted project

def docker_running() -> bool:
    try:
        return docker.from_env().ping()
    except Exception:
        return False


needs_docker = pytest.mark.skipif(not docker_running(), reason="Docker is not running")


@pytest.fixture(scope="module")
def library_app(tmp_path_factory):
    out = tmp_path_factory.mktemp("bisect") / "library-app"
    build.build(out)
    return str(out), {a["id"]: a for a in json.loads(build.ANSWERS.read_text(encoding="utf-8"))}


@needs_docker
def test_planted_real_bug_is_triaged_real(library_app, monkeypatch):
    repo, answers = library_app
    monkeypatch.setattr(settings, "flaky_reruns", 2)  # 2 instead of 5 to keep the test quick
    p01 = answers["P01"]
    assert triage.triage(repo, p01["good"], p01["bad"], [p01["test_id"]]) == TriageResult.REAL


@needs_docker
def test_planted_bug_with_uninstallable_commit_is_found(library_app):
    repo, answers = library_app
    p04 = answers["P04"]
    result = bisector.bisect(repo, p04["good"], p04["bad"], p04["test_id"])
    assert result.culprit == p04["culprit"] and result.confirmed
    assert result.author_email == p04["author_email"]
