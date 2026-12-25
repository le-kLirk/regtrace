"""Every repository counts its own cases 1, 2, 3, and a user with several repositories picks one in the sidebar."""
import re
from pathlib import Path

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import select

from regtrace import github_app
from regtrace.config import settings
from regtrace.models import Membership, RegressionCase, Repository, Team, User

ROOT = Path(__file__).resolve().parents[1]


def new_case(repo_id, **extra):
    fields = dict(repo_id=repo_id, good_sha="g" * 40, bad_sha="b" * 40, test_ids=["tests/test_x.py::test_y"])
    return RegressionCase(**{**fields, **extra})


def open_repo(page) -> str:
    """The repository the sidebar shows as open (the highlighted button)."""
    return re.search(r'text-start active".*?<span class="d-block text-break">([^<]+)</span>', page, re.S).group(1)


def case_of(db, full_name):
    return db.scalars(select(RegressionCase).join(Repository, Repository.id == RegressionCase.repo_id)
                      .where(Repository.full_name == full_name)).one()


def add_repo(db, name, leader):
    """A team with one repository, led by `leader`."""
    team = Team(name=name.split("/")[1], leader_id=leader.id)
    db.add(team)
    db.flush()
    db.add(Membership(user_id=leader.id, team_id=team.id, role="leader"))
    repo = Repository(team_id=team.id, full_name=name, branch="main")
    db.add(repo)
    db.commit()
    return repo


# --------------------------------------------------------------------------- case numbers

def test_each_repository_counts_its_own_cases(db):
    ali = User(github_id=1, login="ali")
    db.add(ali)
    db.flush()
    a, b = add_repo(db, "org/a", ali), add_repo(db, "org/b", ali)
    for repo in (a, a, b, a, b):
        db.add(new_case(repo.id))
        db.commit()
    numbers = {(c.repo_id, c.number) for c in db.scalars(select(RegressionCase))}
    assert numbers == {(a.id, 1), (a.id, 2), (a.id, 3), (b.id, 1), (b.id, 2)}


def test_several_new_cases_in_one_save_are_numbered_in_order(db):
    ali = User(github_id=1, login="ali")
    db.add(ali)
    db.flush()
    a, b = add_repo(db, "org/a", ali), add_repo(db, "org/b", ali)
    first, second, other = new_case(a.id), new_case(a.id), new_case(b.id)
    db.add_all([first, other, second])
    db.commit()
    assert (first.number, second.number, other.number) == (1, 2, 1)


def test_the_next_number_continues_after_the_highest(db):
    ali = User(github_id=1, login="ali")
    db.add(ali)
    db.flush()
    a = add_repo(db, "org/a", ali)
    db.add_all([new_case(a.id), new_case(a.id)])
    db.commit()
    db.add(new_case(a.id))
    db.commit()
    assert sorted(c.number for c in db.scalars(select(RegressionCase))) == [1, 2, 3]


def test_the_sample_data_is_numbered_from_one(db):
    from regtrace.seed import seed
    seed(db)
    assert sorted(c.number for c in db.scalars(select(RegressionCase))) == [1, 2, 3]


# --------------------------------------------------------------------------- the sidebar

@pytest.fixture()
def client(db, monkeypatch):
    from regtrace.db import get_db
    from regtrace.seed import seed
    from regtrace.web.app import app

    seed(db)  # "ali" leads "Sample Team" (sample-team/library-app), "mei" is a member
    ali = db.scalars(select(User).where(User.login == "ali")).one()
    second = add_repo(db, "ali-org/other-app", ali)  # ali's second repository
    db.add(new_case(second.id, state="NOTIFIED", test_ids=["tests/test_other.py::test_only_here"]))
    db.commit()
    monkeypatch.setattr(settings, "dev_login", True)
    app.dependency_overrides[get_db] = lambda: db
    with TestClient(app) as c:
        yield c
    app.dependency_overrides.clear()


def sign_in(client, login="ali"):
    client.post("/dev/login", data={"login": login})


def test_sidebar_lists_every_repository_and_marks_the_open_one(client):
    sign_in(client)
    page = client.get("/cases").text
    assert "sample-team/library-app" in page and "ali-org/other-app" in page
    assert page.count('class="list-group-item list-group-item-action text-start active"') == 1
    assert 'href="/repos/connect">+ Connect repository' in page


def test_cases_are_listed_by_number_with_the_newest_number_on_top(client, db):
    """The sample cases have made-up dates (case 1 is newer than case 3), but the list follows the numbers."""
    sign_in(client)
    db.add(new_case(1, state="NOTIFIED"))  # a 4th case in Sample Team, opened "now"
    db.commit()
    page = client.get("/cases").text
    assert re.findall(r"<td>(\d+)</td>", page) == ["4", "3", "2", "1"]


def test_first_repository_is_open_until_another_is_picked(client):
    sign_in(client)
    page = client.get("/cases").text
    assert open_repo(page) == "sample-team/library-app"  # Sample Team was connected first
    assert "test_fine_one_day_late" in page and "test_only_here" not in page


def test_picking_a_repository_shows_its_own_cases_numbered_from_one(client, db):
    sign_in(client)
    other = db.scalars(select(Team).where(Team.name == "other-app")).one()
    r = client.post("/repos/select", data={"team_id": other.id, "page": "/cases"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/cases"
    page = client.get("/cases").text
    assert "test_only_here" in page and "test_fine_one_day_late" not in page
    assert "<td>1</td>" in page  # its first case is number 1, although its id is 4
    # the choice is remembered on the next screens too
    assert open_repo(client.get("/dashboard").text) == "ali-org/other-app"
    assert open_repo(client.get("/report").text) == "ali-org/other-app"
    assert open_repo(client.get("/team/settings").text) == "ali-org/other-app"


def test_picking_returns_to_the_same_screen(client, db):
    sign_in(client)
    other = db.scalars(select(Team).where(Team.name == "other-app")).one()
    r = client.post("/repos/select", data={"team_id": other.id, "page": "/dashboard"}, follow_redirects=False)
    assert r.headers["location"] == "/dashboard"


@pytest.mark.parametrize("page", ["https://evil.example/", "//evil.example/", "/cases/1", "cases", ""])
def test_picking_never_sends_the_user_to_another_site(client, db, page):
    sign_in(client)
    other = db.scalars(select(Team).where(Team.name == "other-app")).one()
    r = client.post("/repos/select", data={"team_id": other.id, "page": page}, follow_redirects=False)
    assert r.headers["location"] == "/cases"


def test_cannot_pick_a_repository_of_someone_else(client, db):
    sign_in(client, "mei")  # mei is only in Sample Team
    other = db.scalars(select(Team).where(Team.name == "other-app")).one()
    r = client.post("/repos/select", data={"team_id": other.id, "page": "/cases"}, follow_redirects=False)
    assert r.headers["location"].startswith("/cases?msg=")
    page = client.get("/cases").text
    assert "test_only_here" not in page and "ali-org/other-app" not in page


def test_dashboard_link_opens_a_case_of_another_repository(client, db):
    """"My errors" lists cases of every repository, so the link must work although another repository is open."""
    sign_in(client)
    other_case = case_of(db, "ali-org/other-app")
    page = client.get(f"/cases/{other_case.id}")
    assert page.status_code == 200 and "Case 1" in page.text
    assert open_repo(page.text) == "ali-org/other-app"  # that repository is now the open one
    assert "test_only_here" in client.get("/cases").text


def test_stranger_still_gets_404(client, db):
    sign_in(client, "mei")
    other_case = case_of(db, "ali-org/other-app")
    assert client.get(f"/cases/{other_case.id}").status_code == 404
    assert client.post(f"/cases/{other_case.id}/label", data={"bug_type": "off_by_one"}).status_code == 404


def test_no_sidebar_without_a_repository(client):
    sign_in(client, "newcomer")
    page = client.get("/cases").text
    assert "Your repositories" not in page and "Connect your first repository" in page


@pytest.mark.parametrize("path, sentence", [
    ("/cases", "Its cases will be listed on this screen."),
    ("/dashboard", "Your numbers and charts will appear on this screen."),
    ("/report", "you can report a broken test here by hand."),
    ("/team/settings", "the Discord link are set up here once it is connected."),
])
def test_welcome_card_on_every_screen_that_needs_a_repository(client, path, sentence):
    sign_in(client, "newcomer")
    page = client.get(path).text
    assert "Connect your first repository" in page and sentence in page
    assert '<a class="btn btn-primary" href="/repos/connect">Connect repository</a>' in page


def test_welcome_card_is_gone_once_a_repository_is_connected(client):
    sign_in(client)
    for path in ("/cases", "/dashboard", "/report", "/team/settings"):
        assert "Connect your first repository" not in client.get(path).text


# --------------------------------------------------------------------------- connecting several

def test_connecting_a_second_repository_adds_it_and_opens_it(client, db, monkeypatch):
    monkeypatch.setattr(github_app, "check_repository", lambda full_name, branch: [])
    sign_in(client)
    r = client.post("/repos/connect", data={"full_name": "ali-org/third-app", "branch": "main"})
    assert r.status_code == 200
    ali = db.scalars(select(User).where(User.login == "ali")).one()
    assert [t.repository.full_name for t in ali.teams()] == [
        "sample-team/library-app", "ali-org/other-app", "ali-org/third-app"]
    page = client.get("/cases").text
    assert open_repo(page) == "ali-org/third-app"  # the new one is open
    assert "No cases yet" in page and "test_only_here" not in page


# --------------------------------------------------------------------------- the migration

@pytest.fixture()
def alembic_config(tmp_path, monkeypatch):
    url = f"sqlite:///{tmp_path / 'migrate.db'}"
    monkeypatch.setattr(settings, "database_url", url)
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    return config, sa.create_engine(url)


def test_migration_numbers_old_cases_per_repository_and_can_go_back(alembic_config):
    config, engine = alembic_config
    command.upgrade(config, "0002")
    with engine.begin() as conn:  # cases saved before that migration: ids 1 to 5 over two repositories
        cases = sa.Table("cases", sa.MetaData(), autoload_with=conn)
        for repo_id in (7, 7, 9, 7, 9):
            conn.execute(cases.insert().values(repo_id=repo_id, good_sha="g", bad_sha="b", test_ids=[],
                                               state="NOTIFIED", opened_at=sa.func.now()))
    command.upgrade(config, "0003")
    with engine.connect() as conn:
        rows = conn.execute(sa.text("select repo_id, number from cases order by id")).all()
        assert rows == [(7, 1), (7, 2), (9, 1), (7, 3), (9, 2)]
        assert "selected_team_id" in [c["name"] for c in sa.inspect(conn).get_columns("users")]
    with engine.connect() as conn:  # the same number twice in one repository is refused
        with pytest.raises(sa.exc.IntegrityError):
            conn.execute(sa.text("insert into cases (repo_id, number, good_sha, bad_sha, test_ids, state, opened_at)"
                                 " values (7, 1, 'g', 'b', '[]', 'NOTIFIED', '2026-12-09')"))
    command.downgrade(config, "0002")
    columns = [c["name"] for c in sa.inspect(engine).get_columns("cases")]
    assert "number" not in columns and "commit_message" in columns
    assert "selected_team_id" not in [c["name"] for c in sa.inspect(engine).get_columns("users")]


def test_migration_0006_drops_only_my_pushes_and_can_put_it_back(alembic_config):
    config, engine = alembic_config
    team_columns = lambda: [c["name"] for c in sa.inspect(engine).get_columns("teams")]
    command.upgrade(config, "0005")
    assert "only_my_pushes" in team_columns()
    command.upgrade(config, "0006")
    assert "only_my_pushes" not in team_columns() and "tagging_enabled" in team_columns()
    command.downgrade(config, "0005")  # back: the column returns, off for every team
    assert "only_my_pushes" in team_columns()
    command.upgrade(config, "head")
    assert "only_my_pushes" not in team_columns()
