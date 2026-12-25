"""Context Builder: the evidence bundle for the AI, made by normal code from git and the traceback.

The first tests use the planted library-app repository with the failure details the runner really
gave for those bugs (copied below). The rest use tiny repositories made inside the test.
"""
import subprocess

import pytest

from planted import build
from regtrace.config import settings
from regtrace.pipeline import context, rules
from regtrace.pipeline.context import build_context, read_diff

# Failure details as the runner gave them for three planted bugs (RunResult.details[test_id])
P01 = {"message": "assert 0.0 == 0.5\n +  where 0.0 = calculate_fine(1)",
       "traceback": ["def test_fine_one_day_late():",
                     ">       assert calculate_fine(1) == 0.5",
                     "E       assert 0.0 == 0.5",
                     "E        +  where 0.0 = calculate_fine(1)",
                     "",
                     "tests/test_fines.py:9: AssertionError"]}
P03 = {"message": "AttributeError: 'NoneType' object has no attribute 'title'",
       "traceback": ["catalogue = <library.books.Catalogue object at 0x7f00>",
                     "",
                     "    def test_title_of_missing_book(catalogue):",
                     '>       assert catalogue.title_of("999") == "Unknown book"',
                     "",
                     "tests/test_books.py:20: ",
                     "_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _",
                     "",
                     "self = <library.books.Catalogue object at 0x7f00>, isbn = '999'",
                     "",
                     "    def title_of(self, isbn: str) -> str:",
                     ">       return self.find(isbn).title",
                     "E       AttributeError: 'NoneType' object has no attribute 'title'",
                     "",
                     "library/books.py:30: AttributeError"]}
P08 = {"message": "ValueError: Aisyah cannot borrow more books",
       "traceback": ["    def test_member_can_borrow_five_books(member):",
                     "        for n in range(5):",
                     '>           borrow(member, Book(str(n), f"Book {n}", "Author"), TODAY)',
                     "",
                     "tests/test_loans.py:26: ",
                     "_ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _ _",
                     '>           raise ValueError(f"{member.name} cannot borrow more books")',
                     "E           ValueError: Aisyah cannot borrow more books",
                     "",
                     "library/loans.py:25: ValueError"]}


@pytest.fixture(scope="module")
def planted(tmp_path_factory):
    repo = tmp_path_factory.mktemp("planted") / "library-app"
    answers = {a["id"]: a for a in build.build(repo)}
    return str(repo), answers


def bundle_for(planted, case_id, failure):
    repo, answers = planted
    return build_context(repo, answers[case_id]["culprit"], answers[case_id]["test_id"], failure)


# --------------------------------------------------------------------------- planted bugs

def test_condition_changed_bundle(planted):
    b = bundle_for(planted, "P01", P01)
    assert list(b.parts) == ["failure", "call_path", "diff", "functions", "test"]
    assert b.parts["failure"] == ("tests/test_fines.py::test_fine_one_day_late\n"
                                  "AssertionError: assert 0.0 == 0.5\n +  where 0.0 = calculate_fine(1)")
    assert b.parts["call_path"] == "tests/test_fines.py:9 in test_fine_one_day_late\n" \
                                   "    assert calculate_fine(1) == 0.5"
    assert "-    if days_late > 0:\n+    if days_late > 1:" in b.parts["diff"]
    functions = b.parts["functions"]
    assert "# library/fines.py: calculate_fine, before\ndef calculate_fine(" in functions
    assert "# library/fines.py: calculate_fine, after\ndef calculate_fine(" in functions
    assert b.parts["test"].startswith("# tests/test_fines.py\ndef test_fine_one_day_late():")
    assert rules.classify(b) == "condition_changed"
    assert b.dropped == [] and 0 < b.tokens <= settings.num_ctx * 0.7
    assert {"calculate_fine", "test_fine_one_day_late", "library/fines.py", "fines.py"} <= b.names


def test_call_path_goes_into_the_students_code_and_fixtures_come_from_conftest(planted):
    b = bundle_for(planted, "P03", P03)
    assert b.parts["call_path"].splitlines() == [
        "tests/test_books.py:20 in test_title_of_missing_book",
        '    assert catalogue.title_of("999") == "Unknown book"',
        "library/books.py:30 in title_of",
        "    return self.find(isbn).title",
    ]
    assert "# library/books.py: Catalogue.title_of, before\ndef title_of(self" in b.parts["functions"]
    assert "# Fixture used by the test, from tests/conftest.py\n@pytest.fixture\ndef catalogue():" in b.parts["test"]
    assert {"Catalogue", "title_of", "find", "catalogue"} <= b.names
    assert rules.classify(b) == "none_check_removed"


def test_settings_change_has_no_functions_part(planted):
    b = bundle_for(planted, "P08", P08)
    assert list(b.parts) == ["failure", "call_path", "diff", "test"]
    assert '-  "max_loans": 5,\n+  "max_loans": 3,' in b.parts["diff"]
    assert "library/loans.py:25 in borrow" in b.parts["call_path"]
    assert rules.classify(b) == "dependency_config"


def test_every_planted_bug_fits_and_keeps_the_rule_answer(planted):
    repo, answers = planted
    for a in answers.values():
        if a["culprit"]:
            b = build_context(repo, a["culprit"], a["test_id"], {})
            assert b.tokens <= settings.num_ctx * 0.7 and b.dropped == []
            assert {"diff", "test"} <= set(b.parts), a["id"]
            # P09 has no rule, so the AI decides ("other"); every other rule answer must be right
            assert rules.classify(b) == (a["bug_type"] if a["id"] != "P09" else "unknown"), a["id"]


# --------------------------------------------------------------------------- small repositories

def make_repo(path, *commits: dict[str, str | bytes]) -> list[str]:
    """A git repository with one commit per dict of {file: content}. Returns the commit SHAs."""
    def git(*args):
        return subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.com", *args],
                              cwd=path, capture_output=True, text=True, check=True).stdout.strip()
    path.mkdir(exist_ok=True)
    git("init", "-q")
    shas = []
    for files in commits:
        for name, content in files.items():
            (path / name).parent.mkdir(parents=True, exist_ok=True)
            if isinstance(content, bytes):
                (path / name).write_bytes(content)
            else:
                (path / name).write_text(content, encoding="utf-8", newline="\n")
        git("add", "-A")
        git("commit", "-q", "-m", f"commit {len(shas) + 1}")
        shas.append(git("rev-parse", "HEAD"))
    return shas


TEST_FILE = '''import pytest
from shop import total


@pytest.fixture
def prices(tax):
    return [1, 2]


class TestTotal:
    @pytest.mark.parametrize("n", [1, 2])
    def test_total(self, prices, n):
        assert total(prices) == 3
'''
CONFTEST = '''import pytest


@pytest.fixture
def tax():
    return 0


@pytest.fixture
def prices():
    return ["never used: the test file's own fixture wins"]
'''


def test_lock_and_binary_files_and_formatting_only_changes_are_left_out(tmp_path):
    gap = "".join(f"STEP_{n} = {n}\n" for n in range(10))  # far apart, so git makes two hunks
    old = f"def total(xs):\n    return sum(xs)\n\n\n{gap}def count(xs):\n    return len(xs)\n"
    new = f"def total(xs):\n    return sum(xs) + 1\n\n\n{gap}def count( xs ):\n    return len(xs)\n"
    shas = make_repo(tmp_path, {"shop.py": old, "poetry.lock": "a", "logo.png": b"\x89PNG\x00\x01"},
                     {"shop.py": new, "poetry.lock": "b", "logo.png": b"\x89PNG\x00\x02"})
    b = build_context(str(tmp_path), shas[1], "test_shop.py::test_total", {})
    assert "poetry.lock" not in b.parts["diff"] and "logo.png" not in b.parts["diff"]
    assert "+    return sum(xs) + 1" in b.parts["diff"]
    assert "count" not in b.parts["diff"] and "count" not in b.parts["functions"]  # only spaces changed there


def test_test_in_a_class_with_parameters_and_its_fixtures(tmp_path):
    shas = make_repo(tmp_path, {"shop.py": "def total(xs):\n    return sum(xs)\n"},
                     {"shop.py": "def total(xs):\n    return max(xs)\n", "tests/test_shop.py": TEST_FILE,
                      "tests/conftest.py": CONFTEST})
    b = build_context(str(tmp_path), shas[1], "tests/test_shop.py::TestTotal::test_total[2]", {})
    test = b.parts["test"]
    assert test.startswith('# tests/test_shop.py\n@pytest.mark.parametrize("n", [1, 2])\ndef test_total(self')
    assert "# Fixture used by the test, from tests/test_shop.py\n@pytest.fixture\ndef prices(tax):" in test
    assert "# Fixture used by the test, from tests/conftest.py\n@pytest.fixture\ndef tax():" in test
    assert "never used" not in test
    assert "def total(xs):\n    return sum(xs)" in b.parts["functions"]  # the test file itself is not a "function"
    assert "TestTotal" not in b.parts["functions"]


def test_first_commit_new_and_removed_functions(tmp_path):
    shas = make_repo(tmp_path, {"shop.py": "def old_total(xs):\n    return sum(xs)\n"},
                     {"shop.py": "def total(xs):\n    return sum(xs)\n"})
    first = build_context(str(tmp_path), shas[0], "test_shop.py::test_total", {})
    assert "# shop.py: old_total, after (new in the guilty commit)" in first.parts["functions"]
    second = build_context(str(tmp_path), shas[1], "test_shop.py::test_total", {})
    assert "# shop.py: old_total, before (removed by the guilty commit)" in second.parts["functions"]
    assert "# shop.py: total, after (new in the guilty commit)" in second.parts["functions"]


def test_student_code_with_a_syntax_error_does_not_stop_the_step(tmp_path):
    shas = make_repo(tmp_path, {"shop.py": "def total(xs):\n    return sum(xs)\n"},
                     {"shop.py": "def total(xs)\n    return sum(xs)\n"})
    b = build_context(str(tmp_path), shas[1], "test_shop.py::test_total", {"message": "SyntaxError"})
    assert "-def total(xs):" in b.parts["diff"]
    assert "# shop.py: total, before (the guilty commit has a syntax error in this file)" in b.parts["functions"]


def test_frames_outside_the_repository_are_left_out(tmp_path):
    shas = make_repo(tmp_path, {"shop.py": "def total(xs):\n    return sum(xs)\n"})
    traceback = [">   total(1)", "shop.py:2: ", ">   raise TypeError", "/usr/lib/python3.11/abc.py:9: TypeError"]
    b = build_context(str(tmp_path), shas[0], "test_shop.py::test_total", {"message": "bad", "traceback": traceback})
    assert b.parts["call_path"] == "shop.py:2 in total\n    total(1)"
    assert b.parts["failure"] == "test_shop.py::test_total\nTypeError: bad"


def test_long_error_message_is_shortened(tmp_path):
    shas = make_repo(tmp_path, {"shop.py": "x = 1\n"})
    b = build_context(str(tmp_path), shas[0], "t.py::t", {"message": "AssertionError: " + "x" * 5000})
    assert len(b.parts["failure"]) < context.MAX_MESSAGE + 50


# --------------------------------------------------------------------------- token budget

def long_function(changed_line: str) -> str:
    body = "".join(f"    step_{n} = {n}\n" for n in range(60))
    return f"def report(xs):\n{body}    {changed_line}\n{body}    return total\n"


@pytest.fixture()
def big_change(tmp_path):
    shas = make_repo(tmp_path, {"shop.py": long_function("total = sum(xs)"), "tests/test_shop.py": TEST_FILE,
                                "tests/conftest.py": CONFTEST},
                     {"shop.py": long_function("total = max(xs)")})
    return str(tmp_path), shas[1], "tests/test_shop.py::TestTotal::test_total", {"message": "assert 2 == 3"}


def test_too_big_drops_the_before_functions_first(big_change, monkeypatch):
    full = build_context(*big_change)
    monkeypatch.setattr(settings, "num_ctx", int((full.tokens - 1) / context.BUDGET_SHARE))
    smaller = build_context(*big_change)
    assert smaller.dropped == ["functions before"]
    assert "before" not in smaller.parts["functions"] and smaller.tokens <= settings.num_ctx * context.BUDGET_SHARE


def test_far_too_big_drops_in_order_but_keeps_the_failure_and_the_test(big_change, monkeypatch):
    monkeypatch.setattr(settings, "num_ctx", 10)
    b = build_context(*big_change)
    assert b.dropped == ["functions before", "fixtures", "long functions trimmed", "functions", "diff cut"]
    assert b.parts["failure"].endswith("assert 2 == 3") and "def test_total" in b.parts["test"]
    assert "Fixture" not in b.parts["test"] and "functions" not in b.parts


def test_trimmed_function_keeps_the_lines_near_the_change(big_change):
    repo, sha, *_ = big_change
    after = context.Snapshot(repo, sha)
    first, last = after.functions("shop.py")["report"]
    changed = {62}  # "total = max(xs)" is line 62: def line + 60 steps + 1
    assert after.source("shop.py", first, last, changed) == after.source("shop.py", first, last)  # no trim asked
    trimmed = after.source("shop.py", first, last, changed, trim=True)
    assert trimmed.startswith("def report(xs):\n    ...\n    step_55 = 55\n")
    assert "total = max(xs)" in trimmed and "step_10 = 10" not in trimmed
    assert trimmed.endswith("step_4 = 4\n    ...")
    assert len(trimmed.splitlines()) == 1 + 1 + 11 + 1


# --------------------------------------------------------------------------- reading a diff

def test_read_diff_line_numbers():
    diff = """diff --git a/shop.py b/shop.py
--- a/shop.py
+++ b/shop.py
@@ -10,4 +10,5 @@ def total(xs):
 a = 1
-b = 2
+b = 3
+c = 4
 d = 5
"""
    (only,) = read_diff(diff)
    assert only.path == "shop.py" and only.old_lines == {11} and only.new_lines == {11, 12}


def test_read_diff_keeps_a_deleted_file():
    diff = "diff --git a/old.py b/old.py\ndeleted file mode 100644\n--- a/old.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-x = 1\n"
    (only,) = read_diff(diff)
    assert only.path == "old.py" and only.old_lines == {1}
