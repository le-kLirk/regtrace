"""The numbers on the Dashboard screen. Plain Python, so they can be tested without a browser.

My errors:   cases where the signed-in user wrote the guilty commit. Only that user sees them.
Team errors: every real case of the team's repository: bug types, the test files that fail most often,
             cases per week and the average time to fix.

A "real" case is one that triage confirmed (or that went past triage). FLAKY and ENV_DRIFT cases are not
anybody's error, and ERROR cases stopped before we knew, so they are left out of the numbers.
"""
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, timedelta

from regtrace.models import RegressionCase
from regtrace.states import CaseState
from regtrace.web.local_time import as_utc, local

NOT_ERRORS = {CaseState.DETECTED, CaseState.TRIAGING, CaseState.FLAKY, CaseState.ENV_DRIFT, CaseState.ERROR}
CLOSED = {CaseState.FIXED, CaseState.TEST_REMOVED}
WEEKS = 8      # how many weeks the "per week" charts show
TOP_FILES = 5  # how many test files the "fail most often" list shows


@dataclass
class Numbers:
    """Everything one half of the Dashboard shows."""
    total: int = 0
    still_open: int = 0
    fixed: int = 0
    bug_types: list[tuple[str, int]] = field(default_factory=list)   # most common first
    per_week: list[tuple[str, int]] = field(default_factory=list)    # oldest week first, e.g. ("1 Dec", 3)
    test_files: list[tuple[str, int]] = field(default_factory=list)  # most failing first
    average_fix: str = "no fixed cases yet"


def real_cases(cases: list[RegressionCase]) -> list[RegressionCase]:
    return [c for c in cases if c.state not in NOT_ERRORS]


def bug_type_counts(cases: list[RegressionCase]) -> list[tuple[str, int]]:
    counts = Counter(c.bug_type for c in cases if c.bug_type)
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))


def test_file_counts(cases: list[RegressionCase], top: int = TOP_FILES) -> list[tuple[str, int]]:
    """Each case counts once per test file, even when several tests in that file fail."""
    counts = Counter(file for c in cases for file in {t.split("::")[0] for t in c.test_ids})
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:top]


def week_start(day: date) -> date:
    return day - timedelta(days=day.weekday())  # Monday


def weekly_counts(cases: list[RegressionCase], today: date, weeks: int = WEEKS) -> list[tuple[str, int]]:
    """Cases opened in each of the last `weeks` weeks (Monday to Sunday), oldest first."""
    this_week = week_start(today)
    starts = [this_week - timedelta(weeks=n) for n in range(weeks - 1, -1, -1)]
    counts = Counter(week_start(local(c.opened_at).date()) for c in cases if c.opened_at)  # Malaysian days
    return [(f"{start.day} {start.strftime('%b')}", counts.get(start, 0)) for start in starts]


def average_fix_time(cases: list[RegressionCase]) -> timedelta | None:
    """From the case being opened to the push where the test passed again. Only FIXED cases count."""
    times = [as_utc(c.fixed_at) - as_utc(c.opened_at) for c in cases
             if c.state == CaseState.FIXED and c.fixed_at and c.opened_at]
    return sum(times, timedelta()) / len(times) if times else None


def readable(span: timedelta | None) -> str:
    """e.g. "45 min", "3 h 20 min", "2.5 days"."""
    if span is None:
        return "no fixed cases yet"
    minutes = int(span.total_seconds() // 60)
    if minutes < 60:
        return f"{max(minutes, 1)} min"
    if minutes < 48 * 60:
        hours, rest = divmod(minutes, 60)
        return f"{hours} h {rest} min" if rest else f"{hours} h"
    return f"{span.total_seconds() / 86400:.1f} days"


def numbers(cases: list[RegressionCase], today: date) -> Numbers:
    """The Dashboard numbers for a list of cases (all of the team's, or only the user's own)."""
    real = real_cases(cases)
    return Numbers(
        total=len(real),
        still_open=sum(1 for c in real if c.state not in CLOSED),
        fixed=sum(1 for c in real if c.state == CaseState.FIXED),
        bug_types=bug_type_counts(real),
        per_week=weekly_counts(real, today),
        test_files=test_file_counts(real),
        average_fix=readable(average_fix_time(real)),
    )
