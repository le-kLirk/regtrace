"""Dashboard: My errors only for the signed-in user, Team errors for the whole team."""
import re
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from regtrace.config import settings
from regtrace.models import RegressionCase
from regtrace.states import CaseState
from regtrace.web import dashboard

TODAY = date(2026, 12, 9)  # a Wednesday: its week starts on Monday 7 Dec
NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)


def case(state=CaseState.NOTIFIED, bug_type="off_by_one", tests=("tests/test_fines.py::test_a",),
         opened=NOW, fixed=None):
    return RegressionCase(state=state, bug_type=bug_type, test_ids=list(tests), opened_at=opened, fixed_at=fixed,
                          good_sha="g", bad_sha="b", repo_id=1)


# --------------------------------------------------------------------------- the numbers

def test_flaky_environment_and_unfinished_cases_are_nobodys_error():
    cases = [case(), case(CaseState.FIXED), case(CaseState.FLAKY), case(CaseState.ENV_DRIFT),
             case(CaseState.ERROR), case(CaseState.TRIAGING), case(CaseState.INCONCLUSIVE)]
    n = dashboard.numbers(cases, TODAY)
    assert (n.total, n.still_open, n.fixed) == (3, 2, 1)  # NOTIFIED, FIXED, INCONCLUSIVE


def test_bug_types_most_common_first():
    cases = [case(bug_type="off_by_one"), case(bug_type="condition_changed"), case(bug_type="off_by_one"),
             case(bug_type=None)]
    assert dashboard.bug_type_counts(cases) == [("off_by_one", 2), ("condition_changed", 1)]


def test_a_test_file_counts_once_per_case():
    cases = [case(tests=("tests/test_fines.py::test_a", "tests/test_fines.py::test_b")),
             case(tests=("tests/test_fines.py::test_c", "tests/test_loans.py::test_d")),
             case(tests=("tests/test_books.py::test_e",))]
    assert dashboard.test_file_counts(cases, top=2) == [("tests/test_fines.py", 2), ("tests/test_books.py", 1)]


def test_cases_per_week_oldest_first_with_empty_weeks():
    cases = [case(opened=NOW), case(opened=NOW - timedelta(days=2)),       # Mon 7 Dec week
             case(opened=NOW - timedelta(days=8)),                          # week of 30 Nov
             case(opened=NOW - timedelta(days=100))]                        # too old to show
    weeks = dashboard.weekly_counts(cases, TODAY, weeks=3)
    assert weeks == [("23 Nov", 0), ("30 Nov", 1), ("7 Dec", 2)]


def test_naive_times_from_sqlite_count_as_utc():
    naive = case(opened=datetime(2026, 12, 7, 0, 30))
    assert dashboard.weekly_counts([naive], TODAY, weeks=1) == [("7 Dec", 1)]


def test_average_time_to_fix_uses_fixed_cases_only():
    cases = [case(CaseState.FIXED, opened=NOW - timedelta(hours=5), fixed=NOW - timedelta(hours=3)),   # 2 h
             case(CaseState.FIXED, opened=NOW - timedelta(hours=5), fixed=NOW - timedelta(hours=1)),   # 4 h
             case(CaseState.TEST_REMOVED, opened=NOW - timedelta(days=9), fixed=NOW)]                   # not a fix
    assert dashboard.average_fix_time(cases) == timedelta(hours=3)
    assert dashboard.numbers(cases, TODAY).average_fix == "3 h"
    assert dashboard.numbers([case()], TODAY).average_fix == "no fixed cases yet"


@pytest.mark.parametrize("span, text", [
    (timedelta(seconds=20), "1 min"), (timedelta(minutes=45), "45 min"), (timedelta(hours=3, minutes=20), "3 h 20 min"),
    (timedelta(hours=24), "24 h"), (timedelta(days=2, hours=12), "2.5 days"),
])
def test_readable_times(span, text):
    assert dashboard.readable(span) == text


# --------------------------------------------------------------------------- the page

@pytest.fixture()
def client(db, monkeypatch):
    """Sample data: case 1 NOTIFIED by ali (condition changed), case 2 FIXED by mei (off by one, fixed after
    1 day), case 3 FLAKY. Ali and mei are in the same team."""
    from regtrace.db import get_db
    from regtrace.seed import seed
    from regtrace.web.app import app

    seed(db)
    monkeypatch.setattr(settings, "dev_login", True)
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def page_as(client, login) -> str:
    client.post("/dev/login", data={"login": login})
    page = client.get("/dashboard")
    assert page.status_code == 200
    return page.text


def tiles(page) -> list[str]:
    """The big numbers, top to bottom: my errors, open, fixed, then the team's."""
    return re.findall(r'<div class="display-6">(\d+)</div>', page)


def test_ali_sees_his_open_case_and_the_team_numbers(client):
    page = page_as(client, "ali")
    assert tiles(page) == ["1", "1", "0", "2", "1", "1"]  # flaky case 3 is not counted
    assert '<a href="/cases/1">Case 1</a>' in page
    assert "Average time to fix</h3>\n      <p class=\"fs-5 mb-3\">24 h</p>" in page
    assert "<td>condition changed</td>" in page and "<td>off by one</td>" in page
    assert "<td>tests/test_fines.py</td><td class=\"text-end\">2</td>" in page


def test_my_errors_are_only_mine(client):
    page = page_as(client, "mei")
    assert tiles(page)[:3] == ["1", "0", "1"]       # mei's one case is fixed
    assert '<a href="/cases/1">' not in page         # ali's open case is not listed for mei
    assert "Nothing open. Well done." in page


def test_charts_get_their_numbers_and_fall_back_to_tables(client):
    page = page_as(client, "ali")
    assert re.search(r'id="team-types".*?data-labels=\'\["condition changed", "off by one"\]\'', page, re.S)
    assert "/static/dashboard.js" in page and "chart.umd.min.js" in page
    assert client.get("/static/dashboard.js").status_code == 200


def test_user_without_a_team(client):
    page = page_as(client, "newcomer")
    assert "Connect your first repository" in page and 'href="/repos/connect"' in page
    assert tiles(page) == []  # no row of zeros that looks like "all good"
    assert "chart.umd.min.js" not in page
