"""Step 7: Verifier.

Checks the AI answer with normal code, so the checks do not share the AI's mistakes. Each check is saved in Verdict.checks:

  format       the answer has the fixed JSON format (the same check as the Explainer's)
  names_exist  every function, variable and file name the AI mentions is really in the evidence,
               and so is the suspect function (stops made-up names)
  rule_agrees  the AI's bug type is the same as the rule's. If a rule matched, the rule always wins
  safe_text    the text had no @everyone, @here, mentions, links or code blocks (they are removed)
  sure         the AI did not say it was not sure

Evidence level shown to students:
  facts_only   no answer, or the format or names check failed: the AI text is dropped
  unverified   the checks passed, but the location is not proven by re-running the test
  verified     given afterwards by pipeline/hunk_undo.py: undoing the change in the suspect function makes
               the test pass. It needs the repository and the runner, which verify() is not given.
"""
import builtins
import dataclasses
import keyword
import re

from regtrace.pipeline import explainer
from regtrace.pipeline.notifier import sanitise
from regtrace.pipeline.types import Bundle, Explanation, Verdict
from regtrace.states import BUG_TYPES, EvidenceLevel

CODE_SPAN = re.compile(r"`([^`\n]+)`")
STRING = re.compile(r"'[^']*'|\"[^\"]*\"")
NAME = re.compile(r"[A-Za-z_]\w*")
FILE = re.compile(r"[\w./-]+\.(?:py|json|txt|toml|cfg|ini|ya?ml)\b")
SNAKE = re.compile(r"\b[A-Za-z]\w*_\w*\b")              # calculate_fine, days_late
CALL = re.compile(r"\b([A-Za-z_]\w*)\s*\(")              # borrow(
CAMEL = re.compile(r"\b[A-Z][a-z0-9]+[A-Z]\w*\b")        # ValueError, AttributeError
ALWAYS_KNOWN = set(dir(builtins)) | set(keyword.kwlist) | {"self", "cls"}


def mentioned_names(text: str) -> set[str]:
    """The code names in the AI's text. Inside `backticks` every name counts (strings are skipped);
    in normal words only things that clearly look like code: snake_case, name(, CamelCase and file names."""
    names = set(FILE.findall(text))
    for span in CODE_SPAN.findall(text):
        names |= set(NAME.findall(STRING.sub("", FILE.sub("", span))))
    plain = FILE.sub("", CODE_SPAN.sub(" ", text))
    names |= set(SNAKE.findall(plain)) | set(CALL.findall(plain)) | set(CAMEL.findall(plain))
    return names


def known_names(bundle: Bundle) -> set[str]:
    """Every name and file in the evidence: Bundle.names plus every word of the evidence text."""
    text = "\n".join(bundle.parts.values())
    return set(bundle.names) | set(NAME.findall(text)) | set(FILE.findall(text)) | ALWAYS_KNOWN


def unknown_names(bundle: Bundle, explanation: Explanation) -> list[str]:
    """Names the AI used that are not in the evidence. "Catalogue.title_of" is checked part by part.
    The cleaned text is checked, because that is the text students see."""
    known = known_names(bundle)
    wanted = mentioned_names(clean_text(explanation.explanation)) | set(explanation.suspect_function.split("."))
    return sorted(name for name in wanted if name and name not in known
                  and name.rsplit("/", 1)[-1] not in known)


def clean_text(text: str) -> str:
    """Remove @mentions, links and code blocks (the notifier's sanitise() plus ``` fences)."""
    return sanitise(text.replace("```", "")).strip()


def verify(bundle: Bundle, explanation: Explanation | None, rule_type: str) -> Verdict:
    """explanation=None (the explainer failed) must return a facts-only Verdict."""
    if explanation is None:
        return Verdict(level=EvidenceLevel.FACTS_ONLY, checks={"answer": False})

    made_up = unknown_names(bundle, explanation)
    checks = {
        "format": explainer.check_answer(dataclasses.asdict(explanation)) == [],
        "names_exist": not made_up,
        "rule_agrees": rule_type not in BUG_TYPES or rule_type == explanation.bug_type,
        "safe_text": clean_text(explanation.explanation) == explanation.explanation.strip(),
        "sure": not explanation.not_sure,
    }
    if not checks["format"] or not checks["names_exist"]:
        return Verdict(level=EvidenceLevel.FACTS_ONLY, checks=checks)  # drop the AI text

    checked = dataclasses.replace(
        explanation,
        bug_type=rule_type if rule_type in BUG_TYPES else explanation.bug_type,  # the rule wins
        explanation=clean_text(explanation.explanation),
    )
    return Verdict(level=EvidenceLevel.UNVERIFIED, checks=checks, explanation=checked)
