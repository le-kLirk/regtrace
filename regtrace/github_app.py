"""Talking to GitHub as our GitHub App "RegTrace" (read-only).

The app proves who it is with its private key (secrets/github-app.pem):
1. app_jwt() makes a short JSON Web Token signed with the key (valid 9 minutes).
2. With that, we ask GitHub for an installation token for one repository. This works only if the app
   is installed on that repository. The token can read the code and lasts one hour.
Used by the Connect Repository screen and later by the watcher for `git fetch`.
"""
import time
from pathlib import Path

import httpx
import jwt

from regtrace.config import settings

API = "https://api.github.com"
HEADERS = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}


class GitHubAppError(Exception):
    """A problem the user can fix, with a message to show them."""


class RepositoryNotFound(GitHubAppError):
    """GitHub has no such repository for our app: deleted, renamed, or the app is not installed on it."""


def client() -> httpx.Client:
    """Tests replace this with a client that has a fake GitHub behind it."""
    return httpx.Client(base_url=API, headers=HEADERS, timeout=10)


def app_jwt() -> str:
    key_path = Path(settings.github_app_private_key_path)
    if not settings.github_app_id or not key_path.exists():
        raise GitHubAppError("The GitHub App is not set up: GITHUB_APP_ID or the private key file is missing.")
    now = int(time.time())
    # iat is 60 s in the past in case this computer's clock is a little ahead of GitHub's
    claims = {"iat": now - 60, "exp": now + 9 * 60, "iss": settings.github_app_id}
    return jwt.encode(claims, key_path.read_text(), algorithm="RS256")


def installation_token(full_name: str) -> str:
    """A read-only token for one repository. GitHubAppError if the app is not installed on it."""
    with client() as http:
        app_auth = {"Authorization": f"Bearer {app_jwt()}"}
        reply = http.get(f"/repos/{full_name}/installation", headers=app_auth)
        if reply.status_code == 404:
            raise RepositoryNotFound(
                f"RegTrace cannot read {full_name}. Check the name, then install the GitHub App "
                "\"RegTrace\" on this repository and try again.")
        reply.raise_for_status()
        reply = http.post(f"/app/installations/{reply.json()['id']}/access_tokens", headers=app_auth)
        reply.raise_for_status()
        return reply.json()["token"]


def check_repository(full_name: str, branch: str) -> list[dict]:
    """Check the app can read the repository and the branch exists.

    Returns the contributors as [{"id": 123, "login": "name"}, ...] (people only, no bots).
    """
    token = installation_token(full_name)
    with client() as http:
        auth = {"Authorization": f"Bearer {token}"}
        if http.get(f"/repos/{full_name}/branches/{branch}", headers=auth).status_code == 404:
            raise GitHubAppError(f"{full_name} has no branch called {branch}.")
        reply = http.get(f"/repos/{full_name}/contributors", headers=auth, params={"per_page": 100})
        reply.raise_for_status()
        people = reply.json() if reply.status_code == 200 else []  # 204 = no commits yet
        return [{"id": p["id"], "login": p["login"]} for p in people if p.get("type") == "User"]
