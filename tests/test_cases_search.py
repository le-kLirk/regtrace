"""Cases screen search and filters.

Sample data from regtrace/seed.py (team "Sample Team"). The table lists the newest case number first:
  case 1  NOTIFIED  by ali, condition_changed, tests/test_fines.py::test_fine_one_day_late, opened 3 hours ago
  case 2  FIXED     by mei, off_by_one,        tests/test_fines.py::test_member_limit,      opened 2 days ago
  case 3  FLAKY     no author,                 tests/test_fines.py::test_due_date_today,    opened 1 day ago
"""
import re
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from regtrace.config import settings
from regtrace.web import local_time


@pytest.fixture()
def client(db, monkeypatch):
    from regtrace.db import get_db
    from regtrace.seed import seed
    from regtrace.web.app import app

    seed(db)
    monkeypatch.setattr(settings, "dev_login", True)
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as c:
        c.post("/dev/login", data={"login": "ali"})
        yield c
    app.dependency_overrides.clear()


def shown(client, **params) -> list[str]:
    """The failing test names in the table, top to bottom."""
    page = client.get("/cases", params=params)
    assert page.status_code == 200
    return re.findall(r"<td><code>tests/test_fines\.py::(\w+)</code>", page.text)


def test_no_filters_shows_all_newest_number_first(client):
    assert shown(client) == ["test_due_date_today", "test_member_limit", "test_fine_one_day_late"]  # cases 3, 2, 1


@pytest.mark.parametrize("keyword, expected", [
    ("one_day", ["test_fine_one_day_late"]),            # test name
    ("LIMIT", ["test_member_limit"]),                   # any upper or lower case
    ("TEST_FINES.PY", ["test_due_date_today", "test_member_limit", "test_fine_one_day_late"]),  # file name
    ("test_fines.py::test_member", ["test_member_limit"]),  # the whole text of the Failing test column
    ("nothing like this", []),
])
def test_keyword_search(client, keyword, expected):
    assert shown(client, q=keyword) == expected


@pytest.mark.parametrize("keyword", [
    "bbbbbbb",               # guilty commit
    "can_borrow",            # suspect function
    "stops one item early",  # explanation
    "MORE THAN ONE DAY",     # guilty commit's message
])
def test_search_looks_only_at_the_failing_test(client, keyword):
    """Found in testing: searching 'memb' showed a case whose commit message said 'members'."""
    assert shown(client, q=keyword) == []


def test_status_filter(client):
    assert shown(client, status="FIXED") == ["test_member_limit"]


def test_bug_type_filter(client):
    assert shown(client, bug_type="condition_changed") == ["test_fine_one_day_late"]


def test_author_filter(client):
    assert shown(client, author="mei") == ["test_member_limit"]


def test_date_range(client):
    today = local_time.today()  # times are stored in UTC but the filter uses Malaysian days
    assert shown(client, date_from=(today - timedelta(days=1)).isoformat()) == \
        ["test_due_date_today", "test_fine_one_day_late"]
    assert shown(client, date_to=(today - timedelta(days=2)).isoformat()) == ["test_member_limit"]


def test_filters_combine(client):
    assert shown(client, q="test_", author="ali", status="NOTIFIED") == ["test_fine_one_day_late"]
    assert shown(client, author="ali", status="FIXED") == []


def test_unknown_values_are_ignored(client):
    assert len(shown(client, status="DROP TABLE", bug_type="nope", date_from="not-a-date")) == 3


def test_no_match_offers_to_clear_filters(client):
    page = client.get("/cases", params={"q": "nothing like this"}).text
    assert "No case matches these filters" in page and 'href="/cases">Clear the filters' in page
    assert "all 3 case(s)" in page


def test_filtered_count_and_kept_values(client):
    page = client.get("/cases", params={"author": "mei", "q": "limit"}).text
    assert "Showing 1 of 3 cases" in page
    assert 'value="limit"' in page and '<option value="mei" selected>' in page


def test_other_teams_cases_never_show(client):
    client.post("/dev/login", data={"login": "stranger"})
    page = client.get("/cases", params={"q": "test_"}).text
    assert "test_fine_one_day_late" not in page and "Connect your first repository" in page
