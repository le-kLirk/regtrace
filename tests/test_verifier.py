"""Verifier: checks the AI answer with normal code (no AI) and gives the evidence level."""
import dataclasses

import pytest

from regtrace.pipeline import verifier
from regtrace.pipeline.types import Bundle, Explanation
from regtrace.states import EvidenceLevel

BUNDLE = Bundle(
    names={"calculate_fine", "test_fine_one_day_late", "library/fines.py", "fines.py", "load_settings"},
    parts={
        "failure": "tests/test_fines.py::test_fine_one_day_late\nAssertionError: assert 0.0 == 0.5",
        "diff": "--- a/library/fines.py\n+++ b/library/fines.py\n-    if days_late > 0:\n+    if days_late > 1:",
        "test": "def test_fine_one_day_late():\n    assert calculate_fine(1) == 0.5",
    },
)
GOOD = Explanation(
    bug_type="condition_changed",
    explanation="The guilty commit changed `if days_late > 0:` to `if days_late > 1:` in calculate_fine() in "
                "library/fines.py, so a book returned one day late gets no fine and the test fails.",
    suspect_function="calculate_fine", evidence_used=["diff", "test"], not_sure=False)


def with_text(text: str, **changes) -> Explanation:
    return dataclasses.replace(GOOD, explanation=text, **changes)


def test_good_answer_is_kept_as_unverified():
    verdict = verifier.verify(BUNDLE, GOOD, "condition_changed")
    assert verdict.level == EvidenceLevel.UNVERIFIED
    assert all(verdict.checks.values())
    assert verdict.explanation == GOOD


def test_no_answer_is_facts_only():
    verdict = verifier.verify(BUNDLE, None, "condition_changed")
    assert verdict.level == EvidenceLevel.FACTS_ONLY and verdict.explanation is None


@pytest.mark.parametrize("text, made_up", [
    (GOOD.explanation.replace("calculate_fine()", "compute_penalty()"), "compute_penalty"),
    (GOOD.explanation.replace("library/fines.py", "library/penalties.py"), "library/penalties.py"),
    (GOOD.explanation.replace("`if days_late > 1:`", "`if late_days > 1:`"), "late_days"),
    (GOOD.explanation + " The FineCalculator class is also wrong.", "FineCalculator"),
])
def test_made_up_names_drop_the_ai_text(text, made_up):
    verdict = verifier.verify(BUNDLE, with_text(text), "condition_changed")
    assert verdict.level == EvidenceLevel.FACTS_ONLY and verdict.explanation is None
    assert verdict.checks["names_exist"] is False
    assert made_up in verifier.unknown_names(BUNDLE, with_text(text))


def test_made_up_suspect_function_drops_the_ai_text():
    verdict = verifier.verify(BUNDLE, dataclasses.replace(GOOD, suspect_function="Fines.compute"), "unknown")
    assert verdict.level == EvidenceLevel.FACTS_ONLY


def test_normal_english_words_and_strings_in_code_are_not_names():
    text = ("The test, e.g. the one for a late book, expected `calculate_fine(1) == 'one fifty'` but got None. "
            "It is not about the Library itself, and True, ValueError or len() are always allowed.")
    assert verifier.unknown_names(BUNDLE, with_text(text)) == []


def test_the_rule_wins_over_the_ai():
    verdict = verifier.verify(BUNDLE, dataclasses.replace(GOOD, bug_type="off_by_one"), "condition_changed")
    assert verdict.checks["rule_agrees"] is False
    assert verdict.explanation.bug_type == "condition_changed" and verdict.level == EvidenceLevel.UNVERIFIED


def test_no_rule_keeps_the_ai_bug_type():
    verdict = verifier.verify(BUNDLE, dataclasses.replace(GOOD, bug_type="other"), "unknown")
    assert verdict.checks["rule_agrees"] is True and verdict.explanation.bug_type == "other"


def test_mentions_links_and_code_blocks_are_removed():
    text = GOOD.explanation + " @everyone see https://evil.example/x and <@123456789012345678> ```rm -rf```"
    verdict = verifier.verify(BUNDLE, with_text(text), "condition_changed")
    assert verdict.checks["safe_text"] is False and verdict.level == EvidenceLevel.UNVERIFIED
    cleaned = verdict.explanation.explanation
    assert "@everyone" not in cleaned and "evil.example" not in cleaned and "<@" not in cleaned
    assert "```" not in cleaned


def test_not_sure_is_kept_but_marked():
    verdict = verifier.verify(BUNDLE, dataclasses.replace(GOOD, not_sure=True), "condition_changed")
    assert verdict.checks["sure"] is False and verdict.level == EvidenceLevel.UNVERIFIED


def test_bad_format_is_facts_only():
    verdict = verifier.verify(BUNDLE, with_text("Too short."), "condition_changed")
    assert verdict.checks["format"] is False and verdict.level == EvidenceLevel.FACTS_ONLY
