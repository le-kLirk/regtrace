"""Scoring script (planted/score_bisect.py). Triage and the bisector are replaced, so these tests run anywhere."""
import json

from planted import score_bisect
from regtrace.pipeline import bisector, triage
from regtrace.pipeline.types import BisectResult

REAL = {"id": "P04", "triage": "REAL", "test_id": "tests/test_fines.py::test_discount", "culprit": "c" * 40,
        "author_email": "ali@example.com", "good": "g" * 40, "bad": "b" * 40, "skip": ["s" * 40]}
FLAKY = {"id": "P11", "triage": "FLAKY", "test_id": "tests/test_books.py::test_recommend", "culprit": None,
         "author_email": None, "good": "g" * 40, "bad": "b" * 40, "skip": []}


def fake_tools(monkeypatch, verdict, result=None):
    calls = []
    monkeypatch.setattr(triage, "triage_each", lambda repo, good, bad, tests: {tests[0]: verdict})

    def fake_bisect(repo, good, bad, test_id):
        calls.append(test_id)
        return result
    monkeypatch.setattr(bisector, "bisect", fake_bisect)
    return calls


def test_a_real_bug_found_and_confirmed_is_all_right(monkeypatch):
    fake_tools(monkeypatch, "REAL", BisectResult(culprit="c" * 40, confirmed=True, skipped=["s" * 40],
                                                 author_email="ali@example.com"))
    s = score_bisect.score_bug("repo", REAL)
    assert (s.triage_right, s.culprit_right, s.author_right, s.confirmed, s.all_right) == (True,) * 5
    assert s.skipped == ["s" * 40]


def test_a_wrong_commit_is_not_right(monkeypatch):
    fake_tools(monkeypatch, "REAL", BisectResult(culprit="d" * 40, confirmed=True, author_email="mei@example.com"))
    s = score_bisect.score_bug("repo", REAL)
    assert s.triage_right and not s.culprit_right and not s.author_right and not s.all_right


def test_an_unconfirmed_commit_is_not_all_right(monkeypatch):
    fake_tools(monkeypatch, "REAL", BisectResult(culprit="c" * 40, confirmed=False, author_email="ali@example.com"))
    assert not score_bisect.score_bug("repo", REAL).all_right


def test_a_flaky_bug_is_never_bisected(monkeypatch):
    calls = fake_tools(monkeypatch, "FLAKY")
    s = score_bisect.score_bug("repo", FLAKY)
    assert calls == [] and s.culprit is None and s.all_right


def test_a_flaky_bug_called_real_is_wrong(monkeypatch):
    fake_tools(monkeypatch, "REAL", BisectResult(culprit="c" * 40, confirmed=True, author_email="sam@example.com"))
    s = score_bisect.score_bug("repo", FLAKY)
    assert not s.triage_right and not s.culprit_right and not s.all_right


def test_report_counts_and_skip_note():
    right = score_bisect.Score("P04", "REAL", "c" * 40, "ali@example.com", ["s" * 40], triage="REAL",
                               triage_seconds=10, culprit="c" * 40, author="ali@example.com", confirmed=True,
                               skipped=["s" * 40], bisect_seconds=20)
    flaky = score_bisect.Score("P11", "FLAKY", triage="FLAKY", triage_seconds=12)
    text = score_bisect.report([right, flaky])
    assert "| Right guilty commit (real bugs) | 1/1 |" in text
    assert "| Nobody blamed for flaky and environment bugs | 1/1 |" in text
    assert "| Everything right | 2/2 |" in text and "| Slowest bug | P04, 30 s |" in text
    assert "met it, skipped it and still found the right commit" in text


def test_saved_results_cover_every_planted_bug():
    expected = {b["id"] for b in json.loads(score_bisect.ANSWERS.read_text(encoding="utf-8"))}
    saved = {row["id"] for row in json.loads(score_bisect.RESULTS.read_text(encoding="utf-8"))}
    assert saved == expected
