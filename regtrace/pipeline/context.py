"""Step 4: Context Builder.

Collects the evidence the AI needs, using normal code only (no AI), so the small model gets an exact
map instead of the whole repository. The bundle has five parts:

  failure    the failing test ID and its error message (from the runner's report)
  call_path  the traceback frames from the test down to the failing line, each with its line of code
  diff       the diff of the guilty commit, without lock files, binary files and formatting-only hunks
  functions  the full source of every function the diff touched, before and after (Python ast)
  test       the failing test function and the fixtures it uses (Python ast)

Files are read straight from git (`git show <commit>:<file>`), so the working folder is never touched.

Token budget: the system prompt plus the evidence must stay under 70% of num_ctx, because Ollama
silently cuts a prompt that is too long. If it is too big, parts are removed in this order and listed
in Bundle.dropped: the "before" functions, the fixtures, the middle of long functions, all functions,
and last of all the end of the diff and of the call path. The failure and the test are always kept.
"""
import ast
import keyword
import math
import re
import subprocess
import textwrap
from dataclasses import dataclass

from regtrace.config import settings
from regtrace.pipeline import explainer
from regtrace.pipeline.rules import is_test_file
from regtrace.pipeline.types import Bundle

BUDGET_SHARE = 0.7      # total prompt <= 70% of num_ctx
CHARS_PER_TOKEN = 3     # a safe guess for code (the real figure is about 3.5); guessing high is the safe side
MAX_MESSAGE = 800       # characters of the error message kept (pytest can print very long values)
MAX_FIXTURES = 5
LONG_FUNCTION = 40      # lines; when the bundle is too big, longer functions keep only the lines near a change
KEEP_AROUND = 5         # lines kept above and below each changed line in a trimmed function

LOCK_FILE = re.compile(r"(^|/)(package-lock\.json|[^/]+\.lock)$")
LOCATION = re.compile(r"^(?P<path>[^\s:][^:]*\.py):(?P<line>\d+):(?: (?P<error>[\w.]+))?\s*$")
HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")
DEFINED = re.compile(r"\b(?:def|class)\s+([A-Za-z_]\w*)")
CALLED = re.compile(r"\b([A-Za-z_]\w*)\s*\(")


# --------------------------------------------------------------------------- reading files from git

def git(repo_path: str, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=repo_path, capture_output=True, check=True)
    return result.stdout.decode("utf-8", errors="replace")


def first_parent(repo_path: str, sha: str) -> str | None:
    """The commit before `sha`, or None for the very first commit of the repository."""
    shas = git(repo_path, "rev-list", "--parents", "-n", "1", sha).split()
    return shas[1] if len(shas) > 1 else None


def span(node: ast.AST) -> tuple[int, int]:
    """First and last line of a function, decorators included."""
    first = min([node.lineno] + [d.lineno for d in node.decorator_list])
    return first, node.end_lineno


def is_function(node: ast.AST) -> bool:
    return isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))


class Snapshot:
    """The files of one commit. Each file is read and parsed at most once."""

    def __init__(self, repo_path: str, sha: str | None):
        self.repo_path, self.sha = repo_path, sha
        self.files = set(git(repo_path, "ls-tree", "-r", "--name-only", sha).splitlines()) if sha else set()
        self._text, self._tree = {}, {}

    def read(self, path: str) -> str:
        if path not in self.files:
            return ""
        if path not in self._text:
            self._text[path] = git(self.repo_path, "show", f"{self.sha}:{path}")
        return self._text[path]

    def tree(self, path: str) -> ast.Module | None:
        """The parsed file, or None if it is not Python or has a syntax error."""
        if path not in self._tree:
            try:
                self._tree[path] = ast.parse(self.read(path)) if path.endswith(".py") else None
            except (SyntaxError, ValueError):
                self._tree[path] = None
        return self._tree[path]

    def functions(self, path: str) -> dict[str, tuple[int, int]]:
        """{"calculate_fine": (first, last), "Catalogue.title_of": (first, last)}: functions and methods."""
        tree, found = self.tree(path), {}
        for node in tree.body if tree else []:
            if is_function(node):
                found[node.name] = span(node)
            elif isinstance(node, ast.ClassDef):
                for item in node.body:
                    if is_function(item):
                        found[f"{node.name}.{item.name}"] = span(item)
        return found

    def function_at(self, path: str, line: int) -> str:
        """Name of the innermost function that contains `line`."""
        tree, best = self.tree(path), None
        for node in ast.walk(tree) if tree else []:
            if is_function(node) and node.lineno <= line <= node.end_lineno:
                if best is None or node.lineno > best.lineno:
                    best = node
        return best.name if best else "<module>"

    def source(self, path: str, first: int, last: int, changed: set[int] = frozenset(), trim: bool = False) -> str:
        """Lines first..last, dedented. With trim, a long function keeps only its first line and the
        lines near a change; each gap becomes "..."."""
        numbers = range(first, last + 1)
        if trim and len(numbers) > LONG_FUNCTION and changed & set(numbers):
            near = {n for c in changed for n in range(c - KEEP_AROUND, c + KEEP_AROUND + 1)}
            numbers = [n for n in numbers if n == first or n in near]
        lines, out, previous = self.read(path).splitlines(), [], first - 1
        for n in numbers:
            if n > previous + 1:
                out.append(" " * (len(lines[n - 1]) - len(lines[n - 1].lstrip())) + "...")
            out.append(lines[n - 1] if n <= len(lines) else "")
            previous = n
        if previous < last:  # the end of the function was left out too
            out.append(" " * (len(out[-1]) - len(out[-1].lstrip())) + "...")
        return textwrap.dedent("\n".join(out))


# --------------------------------------------------------------------------- 1. failure and 6. call path

def failure_text(test_id: str, failure: dict) -> str:
    """The test ID and the error, e.g. "AssertionError: assert 0.0 == 0.5"."""
    message = (failure.get("message") or "").strip()
    errors = [m["error"] for m in map(LOCATION.match, failure.get("traceback") or []) if m and m["error"]]
    if errors and not message.startswith(errors[-1]):
        message = f"{errors[-1]}: {message}"  # pytest leaves out "AssertionError" for a plain assert
    if len(message) > MAX_MESSAGE:
        message = message[:MAX_MESSAGE] + " ..."
    return f"{test_id}\n{message}".strip()


def call_path(after: Snapshot, traceback: list[str]) -> list[tuple[str, int, str, str]]:
    """(file, line, function, code) for each traceback frame in the student's own files.

    pytest prints each frame as some code, with ">" in front of the line that ran, then "file:line:".
    Frames in Python itself or in installed libraries are left out.
    """
    frames, code = [], ""
    for line in traceback:
        if line.startswith(">"):
            code = line[1:].strip()
        found = LOCATION.match(line)
        if found:
            path, number = found["path"], int(found["line"])
            if path in after.files:
                frames.append((path, number, after.function_at(path, number), code))
            code = ""
    return frames


def call_path_text(frames) -> str:
    return "\n".join(f"{path}:{line} in {name}" + (f"\n    {code}" if code else "")
                     for path, line, name, code in frames)


# --------------------------------------------------------------------------- 2. diff

@dataclass
class FileDiff:
    path: str
    text: str            # the file's diff with only the hunks we keep
    old_lines: set[int]  # changed line numbers in the parent commit
    new_lines: set[int]  # changed line numbers in the guilty commit


def formatting_only(removed: list[str], added: list[str]) -> bool:
    """True when the hunk only changes spaces or line breaks."""
    return "".join("".join(removed).split()) == "".join("".join(added).split())


def read_diff(diff: str) -> list[FileDiff]:
    """Splits a unified diff into files and hunks, and drops lock files, binary files and formatting-only hunks."""
    files = []
    for block in re.split(r"^(?=diff --git )", diff, flags=re.MULTILINE):
        lines = block.splitlines()
        header = lines[:next((i for i, line in enumerate(lines) if line.startswith("@@")), len(lines))]
        paths = [l[4:].strip().removeprefix("a/").removeprefix("b/") for l in header if l.startswith(("--- ", "+++ "))]
        paths = [p for p in paths if p != "/dev/null"]
        if not paths or any(l.startswith("Binary files") for l in header) or LOCK_FILE.search(paths[-1]):
            continue
        kept, old_lines, new_lines = [], set(), set()
        for hunk in re.split(r"^(?=@@ )", "\n".join(lines[len(header):]), flags=re.MULTILINE):
            hunk_lines = hunk.splitlines()
            start = HUNK.match(hunk_lines[0]) if hunk_lines else None
            if not start:
                continue
            old, new = int(start[1]), int(start[2])
            removed, added, old_here, new_here = [], [], set(), set()
            for line in hunk_lines[1:]:
                if line.startswith("-"):
                    removed.append(line[1:])
                    old_here.add(old)
                    old += 1
                elif line.startswith("+"):
                    added.append(line[1:])
                    new_here.add(new)
                    new += 1
                elif not line.startswith("\\"):  # "\ No newline at end of file"
                    old, new = old + 1, new + 1
            if not formatting_only(removed, added):
                kept.append(hunk.rstrip("\n"))
                old_lines |= old_here
                new_lines |= new_here
        if kept:
            files.append(FileDiff(paths[-1], "\n".join(header + kept), old_lines, new_lines))
    return files


# --------------------------------------------------------------------------- 3. changed functions

@dataclass
class ChangedFunction:
    diff: FileDiff
    name: str                           # e.g. "calculate_fine" or "Catalogue.title_of"
    before: tuple[int, int] | None      # lines in the parent, None if the function is new
    after: tuple[int, int] | None       # lines in the guilty commit, None if it was removed


def changed_functions(before: Snapshot, after: Snapshot, diffs: list[FileDiff]) -> list[ChangedFunction]:
    """Every function or method in the student's code (not the tests) that has a changed line."""
    found = []
    for d in diffs:
        if not d.path.endswith(".py") or is_test_file(d.path):
            continue
        old, new = before.functions(d.path), after.functions(d.path)
        touched = [name for name, (a, b) in old.items() if any(a <= n <= b for n in d.old_lines)]
        touched += [name for name, (a, b) in new.items() if any(a <= n <= b for n in d.new_lines)]
        for name in dict.fromkeys(touched):  # same order, no repeats
            found.append(ChangedFunction(d, name, old.get(name), new.get(name)))
    return found


def functions_text(items, before: Snapshot, after: Snapshot, with_before: bool, trim: bool) -> str:
    blocks = []
    for f in items:
        if with_before and f.before:
            if f.after:
                label = "before"
            elif after.tree(f.diff.path) is None and f.diff.path in after.files:
                label = "before (the guilty commit has a syntax error in this file)"
            else:
                label = "before (removed by the guilty commit)"
            blocks.append(f"# {f.diff.path}: {f.name}, {label}\n"
                          + before.source(f.diff.path, *f.before, f.diff.old_lines, trim))
        if f.after:
            label = "after" if f.before else "after (new in the guilty commit)"
            blocks.append(f"# {f.diff.path}: {f.name}, {label}\n"
                          + after.source(f.diff.path, *f.after, f.diff.new_lines, trim))
    return "\n\n".join(blocks)


# --------------------------------------------------------------------------- 4. test source and fixtures

def decorator_name(node: ast.AST) -> str:
    if isinstance(node, ast.Call):
        node = node.func
    return node.attr if isinstance(node, ast.Attribute) else getattr(node, "id", "")


def argument_names(node) -> list[str]:
    return [a.arg for a in node.args.args + node.args.kwonlyargs if a.arg not in ("self", "cls")]


def find_test(after: Snapshot, test_id: str):
    """The failing test's function node, e.g. for tests/test_x.py::TestLoans::test_late[3-1.5]."""
    path, *names = test_id.split("::")
    if not names:
        return None
    names[-1] = names[-1].split("[")[0]  # a parametrized test ID ends with its values in brackets
    tree = after.tree(path)
    body = tree.body if tree else []
    for class_name in names[:-1]:
        body = next((n.body for n in body if isinstance(n, ast.ClassDef) and n.name == class_name), [])
    return next((n for n in body if is_function(n) and n.name == names[-1]), None)


def find_fixtures(after: Snapshot, test_path: str, wanted: list[str]) -> list[tuple[str, str]]:
    """(file, source) of each fixture the test asks for, looked up like pytest does: the test file
    first, then conftest.py in its folder and each folder above. Fixtures used by fixtures are found too."""
    folders = test_path.split("/")[:-1]
    places = [test_path] + ["/".join(folders[:i] + ["conftest.py"]) for i in range(len(folders), -1, -1)]
    places = [p for p in places if p in after.files]
    found, seen, queue = [], set(), list(wanted)
    while queue and len(found) < MAX_FIXTURES:
        name = queue.pop(0)
        if name in seen:
            continue
        seen.add(name)
        for place in places:
            tree = after.tree(place)
            node = next((n for n in (tree.body if tree else []) if is_function(n) and n.name == name
                         and any(decorator_name(d) == "fixture" for d in n.decorator_list)), None)
            if node:
                found.append((place, after.source(place, *span(node))))
                queue += argument_names(node)
                break
    return found


def test_text(test_path: str, test_source: str, fixtures: list[tuple[str, str]]) -> str:
    text = f"# {test_path}\n{test_source}" if test_source else ""
    for place, source in fixtures:
        text += f"\n\n# Fixture used by the test, from {place}\n{source}"
    return text.strip()


# --------------------------------------------------------------------------- token budget and names

def tokens(text: str) -> int:
    return math.ceil(len(text) / CHARS_PER_TOKEN)


def prompt_tokens(parts: dict[str, str]) -> int:
    """The whole prompt: the system prompt plus the evidence as the Explainer will send it."""
    return tokens(explainer.system_prompt()) + tokens(explainer.user_message(Bundle(parts=parts), "unknown"))


def cut_to_fit(parts: dict[str, str], budget: int) -> None:
    """Last resort: cut the end of the diff, then of the call path, until the prompt fits.
    The failure and the test are never cut."""
    for part in ("diff", "call_path"):
        over = prompt_tokens(parts) - budget
        if over <= 0:
            return
        keep = max(0, len(parts[part]) - over * CHARS_PER_TOKEN - 60)
        parts[part] = parts[part][:keep] + "\n... (the rest was cut to fit)" if keep else ""


def names_in(parts: dict[str, str], files: set[str], functions: set[str]) -> set[str]:
    """Every function, class and file name in the evidence, for the Verifier."""
    text = "\n".join(parts.values())
    names = set(DEFINED.findall(text)) | set(CALLED.findall(text)) | functions
    for name in functions:
        names |= set(name.split("."))  # "Catalogue.title_of" also gives "Catalogue" and "title_of"
    names |= files | {path.rsplit("/", 1)[-1] for path in files}  # "library/fines.py" and "fines.py"
    return {n for n in names if n and n != "<module>" and not keyword.iskeyword(n)}


# --------------------------------------------------------------------------- the step itself

def build_context(repo_path: str, culprit_sha: str, test_id: str, failure: dict) -> Bundle:
    """`failure` is RunResult.details[test_id] from the runner: {"message": ..., "traceback": [...]}."""
    failure = failure or {}
    parent = first_parent(repo_path, culprit_sha)
    before, after = Snapshot(repo_path, parent), Snapshot(repo_path, culprit_sha)

    if parent:
        diff = git(repo_path, "diff", "--no-color", "--no-ext-diff", "-U3", parent, culprit_sha)
    else:  # the very first commit has nothing before it to compare with
        diff = git(repo_path, "show", "--format=", "--no-color", "--no-ext-diff", "-U3", culprit_sha)
    diffs = read_diff(diff)
    functions = changed_functions(before, after, diffs)
    frames = call_path(after, failure.get("traceback") or [])
    test_path = test_id.split("::")[0]
    test_node = find_test(after, test_id)
    test_source = after.source(test_path, *span(test_node)) if test_node else ""
    fixtures = find_fixtures(after, test_path, argument_names(test_node)) if test_node else []

    def assemble(with_before=True, with_fixtures=True, trim=False, with_functions=True) -> dict[str, str]:
        return {
            "failure": failure_text(test_id, failure),
            "call_path": call_path_text(frames),
            "diff": "\n".join(d.text for d in diffs),
            "functions": functions_text(functions, before, after, with_before, trim) if with_functions else "",
            "test": test_text(test_path, test_source, fixtures if with_fixtures else []),
        }

    budget = int(settings.num_ctx * BUDGET_SHARE)
    steps = [("functions before", {"with_before": False}), ("fixtures", {"with_fixtures": False}),
             ("long functions trimmed", {"trim": True}), ("functions", {"with_functions": False})]
    options, dropped = {}, []
    parts = assemble()
    for label, change in steps:
        if prompt_tokens(parts) <= budget:
            break
        options.update(change)
        smaller = assemble(**options)
        if smaller != parts:  # only list what really changed
            dropped.append(label)
        parts = smaller
    if prompt_tokens(parts) > budget:
        cut_to_fit(parts, budget)
        dropped.append("diff cut")

    parts = {name: text for name, text in parts.items() if text}
    files = {d.path for d in diffs} | {path for path, *_ in frames} | {test_path}
    names = names_in(parts, files, {f.name for f in functions} | {name for _, _, name, _ in frames})
    return Bundle(parts=parts, tokens=prompt_tokens(parts), dropped=dropped, names=names)
