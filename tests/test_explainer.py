"""Explainer: one question to Ollama, one retry with the problems listed, then ExplainError (facts only).

Ollama is replaced by a fake ask_model(), so these tests do not need the model. The live check with the
real model is in tests/test_explain_prompt.py.
"""
import json

import httpx
import pytest

from regtrace.config import settings
from regtrace.pipeline import explainer
from regtrace.pipeline.types import Bundle, Explanation

BUNDLE = Bundle(parts={"failure": "tests/test_books.py::test_title\nAttributeError: 'NoneType'",
                       "test": 'def test_title(catalogue):\n    assert catalogue.title_of("999") == "Unknown book"'})
GOOD = {"bug_type": "none_check_removed",
        "explanation": "The guilty commit removed the check for a missing book in title_of, so asking for an "
                       "ISBN that is not in the catalogue now fails instead of returning Unknown book.",
        "suspect_function": "title_of", "evidence_used": ["diff", "test"], "not_sure": False}
CUT = dict(GOOD, explanation="The test expected `catalogue.title_of(")  # what the model really did on P03


class FakeOllama:
    """Gives the replies in order. A reply that is an exception is raised instead."""

    def __init__(self, monkeypatch, *replies):
        self.replies, self.questions, self.seeds = list(replies), [], []
        monkeypatch.setattr(explainer, "ask_model", self.ask)

    def ask(self, messages, seed):
        assert [m["role"] for m in messages] == ["system", "user"]
        self.questions.append(messages[1]["content"])
        self.seeds.append(seed)
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply if isinstance(reply, str) else json.dumps(reply)


def test_good_answer_first_time(monkeypatch):
    ollama = FakeOllama(monkeypatch, GOOD)
    answer = explainer.explain(BUNDLE, "none_check_removed")
    assert answer == Explanation(**GOOD)
    assert len(ollama.questions) == 1 and ollama.seeds == [explainer.SEED]
    assert "Bug type from the rules: none_check_removed" in ollama.questions[0]
    assert 'title_of("999")' in ollama.questions[0]  # the first question shows the evidence exactly


def test_bad_answer_gets_one_retry_with_single_quotes_and_the_problems(monkeypatch):
    ollama = FakeOllama(monkeypatch, CUT, GOOD)
    assert explainer.explain(BUNDLE, "unknown").suspect_function == "title_of"
    retry = ollama.questions[1]
    assert "title_of('999')" in retry and '"' not in retry.split("Your first answer")[0]
    assert "explanation has 4 words, not 20 to 120" in retry
    assert ollama.seeds == [explainer.SEED, explainer.SEED]  # same seed: only the question changes


def test_bad_answer_twice_gives_explain_error(monkeypatch):
    FakeOllama(monkeypatch, CUT, dict(GOOD, bug_type="typo"))
    with pytest.raises(explainer.ExplainError, match="unknown bug_type 'typo'"):
        explainer.explain(BUNDLE, "unknown")


def test_text_that_is_not_json(monkeypatch):
    ollama = FakeOllama(monkeypatch, "Sure! Here is the answer:", GOOD)
    assert explainer.explain(BUNDLE, "unknown").bug_type == "none_check_removed"
    assert "the answer is not valid JSON" in ollama.questions[1]


def test_ollama_down_gives_explain_error(monkeypatch):
    FakeOllama(monkeypatch, httpx.ConnectError("refused"), httpx.ReadTimeout("120 s"))
    with pytest.raises(explainer.ExplainError, match="Ollama did not answer"):
        explainer.explain(BUNDLE, "unknown")


def test_ollama_back_on_the_second_try(monkeypatch):
    FakeOllama(monkeypatch, httpx.ConnectError("refused"), GOOD)
    assert explainer.explain(BUNDLE, "unknown").explanation.startswith("The guilty commit")


def test_ask_model_sends_the_settings_from_the_design_report(monkeypatch):
    sent = {}

    def fake_post(url, timeout, json):
        sent.update(url=url, timeout=timeout, body=json)
        return httpx.Response(200, json={"message": {"content": "{}"}}, request=httpx.Request("POST", url))

    monkeypatch.setattr(settings, "ollama_url", "http://ollama.test:11434/")
    monkeypatch.setattr(explainer.httpx, "post", fake_post)
    assert explainer.ask_model([{"role": "user", "content": "hi"}], 42) == "{}"
    assert sent["url"] == "http://ollama.test:11434/api/chat" and sent["timeout"] == 120
    body = sent["body"]
    assert body["model"] == settings.model_name and body["stream"] is False
    assert body["format"] == explainer.ANSWER_SCHEMA
    assert body["options"] == {"temperature": 0, "seed": 42, "num_ctx": settings.num_ctx, "num_predict": 400}
