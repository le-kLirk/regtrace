"""Planted-bug project: the builder makes the same repository every time, and the answers fit it.

The full proof (run the tests at every commit of every case) takes about 2 minutes:
    python -m planted.build --out <some new folder> --check
"""
import json
import subprocess

import pytest

from planted import build
from regtrace.states import BUG_TYPES


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    out = tmp_path_factory.mktemp("planted") / "library-app"
    return out, build.build(out)


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True)


def test_same_shas_as_the_answer_sheet(built):
    _, answers = built
    assert answers == json.loads(build.ANSWERS.read_text(encoding="utf-8"))


def test_mix_of_cases(built):
    _, answers = built
    triage = [a["triage"] for a in answers]
    assert triage.count("REAL") == 10 and triage.count("FLAKY") == 1 and triage.count("ENV_DRIFT") == 1
    assert {a["bug_type"] for a in answers if a["triage"] == "REAL"} == set(BUG_TYPES)  # every bug type once
    assert any(a["skip"] for a in answers)  # at least one commit the bisector must skip


def test_guilty_commit_is_between_good_and_bad(built):
    repo, answers = built
    for a in answers:
        if a["culprit"]:
            assert git(repo, "merge-base", "--is-ancestor", a["good"], a["culprit"]).returncode == 0
            assert git(repo, "merge-base", "--is-ancestor", a["culprit"], a["bad"]).returncode == 0
            assert git(repo, "log", "-1", "--format=%ae", a["culprit"]).stdout.strip() == a["author_email"]
        else:
            assert a["author_email"] is None and a["bug_type"] is None


def test_first_case_really_breaks_the_test(built):
    repo, answers = built
    p01 = answers[0]
    assert p01["test_id"] == "tests/test_fines.py::test_fine_one_day_late"  # same test as the sample data
    assert build.passes(repo, p01["good"], p01["test_id"])
    assert not build.passes(repo, p01["culprit"], p01["test_id"])
