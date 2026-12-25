"""Step 5: Rule classifier.

Labels simple bug types from the code change. Returns "unknown" when no rule matches,
and then the AI decides the type.

Input: bundle.parts["diff"], the unified diff of the guilty commit (the output of `git show`).
Test files are ignored: we want to know what changed in the student's code, not in the tests.

The rules are checked in a fixed order; the first match wins.
That order matters: `days_late > 0` -> `days_late > 1` changes a constant by 1, but it is inside a
condition, so the first rule calls it "condition_changed" (this is on purpose).

A rule's answer is trusted over the AI's, so every rule is strict: when in doubt it does not match.
"""
import re
from difflib import SequenceMatcher

from regtrace.pipeline.types import Bundle

TOKEN = re.compile(r'"[^"]*"|\'[^\']*\'|\d+(?:\.\d+)?|\w+|==|!=|<=|>=|//|\*\*|->|\S')
COMPARISONS = {"<", ">", "<=", ">=", "==", "!="}
CONDITION_TOKENS = COMPARISONS | {"and", "or", "not", "is", "in"}
ARITHMETIC = {"+", "-", "*", "/", "//", "%", "**"}
CONFIG_FILE = re.compile(r"(^|/)requirements[^/]*\.txt$|\.(json|ini|toml|cfg|ya?ml|lock)$")
NONE_CHECK = re.compile(r"\bis\s+(not\s+)?None\b|[!=]=\s*None\b")
ERROR_HANDLING = re.compile(r"^(raise\b|try\s*:|except\b|finally\s*:)")
DEF_LINE = re.compile(r"^(?:async\s+)?def\s+(\w+)\s*\((.*)\)\s*(?:->\s*(.+?))?\s*:\s*$")
ASSIGNMENT = re.compile(r"^([\w.\[\]\"']+)\s*([-+*/%]?=)\s*(.+)$")
RETURN = re.compile(r"^return\s+(.+)$")
BROKEN_CODE = re.compile(r"\b(SyntaxError|IndentationError|TabError)\b")


# --------------------------------------------------------------------------- reading the diff

def is_test_file(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return path.startswith(("tests/", "test/")) or name.startswith("test_") or name.endswith("_test.py") \
        or name == "conftest.py"


def changed_lines(diff: str) -> dict[str, dict[str, list[str]]]:
    """{file: {"removed": [...], "added": [...]}} with each line stripped. Blank lines are left out."""
    files, current, in_hunk = {}, None, False
    for line in diff.splitlines():
        if line.startswith("diff --git"):
            current, in_hunk = None, False
        elif line.startswith("+++ "):
            path = line[4:].strip()
            current = None if path == "/dev/null" else path.removeprefix("b/")
            if current:
                files.setdefault(current, {"removed": [], "added": []})
        elif line.startswith("@@"):
            in_hunk = True
        elif in_hunk and current and line[:1] in "+-" and line.strip() not in ("+", "-"):
            files[current]["added" if line[0] == "+" else "removed"].append(line[1:].strip())
    return files


def tokens(line: str) -> list[str]:
    return TOKEN.findall(line)


def changed_tokens(old: str, new: str) -> list[str]:
    """The tokens that differ between two lines (taken out or put in)."""
    a, b = tokens(old), tokens(new)
    out = []
    for op, i1, i2, j1, j2 in SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op != "equal":
            out += a[i1:i2] + b[j1:j2]
    return out


def is_number(token: str) -> bool:
    return re.fullmatch(r"\d+(\.\d+)?", token) is not None


def pairs(change: dict[str, list[str]]):
    """Every (removed line, added line) pair in one file: the 'before' and 'after' of an edited line."""
    for old in change["removed"]:
        for new in change["added"]:
            if old != new:
                yield old, new


# --------------------------------------------------------------------------- the rules, in order

def condition_changed(change) -> bool:
    """A comparison or the logic of a condition changed: only comparison words, and/or/not, or numbers differ."""
    for old, new in pairs(change):
        is_condition = old.startswith(("if ", "elif ", "while ")) or set(tokens(old) + tokens(new)) & CONDITION_TOKENS
        diff = changed_tokens(old, new)
        if is_condition and diff and all(t in CONDITION_TOKENS or is_number(t) for t in diff):
            return True
    return False


def none_check_removed(change) -> bool:
    removed = any(NONE_CHECK.search(line) for line in change["removed"])
    still_there = any(NONE_CHECK.search(line) for line in change["added"])
    return removed and not still_there


def off_by_one(change) -> bool:
    """A number changed by exactly 1, a range() bound changed, or a new range(1, ...) / [x - 1] appears."""
    for old, new in pairs(change):
        diff = changed_tokens(old, new)
        numbers = [t for t in diff if is_number(t)]
        if len(diff) == 2 and len(numbers) == 2 and abs(float(numbers[0]) - float(numbers[1])) == 1:
            return True
        if "range" in tokens(old) and "range" in tokens(new) and diff:
            return True
    new_bound = re.compile(r"range\(\s*1\s*,|range\([^)]*[-+]\s*1\s*\)|\[[^\]]*[-+]\s*1\s*[\]:]")
    return any(new_bound.search(line) for line in change["added"]) and \
        not any(new_bound.search(line) for line in change["removed"])


def wrong_calculation(change) -> bool:
    """The same variable (or return) is computed with a different arithmetic expression."""
    def target_and_value(line):
        if m := RETURN.match(line):
            return "return", m.group(1)
        if (m := ASSIGNMENT.match(line)) and m.group(2) == "=":
            return m.group(1), m.group(3)
        return None, None

    for old, new in pairs(change):
        (t1, v1), (t2, v2) = target_and_value(old), target_and_value(new)
        if t1 and t1 == t2 and v1 != v2 and (set(tokens(v1)) | set(tokens(v2))) & ARITHMETIC:
            return True
    return False


def definitions(lines: list[str]) -> dict[str, tuple[str, str]]:
    """{function name: (parameters, return annotation)} for every def line."""
    found = {}
    for line in lines:
        if m := DEF_LINE.match(line):
            found[m.group(1)] = (re.sub(r"\s+", "", m.group(2)), (m.group(3) or "").strip())
    return found


def signature_mismatch(change) -> bool:
    before, after = definitions(change["removed"]), definitions(change["added"])
    return any(name in after and after[name][0] != params for name, (params, _) in before.items())


def return_value_changed(change) -> bool:
    """The return type changed, or what used to be returned is now stored somewhere else."""
    before, after = definitions(change["removed"]), definitions(change["added"])
    if any(name in after and after[name][1] != ret for name, (_, ret) in before.items()):
        return True
    for line in change["removed"]:
        if (m := RETURN.match(line)) and any(m.group(1) in new and not new.startswith("return") for new in change["added"]):
            return True
    return False


def error_handling_changed(change) -> bool:
    before = {line for line in change["removed"] if ERROR_HANDLING.match(line)}
    after = {line for line in change["added"] if ERROR_HANDLING.match(line)}
    return before != after


RULES = [
    ("condition_changed", condition_changed),
    ("none_check_removed", none_check_removed),
    ("off_by_one", off_by_one),
    ("wrong_calculation", wrong_calculation),
    ("signature_mismatch", signature_mismatch),
    ("return_value_changed", return_value_changed),
    ("error_handling_changed", error_handling_changed),
]


def classify(bundle: Bundle) -> str:
    """Return one of states.BUG_TYPES, or "unknown"."""
    if BROKEN_CODE.search(bundle.parts.get("failure", "")):
        return "other"  # the code cannot even be read by Python, so the diff rules would only guess
    files = {path: change for path, change in changed_lines(bundle.parts.get("diff", "")).items()
             if not is_test_file(path)}
    if not files:
        return "unknown"
    code = {path: change for path, change in files.items() if path.endswith(".py")}
    if not code:
        if all(CONFIG_FILE.search(path) for path in files):
            return "dependency_config"  # only requirements or settings files changed
        return "unknown"
    for bug_type, rule in RULES:
        if any(rule(change) for change in code.values()):
            return bug_type
    return "unknown"
