"""Scoring script (planted/score_ai.py). The AI and Docker are replaced, so these tests run anywhere."""
import json

import pytest

from planted import score_ai
from regtrace.pipeline import context, explainer, rules, runner
from regtrace.pipeline.types import Bundle, RunResult

BUG = {"id": "P01", "triage": "REAL", "test_id": "tests/test_fines.py::test_one_day", "bug_type": "condition_changed",
       "suspect_function": "calculate_fine", "culprit": "abc"}

GOOD_ANSWER = {"bug_type": "condition_changed", "suspect_function": "calculate_fine", "evidence_used": ["diff"],
               "not_sure": False,
               "explanation": "The commit changed `days_late > 0` to `days_late > 1` in calculate_fine, so a book "
                              "returned one day late now gets no fine and the test fails."}


@pytest.fixture()
def fake_pipeline(monkeypatch):
    """A failing run, a small bundle and a model whose answers come from the list `replies`."""
    replies = []
    monkeypatch.setattr(runner, "run_tests", lambda repo, sha, tests: RunResult(
        status="ok", results={BUG["test_id"]: "failed"}, details={BUG["test_id"]: {"message": "assert 0.0 == 0.5"}}))
    monkeypatch.setattr(context, "build_context", lambda repo, sha, test, failure: Bundle(
        parts={"diff": "-    if days_late > 0:\n+    if days_late > 1:"}, tokens=50,
        names={"calculate_fine", "days_late", "library/fines.py"}))
    monkeypatch.setattr(explainer, "ask_model", lambda messages, seed: replies.pop(0))
    return replies


def test_a_good_first_answer_scores_right(fake_pipeline, monkeypatch):
    monkeypatch.setattr(rules, "classify", lambda bundle: "condition_changed")
    fake_pipeline.append(json.dumps(GOOD_ANSWER))
    s = score_ai.score_bug("repo", BUG)
    assert (s.usable, s.type_right, s.function_right, s.tries, s.made_up) == (True, True, True, 1, [])
    assert "days_late > 1" in s.explanation


def test_the_retry_is_counted_and_the_ai_type_is_used_when_the_rule_is_unsure(fake_pipeline, monkeypatch):
    monkeypatch.setattr(rules, "classify", lambda bundle: "unknown")
    fake_pipeline += ["not json", json.dumps(dict(GOOD_ANSWER, bug_type="other"))]
    s = score_ai.score_bug("repo", BUG)
    assert (s.tries, s.ai_type, s.final_type, s.type_right) == (2, "other", "other", False)
    assert explainer.ask_model.__name__ == "<lambda>"  # the counting wrapper was taken off again


def test_two_bad_answers_give_facts_only(fake_pipeline, monkeypatch):
    monkeypatch.setattr(rules, "classify", lambda bundle: "condition_changed")
    fake_pipeline += ["not json", "still not json"]
    s = score_ai.score_bug("repo", BUG)
    assert (s.usable, s.level, s.final_type, s.explanation) == (False, "facts_only", "condition_changed", "")
    assert "no usable answer" in s.error


def test_made_up_names_are_listed(fake_pipeline, monkeypatch):
    monkeypatch.setattr(rules, "classify", lambda bundle: "condition_changed")
    fake_pipeline.append(json.dumps(dict(GOOD_ANSWER, explanation=GOOD_ANSWER["explanation"] + " See `fine_rate_table`.")))
    s = score_ai.score_bug("repo", BUG)
    assert s.made_up == ["fine_rate_table"] and not s.usable


def test_a_test_that_does_not_fail_is_reported(monkeypatch):
    monkeypatch.setattr(runner, "run_tests", lambda repo, sha, tests: RunResult(status="ok", results={BUG["test_id"]: "passed"}))
    s = score_ai.score_bug("repo", BUG)
    assert "did not fail" in s.error and not s.usable


def test_class_name_in_front_of_the_function_still_counts():
    s = score_ai.Score("P03", "none_check_removed", "title_of", ai_function="Catalogue.title_of")
    assert s.function_right
    assert not score_ai.Score("P08", "dependency_config", "can_borrow", ai_function="borrow").function_right


def test_report_counts_and_review():
    scores = [score_ai.Score("P01", "condition_changed", "calculate_fine", rule_type="condition_changed",
                             ai_type="condition_changed", final_type="condition_changed", ai_function="calculate_fine",
                             level="unverified", tries=1, seconds=2.0, explanation="Right."),
              score_ai.Score("P09", "other", "search", rule_type="unknown", final_type="other", level="facts_only",
                             tries=2, error="no usable answer")]
    text = score_ai.report(scores, {"P01": "yes: fine", "P09": "no: dropped", "_notes": ["A note."]})
    assert "| Usable answer (valid JSON, no made-up names) | 1/2 |" in text
    assert "| Right bug type on the case (rule first, then AI) | 2/2 |" in text
    assert "| Explanation right (judged by a person) | 1/2 |" in text
    assert "| P09 | dev | other | unknown | - |" in text
    assert "(facts only: no usable answer)" in text and "- A note." in text


def test_saved_results_and_review_match_the_answer_sheet():
    """The committed results cover every real planted bug, and every bug has a person's review."""
    real = {b["id"] for b in json.loads(score_ai.ANSWERS.read_text(encoding="utf-8")) if b["triage"] == "REAL"}
    saved = {row["id"] for row in json.loads(score_ai.RESULTS.read_text(encoding="utf-8"))}
    review = json.loads(score_ai.REVIEW.read_text(encoding="utf-8"))
    assert saved == real and real <= set(review)
    assert score_ai.DEV_SET <= real


def test_the_explainer_uses_prompt_v2():
    assert explainer.PROMPT_VERSION == "explain_v2" and explainer.PROMPT_FILE.exists()
    prompt = explainer.system_prompt()
    assert "what the code gave" in prompt and "Answer with JSON only" in prompt
