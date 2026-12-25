"""Run the AI steps (context, rules, explain, verify) on every real planted bug and score the answers.

Needs Docker (to get the real failure) and Ollama with qwen2.5-coder:1.5b. Run from the project folder:

    python -m planted.score_ai                      uses ../library-app (made by python -m planted.build)
    python -m planted.score_ai --repo PATH          another copy of library-app
    python -m planted.score_ai --only P01 P03       some bugs only (nothing is written)
    python -m planted.score_ai --report             rebuild docs/AI_RESULTS.md from the saved results, no AI

Writes planted/ai_results.json (the raw scores) and docs/AI_RESULTS.md. The "Explanation right?" column comes from planted/ai_review.json, where a person
writes their own judgement of each explanation after reading it. The script cannot judge that itself.
"""
import argparse
import json
import time
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path

from regtrace.config import settings
from regtrace.pipeline import context, explainer, rules, runner, verifier

HERE = Path(__file__).resolve().parent
ANSWERS = HERE / "answers.json"
REVIEW = HERE / "ai_review.json"
RESULTS = HERE / "ai_results.json"
REPORT = HERE.parent / "docs" / "AI_RESULTS.md"
DEFAULT_REPO = HERE.parent.parent / "library-app"

# The prompt may only be tuned on these bugs (the hand-made bundles in tests/explain_bundles.py). The others are the test set.
DEV_SET = {"P01", "P03", "P05", "P06", "P09"}


@dataclass
class Score:
    id: str
    expected_type: str
    expected_function: str
    rule_type: str = ""
    ai_type: str = ""            # what the AI said, before the rule wins
    final_type: str = ""         # what the case gets (same order as worker._explain)
    ai_function: str = ""
    level: str = ""
    made_up: list[str] = field(default_factory=list)
    tries: int = 0
    seconds: float = 0.0         # explain step only
    tokens: int = 0
    explanation: str = ""
    error: str = ""

    @property
    def usable(self) -> bool:
        return self.level == "unverified"

    @property
    def type_right(self) -> bool:
        return self.final_type == self.expected_type

    @property
    def function_right(self) -> bool:
        """Right if the AI named the planted function. "Catalogue.title_of" counts for "title_of"."""
        return self.ai_function.rsplit(".", 1)[-1] == self.expected_function


def count_calls(real):
    """Wrap explainer.ask_model so we can see how many tries explain() needed."""
    def wrapped(messages, seed):
        wrapped.calls += 1
        return real(messages, seed)
    wrapped.calls = 0
    return wrapped


def score_bug(repo: str, bug: dict) -> Score:
    score = Score(bug["id"], bug["bug_type"], bug["suspect_function"])
    run = runner.run_tests(repo, bug["culprit"], [bug["test_id"]])
    if bug["test_id"] not in run.failed():
        score.error = f"the test did not fail on the guilty commit ({run.status})"
        return score

    bundle = context.build_context(repo, bug["culprit"], bug["test_id"], run.details.get(bug["test_id"], {}))
    score.tokens = bundle.tokens
    score.rule_type = rules.classify(bundle)

    real_ask = explainer.ask_model
    explainer.ask_model = count_calls(real_ask)
    started = time.monotonic()
    try:
        answer = explainer.explain(bundle, score.rule_type)
    except explainer.ExplainError as exc:
        answer, score.error = None, str(exc)
    finally:
        score.seconds = time.monotonic() - started
        score.tries = explainer.ask_model.calls
        explainer.ask_model = real_ask

    verdict = verifier.verify(bundle, answer, score.rule_type)
    score.level = verdict.level
    if answer is not None:
        score.ai_type, score.ai_function = answer.bug_type, answer.suspect_function
        score.made_up = verifier.unknown_names(bundle, answer)
    if verdict.explanation is not None:
        score.explanation = verdict.explanation.explanation

    if score.rule_type != "unknown":
        score.final_type = score.rule_type
    elif verdict.explanation is not None:
        score.final_type = verdict.explanation.bug_type
    else:
        score.final_type = "other"
    return score


def yes(flag: bool) -> str:
    return "yes" if flag else "**no**"


def report(scores: list[Score], review: dict[str, str]) -> str:
    n = len(scores)

    def count(test) -> str:
        return f"{sum(1 for s in scores if test(s))}/{n}"

    lines = [
        "# AI results on the planted bugs",
        "",
        f"Made by `python -m planted.score_ai` on {date.today():%d %b %Y}. "
        f"Model {settings.model_name}, prompt {explainer.PROMPT_VERSION}, temperature 0, seed {explainer.SEED}.",
        "Only the real bugs are here: the flaky (P11) and environment (P12) cases never reach the AI.",
        "Dev set (the prompt may be tuned on these): " + ", ".join(sorted(DEV_SET)) + ". The rest is the test set.",
        "",
        "## Summary",
        "",
        "| Measure | Result |",
        "| --- | --- |",
        f"| Usable answer (valid JSON, no made-up names) | {count(lambda s: s.usable)} |",
        f"| Answered on the first try | {count(lambda s: s.tries == 1)} |",
        f"| Right suspect function | {count(lambda s: s.function_right)} |",
        f"| Right bug type from the rules alone | {count(lambda s: s.rule_type == s.expected_type)} |",
        f"| Right bug type from the AI alone | {count(lambda s: s.ai_type == s.expected_type)} |",
        f"| Right bug type on the case (rule first, then AI) | {count(lambda s: s.type_right)} |",
        f"| Explanation right (judged by a person) | {count(lambda s: review.get(s.id, '').lower().startswith('yes'))} |",
        f"| Slowest explain step | {max((s.seconds for s in scores), default=0):.1f} s |",
        "",
        "## Each bug",
        "",
        "| Bug | Set | Expected type | Rule | AI | Case gets | Type right | Function (AI) | Function right "
        "| Usable | Tries | Seconds | Tokens | Explanation right? |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for s in scores:
        lines.append(
            f"| {s.id} | {'dev' if s.id in DEV_SET else 'test'} | {s.expected_type} | {s.rule_type} | {s.ai_type or '-'} "
            f"| {s.final_type} | {yes(s.type_right)} | {s.ai_function or '-'} | {yes(s.function_right)} "
            f"| {yes(s.usable)} | {s.tries} | {s.seconds:.1f} | {s.tokens} | {review.get(s.id, 'not checked yet')} |")
    lines += ["", "## The explanations students would see", ""]
    for s in scores:
        text = s.explanation or f"(facts only: {s.error or 'answer dropped by the verifier'})"
        extra = f" Made-up names: {', '.join(s.made_up)}." if s.made_up else ""
        lines += [f"**{s.id}** ({s.expected_function}, {s.expected_type}).{extra}", "", f"> {text}", ""]
    notes = review.get("_notes", [])  # what a person found while reading the answers
    if notes:
        lines += ["## Notes", ""] + [f"- {note}" for note in notes] + [""]
    return "\n".join(lines)


def write_report(scores: list[Score], review: dict) -> None:
    REPORT.write_text(report(scores, review) + "\n", encoding="utf-8")
    print(f"Written {REPORT.relative_to(HERE.parent)}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", type=Path, default=DEFAULT_REPO, help="the library-app folder")
    parser.add_argument("--only", nargs="*", help="bug IDs to run; the report is not written")
    parser.add_argument("--report", action="store_true", help="only rebuild the report from planted/ai_results.json")
    args = parser.parse_args()
    review = json.loads(REVIEW.read_text(encoding="utf-8")) if REVIEW.exists() else {}
    if args.report:
        scores = [Score(**row) for row in json.loads(RESULTS.read_text(encoding="utf-8"))]
        write_report(scores, review)
        return

    bugs = [b for b in json.loads(ANSWERS.read_text(encoding="utf-8")) if b["triage"] == "REAL"]
    if args.only:
        bugs = [b for b in bugs if b["id"] in args.only]

    scores = []
    for bug in bugs:
        s = score_bug(str(args.repo), bug)
        scores.append(s)
        print(f"{s.id}: rule {s.rule_type}, AI {s.ai_type or '-'}, case {s.final_type} ({'right' if s.type_right else 'WRONG'}); "
              f"function {s.ai_function or '-'} ({'right' if s.function_right else 'WRONG'}); "
              f"{s.level}, {s.tries} tries, {s.seconds:.1f} s {s.error}")
        if s.explanation:
            print("   ", s.explanation)
    if not args.only:
        RESULTS.write_text(json.dumps([asdict(s) for s in scores], indent=2) + "\n", encoding="utf-8")
        write_report(scores, review)


if __name__ == "__main__":
    main()
