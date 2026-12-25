"""The "Load past cases" job: the watcher and the website ask for it, the worker does it (worker.process_history)."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from regtrace.models import Job
from regtrace.states import JobKind, JobState

WAITING = [JobState.QUEUED, JobState.RUNNING]


def last_load(db: Session, repo_id: int) -> Job | None:
    """The newest "Load past cases" job of this repository, to show how it went. None if never asked."""
    jobs = db.scalars(select(Job).where(Job.kind == JobKind.HISTORY).order_by(Job.id.desc()))
    return next((job for job in jobs if job.payload.get("repo_id") == repo_id), None)


def queue_load(db: Session, repo_id: int, since: str | None = None) -> bool:
    """Ask the worker to load this repository's past cases: all it can reach, or only from commit `since`.
    False if it is already doing it. The caller commits."""
    job = last_load(db, repo_id)
    if job is not None and job.state in WAITING:
        return False
    db.add(Job(kind=JobKind.HISTORY, payload={"repo_id": repo_id, **({"since": since} if since else {})}))
    return True
