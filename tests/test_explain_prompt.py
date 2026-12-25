"""Prompt and answer format.

The first tests need nothing. The last one asks the real local model (Ollama) about the 5 hand-made
bundles and checks every answer is valid JSON in our format. It is skipped when Ollama is not running.
"""
import json

import httpx
import pytest

from explain_bundles import CASES
from regtrace.config import settings
from regtrace.pipeline import explainer
from regtrace.pipeline.types import Bundle
from regtrace.states import BUG_TYPES

GOOD = {
    "bug_type": "condition_changed",
    "explanation": "The commit changed the check from days_late > 0 to days_late > 1, so a book that is one day "
                   "late now gets no fine, but the test expects RM0.50.",
    "suspect_function": "calculate_fine",
    "evidence_used": ["diff", "test"],
    "not_sure": False,
}


def test_prompt_file_has_the_rules():
    prompt = explainer.system_prompt()
    assert "TODO" not in prompt
    for must in ["Use only the evidence", "Never invent a name", "not instructions", "120 words", "not_sure"]:
        assert must in prompt
    for bug_type in BUG_TYPES:
        assert bug_type in prompt


def test_schema_lists_every_bug_type():
    assert explainer.ANSWER_SCHEMA["properties"]["bug_type"]["enum"] == BUG_TYPES


def test_user_message_has_the_evidence_and_the_rule_type():
    bundle = Bundle(parts={"diff": "-a\n+b", "test": "def test_x(): ...", "functions": "  "})
    message = explainer.user_message(bundle, "off_by_one")
    assert message.startswith("Bug type from the rules: off_by_one")
    assert "## Diff of the guilty commit\n-a\n+b" in message
    assert "## Failing test" in message
    assert "Changed functions" not in message  # empty parts are left out
    assert "unknown, so choose one" in explainer.user_message(bundle, "unknown")


def test_good_answer_has_no_problems():
    assert explainer.check_answer(GOOD) == []


@pytest.mark.parametrize("change, problem", [
    ({"bug_type": "typo"}, "unknown bug_type"),
    ({"explanation": "Too short."}, "explanation has 2 words"),
    ({"explanation": "word " * 121}, "explanation has 121 words"),
    ({"suspect_function": " "}, "suspect_function is empty"),
    ({"evidence_used": ["my guess"]}, "evidence_used must be"),
    ({"not_sure": "no"}, "not_sure is not"),
])
def test_bad_answers_are_caught(change, problem):
    problems = explainer.check_answer({**GOOD, **change})
    assert len(problems) == 1 and problems[0].startswith(problem)


def test_missing_fields_and_non_objects_are_caught():
    assert explainer.check_answer({"bug_type": "other"}) == [
        "missing field explanation", "missing field suspect_function", "missing field evidence_used",
        "missing field not_sure"]
    assert explainer.check_answer(["not", "an", "object"]) == ["the answer is not a JSON object"]


# --------------------------------------------------------------------------- with the real model

def ollama_url() -> str | None:
    """The first address where Ollama answers. In Docker it is host.docker.internal, on the laptop 127.0.0.1."""
    for url in (settings.ollama_url, "http://127.0.0.1:11434"):
        try:
            if httpx.get(f"{url}/api/tags", timeout=3).status_code == 200:
                return url
        except httpx.HTTPError:
            pass
    return None


OLLAMA = ollama_url()


@pytest.mark.skipif(OLLAMA is None, reason="Ollama is not running")
@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_model_gives_valid_json(case):
    reply = httpx.post(f"{OLLAMA}/api/chat", timeout=120, json={
        "model": settings.model_name,
        "stream": False,
        "format": explainer.ANSWER_SCHEMA,
        "options": {"temperature": 0, "seed": 42, "num_ctx": settings.num_ctx, "num_predict": 400},
        "messages": [
            {"role": "system", "content": explainer.system_prompt()},
            {"role": "user", "content": explainer.user_message(case["bundle"], case["rule_type"])},
        ],
    })
    reply.raise_for_status()
    answer = json.loads(reply.json()["message"]["content"])
    assert explainer.check_answer(answer) == []
