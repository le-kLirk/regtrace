"""Report Regression screen."""
import re
from urllib.parse import quote_plus

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from regtrace.db import get_db
from regtrace.models import Job
from regtrace.states import JobKind
from regtrace.web.deps import current_user, render, team_of
from regtrace.web.report_check import open_case_for, problem_with_report, report_is_waiting

router = APIRouter()


@router.get("/report")
def report_page(request: Request, user=Depends(current_user), db: Session = Depends(get_db)):
    team = team_of(db, user)
    return render(request, "report.html", user, repo=team.repository if team else None)


@router.post("/report")
def report(
    user=Depends(current_user),
    test_id: str = Form(""),
    good_sha: str = Form(""),
    db: Session = Depends(get_db),
):
    def back(msg):
        return RedirectResponse(f"/report?msg={quote_plus(msg)}", status_code=303)

    # 1. The user's team must have a repository
    team = team_of(db, user)
    repo = team.repository if team else None
    if repo is None:
        return back("Connect a repository first")

    # 2. Test name must look like tests/test_x.py::test_name, with no spaces
    test_id = test_id.strip()
    if not re.fullmatch(r"\S+\.py::\S+", test_id):
        return back("Test name must look like tests/test_x.py::test_name")

    # 3. Good commit is optional, otherwise 7 to 40 hex characters
    good_sha = good_sha.strip().lower()
    if good_sha and not re.fullmatch(r"[0-9a-f]{7,40}", good_sha):
        return back("Good commit must be 7 to 40 characters of 0-9 and a-f")

    # 3a. The same test must not be reported twice: send the user to the open case, or ask them to wait
    open_case = open_case_for(db, repo, test_id)
    if open_case is not None:
        text = f"Case {open_case.number} already tracks this test. Nothing new was created."
        return RedirectResponse(f"/cases/{open_case.id}?msg={quote_plus(text)}", status_code=303)
    if report_is_waiting(db, repo, test_id):
        return back("This test was reported a moment ago and is still being checked. Its case will appear in Cases soon.")

    # 3b. Catch typing mistakes now (a commit that does not exist, a test of another repository)
    problem = problem_with_report(repo, test_id, good_sha)
    if problem:
        return back(problem)

    # 4. Add the job. The worker's process_manual_report() does the rest
    db.add(Job(kind=JobKind.MANUAL, payload={
        "repo_id": repo.id,
        "test_id": test_id,
        "bad_sha": repo.last_checked_sha,
        "good_sha": good_sha or None,
        "user_id": user.id,
    }))
    db.commit()
    return back("Regression reported. The system will check it shortly")
