"""Builds the planted-bug project (library-app) as a real git repository.

Run from the project folder:
    python -m planted.build              build ../library-app (next to this project)
    python -m planted.build --check      build, then run the tests at every commit to prove each answer
    python -m planted.build --out PATH   build somewhere else

It also writes the answer sheet: planted/answers.json (for scoring scripts) and docs/PLANTED_BUGS.md
(for people). The same input always gives the same commit SHAs, because names, emails and dates are fixed.
"""
import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from planted.bugs import CASES, FIRST_COMMIT

HERE = Path(__file__).resolve().parent
ANSWERS = HERE / "answers.json"
SHEET = HERE.parent / "docs" / "PLANTED_BUGS.md"
DEFAULT_OUT = HERE.parent.parent / "library-app"
START = datetime(2026, 11, 9, 9, 0, tzinfo=timezone(timedelta(hours=8)))  # date of the first commit
STEP = timedelta(hours=3, minutes=17)                                     # time between commits


def git(repo: Path, *args: str, env: dict | None = None) -> str:
    result = subprocess.run(["git", *args], cwd=repo, env=env, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def apply(repo: Path, change: tuple) -> None:
    kind, name = change[0], change[1]
    path = repo / name
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    if kind == "write":
        text = change[2]
    elif kind == "append":
        text += change[2]
    elif kind == "edit":
        old, new = change[2], change[3]
        if text.count(old) != 1:
            raise ValueError(f"{name}: the text to replace must appear exactly once: {old!r}")
        text = text.replace(old, new)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))  # always "\n" line endings, so the SHAs match on every laptop


class Builder:
    def __init__(self, repo: Path):
        self.repo = repo
        self.count = 0

    def commit(self, c: dict) -> str:
        """Makes one commit and returns its SHA."""
        for change in c["changes"] + c.get("extra", []):
            apply(self.repo, change)
        name, email = c["author"]
        when = (START + self.count * STEP).isoformat()
        env = {**os.environ, "GIT_AUTHOR_NAME": name, "GIT_AUTHOR_EMAIL": email, "GIT_AUTHOR_DATE": when,
               "GIT_COMMITTER_NAME": name, "GIT_COMMITTER_EMAIL": email, "GIT_COMMITTER_DATE": when}
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "-m", c["message"], env=env)
        self.count += 1
        return git(self.repo, "rev-parse", "HEAD")


def build(out: Path) -> list[dict]:
    """Creates the repository at `out` and returns the answers, one per case."""
    if out.exists():
        raise SystemExit(f"{out} already exists. Delete it first or choose another folder with --out.")
    out.mkdir(parents=True)
    git(out, "init", "-q", "-b", "main")
    git(out, "config", "core.autocrlf", "false")
    b = Builder(out)
    head = b.commit(FIRST_COMMIT)
    answers = []
    for case in CASES:
        culprit = fix = None
        skip = []
        if case["triage"] == "REAL":
            good = head
            for c in case["before"]:
                head = b.commit(c)
            culprit = head = b.commit(case["bug"])
        else:
            good = head = b.commit(case["setup"])
        for c in case["after"]:
            head = b.commit(c)
            if c["breaks_build"]:
                skip.append(head)
        bad = head
        if case.get("fix"):
            fix = head = b.commit(case["fix"])
        answers.append({
            "id": case["id"], "triage": case["triage"], "test_id": case["test_id"],
            "bug_type": case["bug_type"], "suspect_function": case["suspect_function"],
            "culprit": culprit, "author_email": case["bug"]["author"][1] if culprit else None,
            "good": good, "bad": bad, "fix": fix, "skip": skip, "about": case["about"],
        })
    return answers


def write_answers(answers: list[dict]) -> None:
    ANSWERS.write_text(json.dumps(answers, indent=2) + "\n", encoding="utf-8")
    lines = [
        "# Planted bugs: answer sheet",
        "",
        "Made by `python -m planted.build` from `planted/bugs.py`. Do not edit by hand: change bugs.py and build again.",
        "The repository is library-app. SHAs are the first 7 characters; the full ones are in `planted/answers.json`.",
        "Skip = a commit in the range that cannot be installed, so the bisector must skip it (exit code 125).",
        "",
        "| Case | Expected | Failing test | Bug type | Guilty commit | Author | Good | Bad | What changed |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for a in answers:
        short = lambda sha: sha[:7] if sha else "none"  # noqa: E731
        skip = f" (skip {', '.join(short(s) for s in a['skip'])})" if a["skip"] else ""
        lines.append(f"| {a['id']} | {a['triage']} | `{a['test_id']}` | {a['bug_type'] or 'none'} | "
                     f"{short(a['culprit'])} | {a['author_email'] or 'nobody'} | {short(a['good'])} | "
                     f"{short(a['bad'])}{skip} | {a['about']} |")
    SHEET.write_text("\n".join(lines) + "\n", encoding="utf-8")


def passes(repo: Path, sha: str, test_id: str | None = None) -> bool:
    """Checks out `sha` and runs one test (or all tests). True if it passes."""
    git(repo, "checkout", "-q", "--detach", sha)
    env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}  # no stale .pyc files between checkouts
    command = [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"] + ([test_id] if test_id else [])
    return subprocess.run(command, cwd=repo, env=env, capture_output=True).returncode == 0


def check(repo: Path, answers: list[dict]) -> bool:
    """Runs the tests at every commit of every case and compares with the answers."""
    all_ok = passes(repo, git(repo, "rev-list", "--max-parents=0", "HEAD"))
    print("First commit: all tests pass" if all_ok else "First commit: some tests FAIL")
    for a in answers:
        problems = []
        if a["triage"] == "REAL":
            commits = [a["good"]] + git(repo, "rev-list", "--reverse", f"{a['good']}..{a['bad']}").split()
            broken_from = commits.index(a["culprit"])
            for i, sha in enumerate(commits):
                if passes(repo, sha, a["test_id"]) != (i < broken_from):
                    problems.append(f"{sha[:7]} should {'pass' if i < broken_from else 'fail'}")
            if not passes(repo, a["fix"]):
                problems.append("not every test passes after the fix")
            detail = f"{len(commits)} commits checked"
        elif a["triage"] == "FLAKY":
            results = [passes(repo, a["bad"], a["test_id"]) for _ in range(12)]
            if all(results) or not any(results):
                problems.append("12 runs gave the same result")
            detail = f"{results.count(True)} of 12 runs passed"
        else:
            if passes(repo, a["good"], a["test_id"]) or passes(repo, a["bad"], a["test_id"]):
                problems.append("the test should fail on the good and the bad commit today")
            detail = "fails on good and bad today"
        print(f"{a['id']} {a['triage']:9} {'ok' if not problems else 'PROBLEM'}  {detail}  {'; '.join(problems)}")
        all_ok = all_ok and not problems
    git(repo, "checkout", "-q", "main")
    return all_ok


def main() -> None:
    parser = argparse.ArgumentParser(description="Build the planted-bug project library-app.")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="folder to create (must not exist)")
    parser.add_argument("--check", action="store_true", help="run the tests at every commit to prove the answers")
    args = parser.parse_args()
    answers = build(args.out.resolve())
    write_answers(answers)
    print(f"Built {args.out.resolve()} with {len(answers)} cases. Answers: {ANSWERS} and {SHEET}")
    if args.check and not check(args.out.resolve(), answers):
        sys.exit(1)


if __name__ == "__main__":
    main()
