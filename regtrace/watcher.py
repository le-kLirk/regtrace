"""Repository watcher.

Every settings.poll_seconds, asks GitHub for the latest commit on each watched branch
(using the stored ETag so unchanged answers are cheap). When the commit changes:
  1. update the local copy with `git fetch` (pipeline.repo_path(full_name)), or `git clone` the first time
  2. add a Job(kind=JobKind.RUN, payload={"repo_id": ..., "sha": ...})
  3. save the new sha in Repository.last_checked_sha

Past cases load by themselves, so everyone who connects a repository sees the same ones: once for each
repository, and again whenever several commits arrive at once (for example because this computer was off),
so a break in between is not missed.

Only the commit SHA comes from the GitHub API; the code itself comes with git. Private repositories
are read with a read-only token of our GitHub App. The token is sent as a git header, so it is never
written into the local copy's settings or shown in an error message.

If GitHub cannot be reached, or the app is not installed, that repository waits 1, 2, 4, 8, then at most
15 minutes before the next try. The other repositories are not held up.

When GitHub says it has no such repository (deleted, renamed, or our app was removed from it), the repository
is marked, and the web pages offer to remove it. Nothing is deleted without a person saying so.
"""
import base64
import logging
import os
import subprocess
import time

import httpx
from sqlalchemy import select, update
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from regtrace import github_app
from regtrace.config import settings
from regtrace.models import Job, Repository
from regtrace.pipeline import repo_path
from regtrace.states import JobKind
from regtrace.web import past_cases

log = logging.getLogger("regtrace.watcher")

TOKEN_LIFE = 50 * 60      # seconds; GitHub's installation tokens last 60 minutes, so get a new one before that
FIRST_WAIT = 60           # seconds to wait after the first failure; doubled after each further failure
MAX_WAIT = 15 * 60
GIT_TIMEOUT = 300         # seconds for a clone or fetch

_tokens: dict[str, tuple[str, float]] = {}    # full_name -> (token, when it was made)
_waits: dict[int, tuple[float, float]] = {}   # repository id -> (current wait, do not try before)


class WatchError(Exception):
    """A problem with one repository (for example its branch was deleted). Its next try waits."""


def token_for(full_name: str) -> str | None:
    """A read-only token for the repository, reused for 50 minutes.
    None when the GitHub App is not set up in .env: public repositories still work without one."""
    if not settings.github_app_id:
        return None
    saved = _tokens.get(full_name)
    if saved and time.monotonic() - saved[1] < TOKEN_LIFE:
        return saved[0]
    token = github_app.installation_token(full_name)
    _tokens[full_name] = (token, time.monotonic())
    return token


def latest_commit(repo: Repository, token: str | None) -> tuple[str | None, str | None]:
    """(sha, etag) of the newest commit on the watched branch. sha is None when GitHub says
    "not changed since the ETag we sent" (304); those answers do not use up our hourly limit."""
    headers = {"Accept": "application/vnd.github.sha"}  # the answer is just the SHA as text
    if repo.etag:
        headers["If-None-Match"] = repo.etag
    if token:
        headers["Authorization"] = f"Bearer {token}"
    with github_app.client() as http:
        reply = http.get(f"/repos/{repo.full_name}/commits/{repo.branch}", headers=headers)
    if reply.status_code == 304:
        return None, repo.etag
    if reply.status_code in (404, 422):
        raise WatchError(f"GitHub has no branch {repo.branch} in {repo.full_name} (or it cannot be read)")
    reply.raise_for_status()
    return reply.text.strip(), reply.headers.get("ETag")


def clone_url(full_name: str) -> str:
    return f"https://github.com/{full_name}.git"


def git(*args: str) -> None:
    result = subprocess.run(["git", *args], capture_output=True, text=True, timeout=GIT_TIMEOUT,
                            env={**os.environ, "GIT_TERMINAL_PROMPT": "0"})  # never wait for a password
    if result.returncode != 0:
        raise WatchError(f"git could not get the code: {result.stderr.strip()[:300]}")


def update_copy(full_name: str, token: str | None) -> str:
    """Clone the repository the first time, then only fetch what is new. Returns the folder."""
    path = repo_path(full_name)
    auth = []
    if token:
        basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        auth = ["-c", f"http.https://github.com/.extraheader=AUTHORIZATION: basic {basic}"]
    if os.path.isdir(os.path.join(path, ".git")):
        git(*auth, "-C", path, "fetch", "--quiet", "--prune", "origin")
    else:
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        git(*auth, "clone", "--quiet", clone_url(full_name), path)
    return path


def commits_since(full_name: str, old: str, new: str) -> int:
    """How many commits the branch moved on from `old` to `new` (a merged pull request counts as one).
    0 if git cannot tell, for example after a force push."""
    done = subprocess.run(["git", "-C", repo_path(full_name), "rev-list", "--count", "--first-parent", f"{old}..{new}"],
                          capture_output=True, text=True, timeout=GIT_TIMEOUT)
    return int(done.stdout) if done.returncode == 0 else 0


def poll_one(db: Session, repo: Repository) -> int:
    """Check one repository. Returns 1 if a RUN job was added, else 0."""
    token = token_for(repo.full_name)
    sha, etag = latest_commit(repo, token)
    repo.missing_on_github = False  # GitHub answered, so it is there
    never_loaded = past_cases.last_load(db, repo.id) is None
    if sha is None or sha == repo.last_checked_sha:
        repo.etag = etag
        if never_loaded:  # connected before past cases loaded by themselves
            past_cases.queue_load(db, repo.id)
        db.commit()
        return 0
    update_copy(repo.full_name, token)  # the worker needs the new commit in the local copy
    db.add(Job(kind=JobKind.RUN, payload={"repo_id": repo.id, "sha": sha}))
    if never_loaded:
        past_cases.queue_load(db, repo.id)
    elif repo.last_checked_sha and commits_since(repo.full_name, repo.last_checked_sha, sha) > 1:
        past_cases.queue_load(db, repo.id, since=repo.last_checked_sha)  # the commits in between were not tested
    repo.last_checked_sha, repo.etag = sha, etag  # saved together with the job, so a push is never lost
    db.commit()
    log.info("new commit %s on %s %s", sha[:8], repo.full_name, repo.branch)
    return 1


def poll_all(db: Session) -> int:
    """Check every connected repository once. Return the number of RUN jobs created."""
    created = 0
    for repo_id in db.scalars(select(Repository.id).order_by(Repository.id)).all():
        wait, not_before = _waits.get(repo_id, (0, 0))
        if time.monotonic() < not_before:
            continue  # still waiting after an earlier failure
        repo = db.get(Repository, repo_id)
        if repo is None:
            continue  # removed on the website a moment ago
        full_name = repo.full_name
        try:
            created += poll_one(db, repo)
            _waits.pop(repo_id, None)
        except StaleDataError:
            db.rollback()  # removed on the website while we were checking it
        except (httpx.HTTPError, github_app.GitHubAppError, WatchError, subprocess.SubprocessError) as exc:
            db.rollback()
            wait = min(max(wait * 2, FIRST_WAIT), MAX_WAIT)
            _waits[repo_id] = (wait, time.monotonic() + wait)
            _tokens.pop(full_name, None)  # the token may be the problem: get a new one next time
            if isinstance(exc, github_app.RepositoryNotFound):  # The web pages will offer to remove it
                db.execute(update(Repository).where(Repository.id == repo_id).values(missing_on_github=True))
                db.commit()
            log.warning("watcher: %s: %s (next try in %d min)", full_name, exc, wait // 60)
    return created
