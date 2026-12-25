"""Times are kept in UTC but shown, filtered and counted in Malaysia time (UTC+8)."""
from datetime import date, datetime, timezone

import pytest
from fastapi.testclient import TestClient

from regtrace.config import settings
from regtrace.models import RegressionCase
from regtrace.web import dashboard, local_time

LATE_EVENING_UTC = datetime(2026, 12, 8, 17, 30, tzinfo=timezone.utc)  # 1:30 am on 9 Dec in Malaysia


def test_a_utc_time_is_shown_8_hours_later():
    assert local_time.show(LATE_EVENING_UTC) == "09 Dec 2026 01:30"
    assert local_time.show(LATE_EVENING_UTC, "%H:%M") == "01:30"


def test_times_without_a_zone_from_sqlite_count_as_utc():
    assert local_time.show(datetime(2026, 12, 8, 2, 0)) == "08 Dec 2026 10:00"


def test_no_time_shows_nothing():
    assert local_time.show(None) == "" and local_time.local(None) is None


def test_a_malaysian_day_starts_at_4_pm_utc_the_day_before():
    assert local_time.day_starts(date(2026, 12, 9)) == datetime(2026, 12, 8, 16, 0, tzinfo=timezone.utc)


def test_today_is_the_malaysian_date():
    assert local_time.today() == datetime.now(local_time.MALAYSIA).date()


def test_dashboard_weeks_use_malaysian_days():
    """Sunday 6 Dec 17:00 UTC is already Monday 7 Dec in Malaysia, so it counts in the week of 7 Dec."""
    case = RegressionCase(opened_at=datetime(2026, 12, 6, 17, 0, tzinfo=timezone.utc), test_ids=[])
    assert dashboard.weekly_counts([case], date(2026, 12, 9), weeks=2) == [("30 Nov", 0), ("7 Dec", 1)]


# --------------------------------------------------------------------------- the pages

@pytest.fixture()
def client(db, monkeypatch):
    """The sample data, with ali's case 1 opened at 17:30 UTC on 8 Dec (1:30 am on 9 Dec in Malaysia)."""
    from regtrace.db import get_db
    from regtrace.seed import seed
    from regtrace.web.app import app

    seed(db)
    db.get(RegressionCase, 1).opened_at = LATE_EVENING_UTC
    db.commit()
    monkeypatch.setattr(settings, "dev_login", True)
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as c:
        c.post("/dev/login", data={"login": "ali"})
        yield c
    app.dependency_overrides.clear()


def test_case_detail_and_cases_show_malaysia_time(client):
    assert "09 Dec 2026 01:30" in client.get("/cases/1").text
    assert "09 Dec 01:30" in client.get("/cases").text


def test_date_filter_uses_malaysian_days(client):
    def case_ids(**filters) -> set[str]:
        page = client.get("/cases", params=filters).text
        return {n for n in ("1", "2", "3") if f"location.href='/cases/{n}'" in page}

    assert "1" in case_ids(date_from="2026-12-09", date_to="2026-12-09")
    assert "1" not in case_ids(date_from="2026-12-08", date_to="2026-12-08")
