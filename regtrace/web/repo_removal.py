"""Take a connected repository out of this system. Nothing changes on GitHub.

Its cases, test results, waiting jobs, member list and the local copy of the code are deleted. The people stay.
"""
import shutil
from datetime import datetime, timezone

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from regtrace.models import CaseStep, Job, Membership, Notification, RegressionCase, Repository, Team, TestRun
from regtrace.pipeline import repo_path
from regtrace.states import JobState


def jobs_of(db: Session, repo_id: int, *conditions) -> list[Job]:
    return [j for j in db.scalars(select(Job).where(*conditions)) if (j.payload or {}).get("repo_id") == repo_id]


def being_checked(db: Session, repo_id: int) -> bool:
    """Is the worker busy with this repository right now? Deleting under its feet would make it fail."""
    now = datetime.now(timezone.utc)
    return bool(jobs_of(db, repo_id, Job.state == JobState.RUNNING, Job.lease_until > now))


def remove(db: Session, team: Team) -> None:
    """Delete the team's repository and the team itself (a team is exactly one repository)."""
    repo_id, full_name, team_id = team.repository.id, team.repository.full_name, team.id
    case_ids = select(RegressionCase.id).where(RegressionCase.repo_id == repo_id)
    for job in jobs_of(db, repo_id):
        db.delete(job)
    # Rows that point to other rows go first, or the database refuses
    db.execute(delete(Notification).where(Notification.case_id.in_(case_ids)))
    db.execute(delete(CaseStep).where(CaseStep.case_id.in_(case_ids)))
    db.execute(delete(RegressionCase).where(RegressionCase.repo_id == repo_id))
    db.execute(delete(TestRun).where(TestRun.repo_id == repo_id))
    db.execute(delete(Repository).where(Repository.id == repo_id))
    db.execute(delete(Membership).where(Membership.team_id == team_id))
    db.execute(delete(Team).where(Team.id == team_id))
    db.commit()
    db.expire_all()
    shutil.rmtree(repo_path(full_name), ignore_errors=True)  # the copy of the code on this computer
