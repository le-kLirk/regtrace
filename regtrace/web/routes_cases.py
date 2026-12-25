"""Regression Cases, Case Detail and Dashboard."""
from collections import Counter
from datetime import date, timedelta
from urllib.parse import quote_plus, urlencode

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from regtrace.db import get_db
from regtrace.models import RegressionCase
from regtrace.states import BUG_TYPES, CaseState
from regtrace.web import case_status, case_steps, dashboard, local_time, past_cases
from regtrace.web.deps import current_user, render, select_team, team_for_repo, team_of

router = APIRouter()


STATUSES = [CaseState.DETECTED, CaseState.TRIAGING, CaseState.CONFIRMED, CaseState.BISECTING,
            CaseState.CULPRIT_FOUND, CaseState.EXPLAINING, CaseState.NOTIFYING, CaseState.NOTIFIED,
            CaseState.NOTIFY_FAILED, CaseState.FIXED, CaseState.TEST_REMOVED, CaseState.FLAKY,
            CaseState.ENV_DRIFT, CaseState.INCONCLUSIVE, CaseState.ERROR]

PER_PAGE = 10  # More cases than this are split into pages


def author_of(case: RegressionCase) -> str:
    """The name shown in the Author column and used by the author filter."""
    return case.author.login if case.author else (case.author_email or "")


def parse_date(text: str) -> date | None:
    try:
        return date.fromisoformat(text) if text else None
    except ValueError:
        return None


def matches_keyword(case: RegressionCase, keyword: str) -> bool:
    """Search by keyword in the test name or file name. Both are in the test ID, e.g.
    tests/test_fines.py::test_one_day_late, which is the text of the Failing test column. Nothing else is searched
    (not the commit, its message, the function or the explanation), so a result always shows the word it matched."""
    return any(keyword in test_id.lower() for test_id in case.test_ids)


@router.get("/cases")
def cases_page(
    request: Request,
    q: str = "",
    status: str = "",
    bug_type: str = "",
    author: str = "",
    date_from: str = "",
    date_to: str = "",
    view: str = "",
    page: int = 1,
    user=Depends(current_user),
    db: Session = Depends(get_db),
):
    """View Regression Cases and Search and Filter Cases. Only the user's own team's cases.
    `view` is the tab: open, fixed, closed, or empty for all. `page` starts at 1."""
    team = team_of(db, user)
    view = view if view in case_status.TABS else ""
    all_cases, cases = [], []
    if team and team.repository:
        query = select(RegressionCase).where(RegressionCase.repo_id == team.repository.id)
        all_cases = db.scalars(query.order_by(RegressionCase.number.desc())).all()  # newest number on top

        # Status, bug type and dates are filtered by the database
        if status in STATUSES:
            query = query.where(RegressionCase.state == status)
        if bug_type in BUG_TYPES:
            query = query.where(RegressionCase.bug_type == bug_type)
        start, end = parse_date(date_from), parse_date(date_to)
        if start:
            query = query.where(RegressionCase.opened_at >= local_time.day_starts(start))
        if end:  # the "to" day is included, so stop at the start of the next day
            query = query.where(RegressionCase.opened_at < local_time.day_starts(end + timedelta(days=1)))
        cases = db.scalars(query.order_by(RegressionCase.number.desc())).all()

        # Tab, author and keyword are checked here in Python (test IDs are a JSON list; a team has few cases)
        if view:
            cases = [c for c in cases if case_status.tab_of(c.state) == view]
        if author:
            cases = [c for c in cases if author_of(c) == author]
        keyword = q.strip().lower()
        if keyword:
            cases = [c for c in cases if matches_keyword(c, keyword)]

    filters = {"q": q.strip(), "status": status, "bug_type": bug_type, "author": author,
               "date_from": date_from, "date_to": date_to}
    tabs = Counter(case_status.tab_of(c.state) for c in all_cases)
    load = past_cases.last_load(db, team.repository.id) if team and team.repository else None

    # One page of the cases that were found. The page links keep the tab, the search and the filters.
    pages = max(1, (len(cases) + PER_PAGE - 1) // PER_PAGE)
    page = min(max(page, 1), pages)
    chosen = {key: value for key, value in {"view": view, **filters}.items() if value}

    def page_url(number: int) -> str:
        return "/cases?" + urlencode({**chosen, "page": number})

    return render(request, "cases.html", user, team=team, cases=cases, total=len(all_cases), view=view, tabs=tabs,
                  shown=cases[(page - 1) * PER_PAGE:page * PER_PAGE], page=page, pages=pages, page_url=page_url,
                  load=load, loading=load is not None and load.state in past_cases.WAITING,
                  filters=filters, filtering=any(filters.values()), statuses=STATUSES, bug_types=BUG_TYPES,
                  authors=sorted({author_of(c) for c in all_cases if author_of(c)}), author_of=author_of,
                  other_repos=other_repos_with_cases(user, team) if not all_cases else [])


def other_repos_with_cases(user, open_team) -> list:
    """(team, number of cases) for the user's other repositories that have any. Shown when the open repository has
    none, because "My errors" on the Dashboard counts every repository."""
    counts = case_status.case_counts(user)
    found = [(t, sum(counts[t.repository.id].values())) for t in user.teams()
             if t.repository and (open_team is None or t.id != open_team.id)]
    return [(t, n) for t, n in found if n]


@router.post("/cases/load-history")
def load_past_cases(user=Depends(current_user), db: Session = Depends(get_db)):
    """Look through the open repository's past commits and add the cases from before it was connected here."""
    team = team_of(db, user)
    if team is None or team.repository is None:
        return RedirectResponse("/cases", status_code=303)
    started = past_cases.queue_load(db, team.repository.id)
    db.commit()
    msg = "Loading past cases. This takes a few minutes." if started else "Past cases are already loading."
    return RedirectResponse(f"/cases?msg={quote_plus(msg)}", status_code=303)


@router.get("/cases/{case_id}")
def case_detail_page(case_id: int, request: Request, user=Depends(current_user), db: Session = Depends(get_db)):
    case = db.get(RegressionCase, case_id)
    # Members see the cases of every repository they are in (a link from the Dashboard may point to another one)
    team = team_for_repo(user, case.repo_id) if case else None
    if team is None:
        raise HTTPException(404, "Case not found")
    select_team(db, user, team)  # the sidebar shows the repository this case belongs to
    return render(request, "case_detail.html", user, case=case, bug_types=BUG_TYPES,
                  steps=case_steps.describe_all(case.steps))


@router.post("/cases/{case_id}/label")
def correct_bug_type(case_id: int, bug_type: str = Form(""),
                     user=Depends(current_user), db: Session = Depends(get_db)):
    """Correct Bug Type: a team member picks the right type, saved with source "human"."""
    case = db.get(RegressionCase, case_id)

    if case is None or team_for_repo(user, case.repo_id) is None:
        raise HTTPException(404, "Case not found")

    if bug_type not in BUG_TYPES:
        return RedirectResponse(f"/cases/{case_id}?msg=Invalid+bug+type", status_code=303)

    case.bug_type = bug_type
    case.bug_type_source = "human"
    db.commit()

    return RedirectResponse(f"/cases/{case_id}?msg=Bug+type+saved", status_code=303)


@router.get("/dashboard")
def dashboard_page(request: Request, user=Depends(current_user), db: Session = Depends(get_db)):
    """Dashboard. My errors: cases where this user wrote the guilty commit, shown only to them.
    Team errors: every real case of the team's repository. The numbers come from regtrace/web/dashboard.py."""
    team = team_of(db, user)
    today = local_time.today()  # Malaysian date
    my_cases = db.scalars(select(RegressionCase).where(RegressionCase.author_id == user.id)
                          .order_by(RegressionCase.opened_at.desc())).all()
    team_cases = []
    if team is not None and team.repository is not None:
        team_cases = db.scalars(select(RegressionCase).where(RegressionCase.repo_id == team.repository.id)).all()
    my_open = [c for c in dashboard.real_cases(my_cases) if c.state not in dashboard.CLOSED]
    my_fixed = [c for c in my_cases if c.state == CaseState.FIXED][:3]  # the newest three, so each has a link
    return render(request, "dashboard.html", user, team=team, my_open=my_open, my_fixed=my_fixed,
                  repo_teams=[t for t in user.teams() if t.repository],  # Which repository has open cases
                  mine=dashboard.numbers(my_cases, today), ours=dashboard.numbers(team_cases, today))
