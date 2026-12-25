"""Results sheet (planted/results_sheet.py). Uses only the saved bisect and AI results: no Docker, no AI."""
from planted import results_sheet, score_ai, score_bisect

BUGS = [
    {"id": "P01", "triage": "REAL", "bug_type": "condition_changed", "about": "Fine rule changed."},
    {"id": "P11", "triage": "FLAKY", "bug_type": None, "about": "Random test."},
]
BISECT = {
    "P01": score_bisect.Score("P01", "REAL", "c" * 40, "ali@example.com", triage="REAL", triage_seconds=10,
                              culprit="c" * 40, author="ali@example.com", confirmed=True, bisect_seconds=8),
    "P11": score_bisect.Score("P11", "FLAKY", triage="FLAKY", triage_seconds=12),
}
AI = {"P01": score_ai.Score("P01", "condition_changed", "calculate_fine", rule_type="condition_changed",
                            ai_type="condition_changed", final_type="condition_changed", ai_function="calculate_fine",
                            level="unverified", tries=1, seconds=2.0)}


def test_the_summary_joins_f6_and_l7():
    text = results_sheet.sheet(BUGS, BISECT, AI, {"P01": "partly: close"})
    assert "| Right guilty commit and author, confirmed 3/3 | 1/1 |" in text
    assert "| Nobody blamed for a flaky or environment failure | 1/1 |" in text
    assert "| Explanation fully right (judged by a person) | 0/1 (partly 1, wrong 0) |" in text
    assert "about 20 s (at most 20 s)" in text  # 10 + 8 + 2


def test_flaky_bugs_have_no_ai_columns():
    text = results_sheet.sheet(BUGS, BISECT, AI, {})
    assert "| P11 | FLAKY | yes | nobody blamed | - | - | - | 12 | - | Random test. |" in text
    assert "| P01 | REAL | yes | yes | condition_changed (right) | yes | not checked | 18 | 2 |" in text


def test_someone_blamed_for_a_flaky_bug_is_shown():
    blamed = dict(BISECT, P11=score_bisect.Score("P11", "FLAKY", triage="REAL", culprit="d" * 40))
    assert "**someone blamed**" in results_sheet.sheet(BUGS, blamed, AI, {})


def test_verdict_is_the_first_word():
    assert results_sheet.verdict("yes: right") == "yes"
    assert results_sheet.verdict("Partly: close") == "partly"
    assert results_sheet.verdict("") == "not checked"


def test_the_committed_sheet_matches_the_saved_results():
    """If someone scores the bugs again, they must also run python -m planted.results_sheet."""
    assert results_sheet.REPORT.read_text(encoding="utf-8") == results_sheet.sheet(*results_sheet.load())
