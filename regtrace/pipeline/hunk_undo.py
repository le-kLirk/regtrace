"""Step 7b: prove the AI's answer by undoing the change ("hunk-undo").

The AI names the function it thinks broke the test. This checks that with the real tests, not with the AI:

  1. Take the guilty commit.
  2. Put back the old lines, but only inside that function. Everything else the commit changed stays.
  3. Run the failing test again in the sandbox.

If the test passes now, the AI pointed at the right place, and the evidence level becomes "verified".
No file or branch in the copy of the repository changes: the undone code is built with a temporary git index.
"""
import ast
import dataclasses
import difflib
import logging
import os
import subprocess
import tempfile

from regtrace.pipeline import runner
from regtrace.pipeline.types import Verdict
from regtrace.states import EvidenceLevel

log = logging.getLogger("regtrace.hunk_undo")

CHECK = "undo_fixes_test"  # the name of this check in Verdict.checks


def git(repo_path: str, *args: str, env: dict | None = None, send: bytes | None = None) -> bytes:
    return subprocess.run(["git", *args], cwd=repo_path, env=env, input=send, capture_output=True,
                          check=True, timeout=60).stdout


def function_lines(source: str, name: str) -> list[tuple[int, int]]:
    """(first line, last line) of every function called `name` in this Python file."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return []
    return [(min([d.lineno for d in node.decorator_list] + [node.lineno]), node.end_lineno)
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name]


def is_test_file(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return name.startswith("test_") or name.endswith("_test.py") or name == "conftest.py"


def undo_lines(old: list[bytes], new: list[bytes], functions: list[tuple[int, int]]) -> list[bytes] | None:
    """The new file with the old lines put back, but only for changes inside `functions`
    (line numbers in the new file). None if nothing inside them changed."""
    result, undone = [], False
    for kind, a, b, c, d in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        # old[a:b] became new[c:d]. When lines were only removed (c == d), look at the line just above.
        start, end = (c + 1, d) if d > c else (c, c)
        if kind != "equal" and any(start <= last and end >= first for first, last in functions):
            result += old[a:b]
            undone = True
        else:
            result += new[c:d]
    return result if undone else None


def files_with_function_undone(repo_path: str, culprit_sha: str, function: str) -> dict[str, bytes]:
    """{file: content}, with only what the commit changed inside that function taken back.
    Empty if the commit changed nothing there."""
    name = function.strip().removesuffix("()").rsplit(".", 1)[-1]  # "Catalogue.title_of" -> "title_of"
    before = f"{culprit_sha}^"  # for a merge commit this is the branch it was merged into
    changed = git(repo_path, "diff", "--name-only", "-z", "--no-renames", "--diff-filter=M",
                  before, culprit_sha, "--", "*.py").decode("utf-8").split("\0")
    files = {}
    for file in changed:
        if not file or is_test_file(file):
            continue
        new = git(repo_path, "show", f"{culprit_sha}:{file}")
        functions = function_lines(new.decode("utf-8", errors="replace"), name)
        if not functions:
            continue
        old = git(repo_path, "show", f"{before}:{file}")
        lines = undo_lines(old.splitlines(keepends=True), new.splitlines(keepends=True), functions)
        if lines is not None:
            files[file] = b"".join(lines)
    return files


def undone_code(repo_path: str, culprit_sha: str, files: dict[str, bytes]) -> str:
    """The guilty commit's code with those files swapped in, saved as a git tree (the runner can run a tree
    just like a commit)."""
    with tempfile.TemporaryDirectory() as folder:
        env = {**os.environ, "GIT_INDEX_FILE": os.path.join(folder, "index")}
        git(repo_path, "read-tree", culprit_sha, env=env)
        for file, content in files.items():
            blob = git(repo_path, "hash-object", "-w", "--stdin", send=content).decode().strip()
            git(repo_path, "update-index", "--cacheinfo", f"100644,{blob},{file}", env=env)
        return git(repo_path, "write-tree", env=env).decode().strip()


def undo_fixes_test(repo_path: str, culprit_sha: str, test_id: str, function: str) -> bool:
    """True when putting back the old lines of `function` makes the failing test pass."""
    files = files_with_function_undone(repo_path, culprit_sha, function)
    if not files:
        return False  # the commit did not change that function, so the AI pointed somewhere else
    result = runner.run_tests(repo_path, undone_code(repo_path, culprit_sha, files), [test_id], mode="verify")
    return result.status == "ok" and test_id in result.passed()


def prove(repo_path: str, culprit_sha: str, test_id: str, verdict: Verdict) -> Verdict:
    """Raise an "unverified" verdict to "verified" when undoing the change really fixes the test.
    A problem here (git or Docker) only means it stays unverified: it must never stop the case."""
    if verdict.level != EvidenceLevel.UNVERIFIED or verdict.explanation is None:
        return verdict  # the AI's answer was dropped, so there is nothing to prove
    try:
        fixed = undo_fixes_test(repo_path, culprit_sha, test_id, verdict.explanation.suspect_function)
    except Exception as exc:
        log.warning("could not check %s by undoing it: %s", culprit_sha[:8], exc)
        return verdict
    return dataclasses.replace(verdict, level=EvidenceLevel.VERIFIED if fixed else verdict.level,
                               checks={**verdict.checks, CHECK: fixed})
