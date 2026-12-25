"""Step 6: Explainer. The only step that uses AI.

Sends one prompt (prompts/explain_v2.txt + the evidence bundle) to the local model through
Ollama and returns the answer in the fixed JSON format. Retries once on a bad answer.

Settings: temperature 0, a fixed seed, num_ctx set
explicitly (Ollama's default would silently cut a long prompt) and at most 400 tokens of output.
A bad answer gets one more try with the problems listed. With temperature 0 the same question
always gives the same answer, so the retry must change the question: it also turns double quotes in
the evidence into single quotes. (Seen on the planted bug P03: the model copied title_of("999") into
its answer, and the double quote ended the JSON text after 4 words. In Python both quotes mean the same.)

Prompt v2 gives the explanation a fixed order (what changed, what the test expected and got, why). Tuned on
the dev bugs only (P01, P03, P05, P06, P09); v1 is kept for comparison. Scores: python -m planted.score_ai.
"""
import json
from pathlib import Path

import httpx

from regtrace.config import settings
from regtrace.pipeline.types import Bundle, Explanation
from regtrace.states import BUG_TYPES

PROMPT_VERSION = "explain_v2"  # v2 asks for the change, expected and got, then why (docs/AI_RESULTS.md)
PROMPT_FILE = Path(__file__).resolve().parents[2] / "prompts" / f"{PROMPT_VERSION}.txt"

# What the model may list in "evidence_used"
EVIDENCE_KINDS = ["traceback", "diff", "test", "coverage"]

# The bundle parts in the order the model reads them, with the heading it sees for each
PART_HEADINGS = {
    "failure": "Failure (error message)",
    "call_path": "Call path (from the test to the failing line)",
    "diff": "Diff of the guilty commit",
    "functions": "Changed functions (before and after)",
    "test": "Failing test",
}

# Given to Ollama as `format`, so the model can only answer in this shape (structured output)
ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
        "bug_type": {"type": "string", "enum": BUG_TYPES},
        "explanation": {"type": "string"},
        "suspect_function": {"type": "string"},
        "evidence_used": {"type": "array", "items": {"type": "string", "enum": EVIDENCE_KINDS}},
        "not_sure": {"type": "boolean"},
    },
    "required": ["bug_type", "explanation", "suspect_function", "evidence_used", "not_sure"],
}

MIN_WORDS, MAX_WORDS = 20, 120

SEED = 42          # fixed, so the same evidence always gives the same answer
TIMEOUT = 120      # seconds
MAX_OUTPUT = 400   # tokens
ATTEMPTS = 2       # the first answer and one retry


class ExplainError(Exception):
    """Raised when Ollama is down, times out, or gives bad JSON twice. The case then gets facts only."""


def system_prompt() -> str:
    return PROMPT_FILE.read_text(encoding="utf-8")


def user_message(bundle: Bundle, rule_type: str) -> str:
    """The evidence as plain text with a heading per part. Empty parts are left out."""
    if rule_type in BUG_TYPES:
        lines = [f"Bug type from the rules: {rule_type}", ""]
    else:
        lines = ["Bug type from the rules: unknown, so choose one.", ""]
    lines.append("EVIDENCE")
    for part, heading in PART_HEADINGS.items():
        text = bundle.parts.get(part, "").strip()
        if text:
            lines += ["", f"## {heading}", text]
    return "\n".join(lines) + "\n"


def check_answer(answer) -> list[str]:
    """The problems with an answer from the model (a parsed JSON value). An empty list means it is valid.

    Only the format is checked here. Whether the names really exist in the evidence is the Verifier's job.
    """
    if not isinstance(answer, dict):
        return ["the answer is not a JSON object"]
    problems = [f"missing field {key}" for key in ANSWER_SCHEMA["required"] if key not in answer]
    if problems:
        return problems
    if answer["bug_type"] not in BUG_TYPES:
        problems.append(f"unknown bug_type {answer['bug_type']!r}")
    if not isinstance(answer["explanation"], str):
        problems.append("explanation is not text")
    elif not MIN_WORDS <= len(answer["explanation"].split()) <= MAX_WORDS:
        problems.append(f"explanation has {len(answer['explanation'].split())} words, not {MIN_WORDS} to {MAX_WORDS}")
    if not isinstance(answer["suspect_function"], str) or not answer["suspect_function"].strip():
        problems.append("suspect_function is empty")
    used = answer["evidence_used"]
    if not isinstance(used, list) or not all(kind in EVIDENCE_KINDS for kind in used):
        problems.append(f"evidence_used must be a list of {EVIDENCE_KINDS}")
    if not isinstance(answer["not_sure"], bool):
        problems.append("not_sure is not true or false")
    return problems


def ask_model(messages: list[dict], seed: int) -> str:
    """One call to Ollama on our own machine. Returns the model's reply text. Tests replace this."""
    reply = httpx.post(f"{settings.ollama_url.rstrip('/')}/api/chat", timeout=TIMEOUT, json={
        "model": settings.model_name,
        "stream": False,
        "format": ANSWER_SCHEMA,  # structured output: the model can only answer in this shape
        "options": {"temperature": 0, "seed": seed, "num_ctx": settings.num_ctx, "num_predict": MAX_OUTPUT},
        "messages": messages,
    })
    reply.raise_for_status()
    return reply.json()["message"]["content"]


def read_answer(text: str):
    """(answer, problems). The answer is None when the text is not JSON at all."""
    try:
        answer = json.loads(text)
    except ValueError:
        return None, ["the answer is not valid JSON"]
    return answer, check_answer(answer)


def retry_message(bundle: Bundle, rule_type: str, problems: list[str]) -> str:
    """The question for the second try: the evidence with single quotes, then what was wrong."""
    return (user_message(bundle, rule_type).replace('"', "'")
            + "\nYour first answer had these problems: " + "; ".join(problems) + ". "
            "Answer again in the same JSON format. The explanation must be 20 to 120 words.\n")


def explain(bundle: Bundle, rule_type: str) -> Explanation:
    """Ask the AI to explain the bug. Raises ExplainError if Ollama is down or the answer is bad twice;
    the worker then sends the facts without AI text (NFR-4)."""
    question = user_message(bundle, rule_type)
    problems = []
    for attempt in range(ATTEMPTS):
        if attempt > 0:
            question = retry_message(bundle, rule_type, problems)
        messages = [{"role": "system", "content": system_prompt()}, {"role": "user", "content": question}]
        try:
            text = ask_model(messages, SEED)
        except (httpx.HTTPError, KeyError, ValueError) as exc:
            problems = [f"Ollama did not answer ({type(exc).__name__}: {exc})"]
            continue
        answer, problems = read_answer(text)
        if not problems:
            return Explanation(bug_type=answer["bug_type"], explanation=answer["explanation"].strip(),
                               suspect_function=answer["suspect_function"].strip(),
                               evidence_used=list(answer["evidence_used"]), not_sure=answer["not_sure"])
    raise ExplainError(f"no usable answer after {ATTEMPTS} tries: " + "; ".join(problems))
