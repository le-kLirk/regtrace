"""Rule classifier: one test per rule, with small diffs that are NOT the planted bugs,
then a score on the 10 real planted bugs."""
import json
import subprocess

import pytest

from planted import build
from regtrace.pipeline import rules
from regtrace.pipeline.types import Bundle
from regtrace.states import BUG_TYPES


def diff(path: str, removed: list[str], added: list[str]) -> str:
    """A unified diff for one file, like `git show` prints it."""
    body = [f"-{line}" for line in removed] + [f"+{line}" for line in added]
    return "\n".join([f"diff --git a/{path} b/{path}", f"--- a/{path}", f"+++ b/{path}",
                      "@@ -1,9 +1,9 @@ def something():", "     unchanged = 1", *body]) + "\n"


def classify(*diffs: str) -> str:
    return rules.classify(Bundle(parts={"diff": "".join(diffs)}))


@pytest.mark.parametrize("removed, added, expected", [
    # condition_changed: a comparison or the logic of a condition changed
    (["    if score >= 50:"], ["    if score > 50:"], "condition_changed"),
    (["    if user.active:"], ["    if not user.active:"], "condition_changed"),
    (["    while left < right and found:"], ["    while left < right or found:"], "condition_changed"),
    (["    if days_late > 0:"], ["    if days_late > 1:"], "condition_changed"),  # in a condition: not off-by-one
    # none_check_removed
    (["    if order is None:", "        return 0", "    return order.total"], ["    return order.total"],
     "none_check_removed"),
    # off_by_one: range bound, a new range(1, ...), or a constant changed by exactly 1
    (["    for i in range(len(items)):"], ["    for i in range(len(items) - 1):"], "off_by_one"),
    (["    return names[:n]"], ["    return names[: n - 1]"], "off_by_one"),
    (["MAX_RETRIES = 3"], ["MAX_RETRIES = 4"], "off_by_one"),
    # wrong_calculation: same variable, different arithmetic
    (["    total = price * quantity"], ["    total = price + quantity"], "wrong_calculation"),
    (["    return width * height"], ["    return width * width"], "wrong_calculation"),
    # signature_mismatch: parameters added, removed or renamed
    (["def area(width, height):"], ["def area(width, height, unit):"], "signature_mismatch"),
    (["def send(to, body):"], ["def send(recipient, body):"], "signature_mismatch"),
    # return_value_changed: return type changed, or the returned value is now stored instead
    (["def total(items) -> float:"], ["def total(items) -> str:"], "return_value_changed"),
    (["    return round(amount, 2)"], ["    self.amount = round(amount, 2)", "    return self"],
     "return_value_changed"),
    # error_handling_changed
    (["    except KeyError:"], ["    except ValueError:"], "error_handling_changed"),
    (["        raise ValueError('empty cart')"], ["        print('empty cart')"], "error_handling_changed"),
    # nothing matches: the AI decides
    (['    message = f"Hello {name}"'], ['    message = f"Hi {name}"'], "unknown"),
    (["    items.sort()"], ["    items.reverse()"], "unknown"),
])
def test_rule(removed, added, expected):
    assert classify(diff("shop/cart.py", removed, added)) == expected


def test_only_config_files_changed_is_dependency_config():
    assert classify(diff("requirements.txt", ["requests==2.31"], ["requests==2.32"])) == "dependency_config"
    assert classify(diff("app/settings.json", ['  "limit": 5'], ['  "limit": 3'])) == "dependency_config"


def test_changes_to_tests_and_readme_are_ignored():
    assert classify(diff("tests/test_cart.py", ["    assert total > 0"], ["    assert total >= 0"])) == "unknown"
    assert classify(diff("README.md", ["Old text"], ["New text"])) == "unknown"


def test_code_change_wins_over_test_change_in_the_same_commit():
    code = diff("shop/cart.py", ["    if qty > 0:"], ["    if qty > 1:"])
    test = diff("tests/test_cart.py", ["def test_a(x):"], ["def test_a(x, y):"])
    assert classify(test, code) == "condition_changed"


def test_code_python_cannot_read_is_other():
    """Found in testing: a missing "]" was called wrong_calculation because the new line had a "*" in it."""
    change = diff("library/fines.py", [], ['        fine = days_late * settings["fine_per_day"'])
    failure = ("tests/test_fines.py::test_fine_one_day_late\n"
               "Test file could not be imported: SyntaxError: '[' was never closed")
    assert rules.classify(Bundle(parts={"diff": change, "failure": failure})) == "other"
    assert rules.classify(Bundle(parts={"diff": change, "failure": "AssertionError: assert 0.0 == 0.5"})) != "other"


def test_empty_diff_is_unknown():
    assert rules.classify(Bundle()) == "unknown"


# --------------------------------------------------------------------------- planted bugs

@pytest.fixture(scope="module")
def planted(tmp_path_factory):
    out = tmp_path_factory.mktemp("rules") / "library-app"
    build.build(out)
    return out, json.loads(build.ANSWERS.read_text(encoding="utf-8"))


def test_planted_bugs(planted):
    repo, answers = planted
    for a in answers:
        if a["triage"] != "REAL":
            continue
        commit_diff = subprocess.run(["git", "show", "--format=", a["culprit"]], cwd=repo,
                                     capture_output=True, text=True, check=True).stdout
        got = rules.classify(Bundle(parts={"diff": commit_diff}))
        assert got in BUG_TYPES + ["unknown"]
        # P09 ("other") has no rule on purpose: the rules say "unknown" and the AI decides
        expected = "unknown" if a["bug_type"] == "other" else a["bug_type"]
        assert got == expected, f"{a['id']}: rules said {got}, answer is {a['bug_type']}"
