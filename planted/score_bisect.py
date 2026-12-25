"""Run triage and the bisector on every planted bug and record whether they got it right and how long it took.

Needs Docker. Run from the project folder:

    python -m planted.score_bisect                    uses ../library-app (made by python -m planted.build)
    python -m planted.score_bisect --repo PATH        another copy of library-app
    python -m planted.score_bisect --only P01 P11     some bugs only (nothing is written)
    python -m planted.score_bisect --report           rebuild docs/BISECT_RESULTS.md from the saved results

git bisect moves the checkout, so the script works on a temporary copy of the repository; the folder you
give is never changed. Writes planted/bisect_results.json (the raw scores) and docs/BISECT_RESULTS.md.
The steps are the worker's own: triage_each() with settings.flaky_reruns runs each side, then bisect() for real bugs.
"""
import argparse
import json
import subprocess
import tempfile
import time
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path

from regtrace.config import settings
from regtrace.pipeline import bisector, triage

HERE = Path(__file__).resolve().parent
ANSWERS = HERE / "answers.json"
RESULTS = HERE / "bisect_results.json"
REPORT = HERE.parent / "docs" / "BISECT_RESULTS.md"
DEFAULT_REPO = HERE.parent.parent / "library-app"


@dataclass
class Score:
    id: str
    expected_triage: str
    expected_culprit: str | None = None
    expected_author: str | None = None
    expected_skip: list[str] = field(default_factory=list)
    triage: str = ""
    triage_seconds: float = 0.0
    culprit: str | None = None
    author: str | None = None
    confirmed: bool = False
    skipped: list[str] = field(default_factory=list)
    bisect_seconds: float = 0.0

    @property
    def triage_right(self) -> bool:
        return self.triage == self.expected_triage

    @property
    def culprit_right(self) -> bool:
        """For flaky and environment bugs the right answer is "nobody": no bisect at all."""
        return self.culprit == self.expected_culprit

    @property
    def author_right(self) -> bool:
        return self.author == self.expected_author

    @property
    def all_right(self) -> bool:
        real = self.expected_triage == "REAL"
        return self.triage_right and self.culprit_right and self.author_right and (self.confirmed or not real)

    @property
    def seconds(self) -> float:
        return self.triage_seconds + self.bisect_seconds


def score_bug(repo: str, bug: dict) -> Score:
    """Triage the bug's test between its good and bad commit; if it is REAL, find the guilty commit."""
    score = Score(bug["id"], bug["triage"], bug["culprit"], bug["author_email"], list(bug["skip"]))
    started = time.monotonic()
    score.triage = triage.triage_each(repo, bug["good"], bug["bad"], [bug["test_id"]])[bug["test_id"]]
    score.triage_seconds = time.monotonic() - started
    if score.triage != "REAL":
        return score  # the worker closes the case here: nobody is blamed

    started = time.monotonic()
    result = bisector.bisect(repo, bug["good"], bug["bad"], bug["test_id"])
    score.bisect_seconds = time.monotonic() - started
    score.culprit, score.author = result.culprit, result.author_email
    score.confirmed, score.skipped = result.confirmed, list(result.skipped)
    return score


def yes(flag: bool) -> str:
    return "yes" if flag else "**no**"


def short(sha: str | None) -> str:
    return sha[:8] if sha else "none"


def report(scores: list[Score]) -> str:
    n = len(scores)
    real = [s for s in scores if s.expected_triage == "REAL"]

    def count(group, test) -> str:
        return f"{sum(1 for s in group if test(s))}/{len(group)}"

    slowest = max(scores, key=lambda s: s.seconds, default=None)
    lines = [
        "# Triage and bisect results on the planted bugs",
        "",
        f"Made by `python -m planted.score_bisect` on {date.today():%d %b %Y}. "
        f"Triage reruns each side {settings.flaky_reruns} times; the bisector confirms the guilty commit "
        f"{bisector.CONFIRM_RUNS} out of {bisector.CONFIRM_RUNS} times.",
        "The answers come from planted/answers.json (docs/PLANTED_BUGS.md). The tools never see that file.",
        "",
        "## Summary",
        "",
        "| Measure | Result |",
        "| --- | --- |",
        f"| Triage right (REAL, FLAKY or ENV_DRIFT) | {count(scores, lambda s: s.triage_right)} |",
        f"| Right guilty commit (real bugs) | {count(real, lambda s: s.culprit_right)} |",
        f"| Right author (real bugs) | {count(real, lambda s: s.author_right)} |",
        f"| Guilty commit confirmed 3/3 (real bugs) | {count(real, lambda s: s.confirmed)} |",
        f"| Nobody blamed for flaky and environment bugs | "
        f"{count([s for s in scores if s.expected_triage != 'REAL'], lambda s: s.culprit is None)} |",
        f"| Everything right | {count(scores, lambda s: s.all_right)} |",
        f"| Average time per bug (triage plus bisect) | {sum(s.seconds for s in scores) / max(n, 1):.0f} s |",
        f"| Slowest bug | {slowest.id if slowest else '-'}, {slowest.seconds if slowest else 0:.0f} s |",
        "",
        "## Each bug",
        "",
        "| Bug | Expected | Triage | Right | Guilty commit (expected) | Found | Right | Author right | Confirmed "
        "| Skipped | Triage s | Bisect s | Total s |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for s in scores:
        is_real = s.expected_triage == "REAL"
        skipped = ", ".join(short(sha) for sha in s.skipped) or "-"
        lines.append(
            f"| {s.id} | {s.expected_triage} | {s.triage} | {yes(s.triage_right)} | {short(s.expected_culprit)} "
            f"| {short(s.culprit)} | {yes(s.culprit_right)} | {yes(s.author_right) if is_real else '-'} "
            f"| {yes(s.confirmed) if is_real else '-'} | {skipped} | {s.triage_seconds:.0f} "
            f"| {s.bisect_seconds:.0f} | {s.seconds:.0f} |")
    must_skip = [s for s in scores if s.expected_skip]
    if must_skip:
        lines += ["", "## Commits that cannot be tested", ""]
        for s in must_skip:
            seen = [sha for sha in s.expected_skip if sha in s.skipped]
            lines.append(f"- {s.id}: commit {', '.join(short(sha) for sha in s.expected_skip)} cannot be installed. "
                         + ("The bisector met it, skipped it and still found the right commit."
                            if seen else "The bisector never had to test it, so it did not need to skip it."))
    return "\n".join(lines) + "\n"


def write_report(scores: list[Score]) -> None:
    REPORT.write_text(report(scores), encoding="utf-8")
    print(f"Written {REPORT.relative_to(HERE.parent)}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", type=Path, default=DEFAULT_REPO, help="the library-app folder (not changed)")
    parser.add_argument("--only", nargs="*", help="bug IDs to run; nothing is written")
    parser.add_argument("--report", action="store_true", help="only rebuild the report from planted/bisect_results.json")
    args = parser.parse_args()
    if args.report:
        write_report([Score(**row) for row in json.loads(RESULTS.read_text(encoding="utf-8"))])
        return

    bugs = json.loads(ANSWERS.read_text(encoding="utf-8"))
    if args.only:
        bugs = [b for b in bugs if b["id"] in args.only]
    scores = []
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:  # git files can be read-only on Windows
        copy = str(Path(folder) / "library-app")
        subprocess.run(["git", "clone", "--quiet", str(args.repo), copy], check=True)
        for bug in bugs:
            s = score_bug(copy, bug)
            scores.append(s)
            print(f"{s.id}: triage {s.triage} ({'right' if s.triage_right else 'WRONG'}), "
                  f"commit {short(s.culprit)} ({'right' if s.culprit_right else 'WRONG'}), "
                  f"confirmed {s.confirmed}, skipped {len(s.skipped)}, {s.seconds:.0f} s", flush=True)
    if not args.only:
        RESULTS.write_text(json.dumps([asdict(s) for s in scores], indent=2) + "\n", encoding="utf-8")
        write_report(scores)


if __name__ == "__main__":
    main()
