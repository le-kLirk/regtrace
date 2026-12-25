"""Open and fixed cases stand out, every repository shows whether it has open cases, and Team Settings says
which Discord the saved link goes to.
"""
import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from regtrace import secret_box
from regtrace.config import settings
from regtrace.models import CaseStep, Membership, RegressionCase, Repository, Team, User
from regtrace.pipeline import notifier
from regtrace.states import CaseState
from regtrace.web import case_status, case_steps

LINK = "https://discord.com/api/webhooks/123456789012345678/" + "a1B2_c3-" * 8
real_webhook_info = notifier.webhook_info  # kept before the fixture below replaces it


@pytest.fixture()
def client(db, monkeypatch):
    """Sample data: "ali" leads Sample Team (case 1 open, case 2 fixed, case 3 flaky), "mei" is a member."""
    from regtrace.db import get_db
    from regtrace.seed import seed
    from regtrace.web.app import app

    seed(db)
    monkeypatch.setattr(settings, "dev_login", True)
    monkeypatch.setattr(notifier, "webhook_info", lambda link: {
        "name": "RegTrace Hook", "channel_url": "https://discord.com/channels/111/222"})
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as c:
        c.post("/dev/login", data={"login": "ali"})
        yield c
    app.dependency_overrides.clear()


def second_repo(db, name="ali-org/other-app") -> Repository:
    ali = db.scalars(select(User).where(User.login == "ali")).one()
    team = Team(name=name.split("/")[1], leader_id=ali.id)
    db.add(team)
    db.flush()
    db.add(Membership(user_id=ali.id, team_id=team.id, role="leader"))
    repo = Repository(team_id=team.id, full_name=name, branch="main")
    db.add(repo)
    db.commit()
    return repo


# --------------------------------------------------------------------------- the situation of a case

@pytest.mark.parametrize("state, group, tab", [
    (CaseState.NOTIFIED, "open", "open"),
    (CaseState.NOTIFY_FAILED, "open", "open"),
    (CaseState.INCONCLUSIVE, "open", "open"),
    (CaseState.BISECTING, "checking", "open"),
    (CaseState.DETECTED, "checking", "open"),
    (CaseState.FIXED, "fixed", "fixed"),
    (CaseState.FLAKY, "closed", "closed"),
    (CaseState.ENV_DRIFT, "closed", "closed"),
    (CaseState.TEST_REMOVED, "closed", "closed"),
    (CaseState.ERROR, "closed", "closed"),
])
def test_every_state_has_a_situation(state, group, tab):
    assert (case_status.group_of(state), case_status.tab_of(state)) == (group, tab)


@pytest.mark.parametrize("view, numbers", [
    ("", ["3", "2", "1"]), ("open", ["1"]), ("fixed", ["2"]), ("closed", ["3"]), ("nonsense", ["3", "2", "1"]),
])
def test_the_tabs_show_only_their_cases(client, view, numbers):
    page = client.get(f"/cases?view={view}").text
    assert [n for n in ("3", "2", "1") if f"<td>{n}</td>" in page] == numbers


def test_rows_and_badges_say_open_or_fixed(client):
    page = client.get("/cases").text
    assert "case-row--open" in page and "case-row--fixed" in page and "case-row--closed" in page
    assert "Open · notified" in page and "Fixed</span>" in page and "Closed · flaky" in page


def test_an_empty_open_tab_says_nothing_is_open(client, db):
    db.get(RegressionCase, 1).state = CaseState.FIXED
    db.commit()
    assert "Nothing open" in client.get("/cases?view=open").text


@pytest.mark.parametrize("case_id, banner, words", [
    (1, "case-banner--open", "Still open"),
    (2, "case-banner--fixed", "The test passed again"),
    (3, "case-banner--closed", "passes and fails at random"),
])
def test_case_detail_has_a_banner_for_its_situation(client, case_id, banner, words):
    page = client.get(f"/cases/{case_id}").text
    assert banner in page and words in page


@pytest.mark.parametrize("name, output, error, end", [
    ("fix", {"state": "FIXED"}, None, "fixed"),
    ("fix", {"state": "TEST_REMOVED"}, None, "closed"),
    ("triage", {"result": "FLAKY"}, None, "closed"),
    ("triage", {"result": "ENV_DRIFT"}, None, "closed"),
    ("triage", {"result": "REAL"}, None, ""),
    ("triaging", None, "git archive failed", "error"),
    ("bisecting", None, "git bisect failed", "error"),
    ("explain", None, "no usable answer", ""),  # the case carries on with the facts
    ("notify", {"sent": True}, None, ""),
])
def test_the_step_that_ends_a_case_is_marked(name, output, error, end):
    assert case_steps.describe(CaseStep(step_name=name, output=output, error=error)).end == end


def test_case_detail_highlights_how_the_case_ended(client, db):
    assert "timeline-end" not in client.get("/cases/1").text  # still open: nothing has ended
    db.get(RegressionCase, 1).steps.append(CaseStep(step_name="fix", output={"state": "FIXED", "commit": "a" * 40}))
    db.commit()
    page = client.get("/cases/1").text
    assert "timeline-end--fixed" in page and '<span class="end-tag">Fixed</span>' in page


def test_a_stopped_case_does_not_look_open(client, db):
    db.get(RegressionCase, 3).state = CaseState.ERROR
    db.commit()
    page = client.get("/cases").text
    assert "case-row--error" in page and "State--attention" in page
    assert "case-banner--attention" in client.get("/cases/3").text


def test_the_author_box_is_only_there_when_there_is_an_author(client):
    assert ">Author</h2>" in client.get("/cases/1").text
    assert ">Author</h2>" not in client.get("/cases/3").text  # flaky: no guilty commit, so nobody to name


@pytest.mark.parametrize("level, words", [
    ("verified", 'class="Label Label--verified"'),
    ("unverified", "not proven by running the code"),
    ("facts_only", "only the facts are shown"),
])
def test_the_evidence_level_is_explained(client, db, level, words):
    db.get(RegressionCase, 1).evidence_level = level
    db.commit()
    assert words in client.get("/cases/1").text


# --------------------------------------------------------------------------- which repository has open cases

def test_counts_per_repository(client, db):
    other = second_repo(db)
    ali = db.scalars(select(User).where(User.login == "ali")).one()
    first = db.scalars(select(Repository).where(Repository.full_name == "sample-team/library-app")).one()
    assert case_status.case_counts(ali) == {first.id: {"open": 1, "fixed": 1, "closed": 1},
                                            other.id: {"open": 0, "fixed": 0, "closed": 0}}


def test_the_list_on_the_left_flags_open_cases(client, db):
    second_repo(db)
    page = client.get("/cases").text
    assert page.count('class="repo-flag repo-flag--open"') == 1  # only the sample repository
    assert "1 open" in page
    db.get(RegressionCase, 1).state = CaseState.FIXED
    db.commit()
    page = client.get("/cases").text
    assert "repo-flag--open" not in page and "nothing open" in page


def test_the_list_on_the_left_says_how_many_repositories_there_are(client, db):
    assert '<span class="rail-count">1</span>' in client.get("/cases").text
    second_repo(db)
    assert '<span class="rail-count">2</span>' in client.get("/cases").text


@pytest.mark.parametrize("state, words", [
    (CaseState.FLAKY, "Nobody blamed"), (CaseState.BISECTING, "Still checking"), (CaseState.ERROR, "Not found"),
])
def test_the_author_column_is_never_empty(client, db, state, words):
    db.get(RegressionCase, 3).state = state  # the sample case without a guilty commit
    db.commit()
    assert f'<span class="text-muted text-nowrap">{words}</span>' in client.get("/cases").text


def test_dashboard_says_which_repository_is_open(client, db):
    second_repo(db)
    page = client.get("/dashboard").text
    assert "Your repositories" in page and "ali-org/other-app" in page
    assert page.count("repo-status-row--open") == 1
    assert "No cases yet" in page  # the second repository


def test_an_empty_repository_points_to_the_one_with_cases(client, db):
    other = second_repo(db)
    client.post("/repos/select", data={"team_id": other.team_id, "page": "/cases"})
    page = client.get("/cases").text
    assert "No cases yet" in page and "RegTrace also looks through earlier commits by itself" in page
    assert "Your cases are in another repository" in page and "sample-team/library-app (3 cases)" in page


# --------------------------------------------------------------------------- which Discord

def save_link(db, team_name, link=LINK):
    db.scalars(select(Team).where(Team.name == team_name)).one().webhook_url = secret_box.encrypt(link)
    db.commit()


def test_team_settings_says_where_messages_go_without_showing_the_link(client, db):
    save_link(db, "Sample Team")
    page = client.get("/team/settings").text
    assert "RegTrace Hook" in page and 'href="https://discord.com/channels/111/222"' in page
    assert "a1B2_c3-" not in page
    assert "also used by" not in page


def test_team_settings_says_when_two_repositories_share_a_link(client, db):
    second_repo(db)
    save_link(db, "Sample Team")
    save_link(db, "other-app")
    page = client.get("/team/settings").text
    assert "also used by ali-org/other-app" in page


def test_webhook_info_reads_the_name_and_the_channel(monkeypatch):
    reply = httpx.Response(200, json={"name": "RegTrace Hook", "guild_id": "111", "channel_id": "222", "token": "secret"})
    monkeypatch.setattr(httpx, "get", lambda link, timeout: reply)
    assert real_webhook_info(LINK) == {"name": "RegTrace Hook", "channel_url": "https://discord.com/channels/111/222"}


@pytest.mark.parametrize("reply", [
    httpx.Response(404, json={"message": "Unknown Webhook"}),
    httpx.Response(200, text="not json"),
    httpx.ConnectError("no internet"),
])
def test_webhook_info_gives_nothing_when_discord_cannot_say(monkeypatch, reply):
    def get(link, timeout):
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(httpx, "get", get)
    assert real_webhook_info(LINK) is None


# --------------------------------------------------------------------------- dark mode

def test_every_page_can_switch_to_dark(client):
    page = client.get("/cases").text
    assert "data-theme-toggle" in page and "rt-theme" in page
    assert '[data-bs-theme="dark"]' in client.get("/static/style.css").text
