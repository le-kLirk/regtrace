"""The steps of the search on the Case Detail screen, in plain English.

The worker saves one CaseStep row per step, with the step's output as JSON (see worker.py). This module turns
each row into a title, a one-line summary and a few detail lines, so the page reads like a story:
detect, triage, bisect, evidence, rules, AI, verify, notify. The raw JSON is still shown on the page,
folded away, for anyone who wants to check.
"""
import json
from dataclasses import dataclass, field

from regtrace.models import CaseStep

TITLES = {
    "detect": "Detect",
    "triage": "Triage",
    "bisect": "Bisect",
    "context": "Evidence",
    "rules": "Rules",
    "explain": "AI explanation",
    "verify": "Verify",
    "notify": "Notify",
    "notify_team": "Team message",
    "fix": "Fix check",
}

TRIAGE_TEXT = {
    "REAL": "Real failure: it fails every time on the new commit and passes every time on the last good one.",
    "FLAKY": "Flaky: it passed and failed on the same commit when re-run, so nobody is blamed.",
    "ENV_DRIFT": "Environment changed: the last good commit fails now too, so nobody is blamed.",
}

CHECK_TEXT = {
    "answer": "the AI answered",
    "format": "answer format",
    "names_exist": "every name is in the evidence",
    "rule_agrees": "agrees with the rule",
    "safe_text": "no mentions, links or code blocks",
    "sure": "the AI was sure",
    "undo_fixes_test": "undoing the change makes the test pass",
}

MAX_LINE = 200


@dataclass
class StepView:
    """One row of "Steps of the search"."""
    title: str
    summary: str
    ok: bool = True
    details: list[str] = field(default_factory=list)
    finished_at: object = None
    seconds: float | None = None
    raw: str = ""
    end: str = ""  # "fixed", "closed" or "error" on the step where the case ended


def short(text, limit: int = MAX_LINE) -> str:
    text = " ".join(str(text or "").split())  # one line
    return text if len(text) <= limit else text[:limit - 3] + "..."


def sha7(sha) -> str:
    return (sha or "")[:7]


def words(name) -> str:
    return str(name or "unknown").replace("_", " ")


# --------------------------------------------------------------------------- one function per step

def detect(out: dict) -> tuple[str, list[str]]:
    failures = out.get("failures") or {}
    count = len(failures)
    summary = f"{count} test{'s' if count != 1 else ''} that passed before now fail{'s' if count == 1 else ''}."
    if out.get("split_from"):
        summary = f"Moved here from case {out['split_from']}: " + summary
    elif out.get("history"):
        summary = "Found in past commits: " + summary
    details = [f"{test}: {short((info or {}).get('message'), 150) or 'no message'}" for test, info in failures.items()]
    return summary, details


def triage(out: dict) -> tuple[str, list[str]]:
    result = out.get("result", "")
    tests = out.get("tests") or {}
    details = []
    if len(set(tests.values())) > 1:  # mixed: say which test got which answer
        details = [f"{test}: {words(verdict).lower()}" for test, verdict in tests.items()]
        details.append("Tests with a different answer were moved to a case of their own.")
    return TRIAGE_TEXT.get(result, f"Result: {result}"), details


def bisect(out: dict) -> tuple[str, list[str]]:
    details = []
    if out.get("skipped"):
        details.append(f"{len(out['skipped'])} commit(s) skipped because they could not be installed.")
    if not out.get("culprit"):
        return "The guilty commit could not be found.", details
    who = out.get("author_name") or "an unknown author"
    summary = f"Guilty commit {sha7(out['culprit'])} by {who}."
    if out.get("confirmed"):
        details.insert(0, "Confirmed: it fails 3 of 3 times and the commit before it passes 3 of 3 times.")
    else:
        details.insert(0, "Not confirmed: the re-runs did not agree, so treat it with care.")
    return summary, details


def context(out: dict) -> tuple[str, list[str]]:
    parts = ", ".join(words(p) for p in out.get("parts") or [])
    summary = f"Evidence for the AI: {out.get('tokens', 0)} tokens ({parts or 'no parts'})."
    dropped = out.get("dropped") or []
    return summary, ([f"Left out to fit the limit: {', '.join(dropped)}."] if dropped else [])


def rules(out: dict) -> tuple[str, list[str]]:
    bug_type = out.get("bug_type")
    if not bug_type or bug_type == "unknown":
        return "No rule matched, so the AI chooses the bug type.", []
    return f"Rule found the bug type: {words(bug_type)}.", []


def explain(out: dict) -> tuple[str, list[str]]:
    summary = f"AI says: {words(out.get('bug_type'))}, in {out.get('suspect_function') or 'an unknown function'}."
    details = [short(out.get("explanation"), 400)] if out.get("explanation") else []
    if out.get("not_sure"):
        details.append("The AI said it was not sure.")
    return summary, details


def verify(out: dict) -> tuple[str, list[str]]:
    checks = out.get("checks") or {}
    passed = [CHECK_TEXT.get(k, k) for k, v in checks.items() if v]
    failed = [CHECK_TEXT.get(k, k) for k, v in checks.items() if not v]
    details = []
    if passed:
        details.append("Passed: " + ", ".join(passed) + ".")
    if failed:
        details.append("Failed: " + ", ".join(failed) + ".")
    return f"Evidence level: {words(out.get('level'))}.", details


def notify(out: dict) -> tuple[str, list[str]]:
    if out.get("history"):
        return "No Discord message, because this case was loaded from past commits.", []
    if out.get("sent"):
        return "Discord message sent to the team.", []
    return "Discord message not sent.", [short(out.get("error"))] if out.get("error") else []


def notify_team(out: dict) -> tuple[str, list[str]]:
    if out.get("sent"):
        return "Team message sent. It mentions nobody.", []
    return "Team message not sent.", [short(out.get("error"))] if out.get("error") else []


def fix(out: dict) -> tuple[str, list[str]]:
    commit = sha7(out.get("commit"))
    if out.get("state") == "FIXED":
        return f"The test passes again on commit {commit}, so the case is closed as fixed.", []
    return f"On commit {commit} the test was deleted or skipped, so the case is closed.", []


DESCRIBE = {"detect": detect, "triage": triage, "bisect": bisect, "context": context, "rules": rules,
            "explain": explain, "verify": verify, "notify": notify, "notify_team": notify_team, "fix": fix}


# --------------------------------------------------------------------------- the whole list

# When the worker stops with an error, it names the step after the state it was in (worker._fail)
STOPPED_IN = {"detected", "triaging", "confirmed", "bisecting", "culprit_found", "explaining", "notifying"}


def ending(name: str, output: dict, error: str | None) -> str:
    """How the case ended at this step: "fixed", "closed", "error", or "" if it carried on."""
    if error:
        return "error" if name in STOPPED_IN else ""
    if name == "fix":
        return "fixed" if output.get("state") == "FIXED" else "closed"
    if name == "triage" and output.get("result") in ("FLAKY", "ENV_DRIFT"):
        return "closed"
    return ""


def describe(step: CaseStep, since=None) -> StepView:
    """One CaseStep row as a StepView. A step that failed shows its error; an unknown step shows its JSON.
    `since` is when the step before it finished: the steps run one after another, so the time between the two
    is how long this step took (some steps share a start time, e.g. the AI answer is saved after the evidence)."""
    title = TITLES.get(step.step_name, words(step.step_name).capitalize())
    output = step.output if isinstance(step.output, dict) else {}
    if step.error:
        summary, details, ok = short(step.error, 400), [], False
        if step.step_name == "explain":
            summary = "No AI answer, so the message has the facts only: " + summary
    elif step.step_name in DESCRIBE:
        summary, details = DESCRIBE[step.step_name](output)
        ok = not (step.step_name in ("notify", "notify_team") and not output.get("sent"))
    else:
        summary, details, ok = short(json.dumps(step.output)), [], True
    seconds = None
    start = since or step.started_at
    if start and step.finished_at:
        seconds = max((step.finished_at - start).total_seconds(), 0.0)
    raw = json.dumps(step.output, indent=2, default=str) if step.output is not None else ""
    return StepView(title=title, summary=summary, ok=ok, details=details, finished_at=step.finished_at,
                    seconds=seconds, raw=raw, end=ending(step.step_name, output, step.error))


def describe_all(steps: list[CaseStep]) -> list[StepView]:
    views, since = [], None
    for step in steps:
        # The fix check runs on a later push, maybe days later: count only its own time
        views.append(describe(step, None if step.step_name == "fix" else since))
        since = step.finished_at or since
    return views
