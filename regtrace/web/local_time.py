"""Times on the screens are Malaysia time.

The database keeps every time in UTC (the safe, normal way). Only the web pages change it to Malaysia time
when they show it, and the date filter and the Dashboard count days in Malaysia time too.
Malaysia is always UTC+8 (no summer time), so a fixed offset is enough and needs no time zone download.
"""
from datetime import date, datetime, time, timedelta, timezone

MALAYSIA = timezone(timedelta(hours=8), "MYT")


def as_utc(moment: datetime | None) -> datetime | None:
    """PostgreSQL gives times with a time zone and SQLite without; treat both as UTC."""
    if moment is None:
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def local(moment: datetime | None) -> datetime | None:
    """The same moment in Malaysia time."""
    return as_utc(moment).astimezone(MALAYSIA) if moment else None


def show(moment: datetime | None, pattern: str = "%d %b %Y %H:%M") -> str:
    """For the templates: {{ case.opened_at | local("%d %b %H:%M") }}. Empty text when there is no time."""
    return local(moment).strftime(pattern) if moment else ""


def today() -> date:
    """Today's date in Malaysia."""
    return datetime.now(MALAYSIA).date()


def day_starts(day: date) -> datetime:
    """The moment a Malaysian day starts, in UTC (midnight in Malaysia is 4 pm UTC the day before)."""
    return datetime.combine(day, time.min, MALAYSIA).astimezone(timezone.utc)
