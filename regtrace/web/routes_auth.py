"""Login screen and GitHub sign-in.

How "Sign in with GitHub" works (the OAuth web flow of our GitHub App):
1. /auth/github sends the browser to GitHub with our client ID and a random `state`.
2. The user clicks Authorize on GitHub. GitHub sends the browser back to /auth/github/callback
   with a one-time `code` and the same `state`.
3. We check `state` (so nobody can fake the return trip), swap the code for a user token,
   read the user's GitHub ID and login name, and create or update the User row.
The token is only used once to read who the user is. It is not saved.
"""
import secrets
import zlib
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from regtrace.config import settings
from regtrace.db import get_db
from regtrace.models import User
from regtrace.web.deps import current_user_or_none, render

router = APIRouter()

AUTHORIZE_URL = "https://github.com/login/oauth/authorize"
TOKEN_URL = "https://github.com/login/oauth/access_token"
USER_URL = "https://api.github.com/user"


def callback_url() -> str:
    return settings.base_url.rstrip("/") + "/auth/github/callback"


def back_to_login(message: str) -> RedirectResponse:
    return RedirectResponse("/login?" + urlencode({"msg": message}), status_code=303)


def exchange_code(code: str) -> str | None:
    """Swap the one-time code from GitHub for a user token. None if GitHub says no."""
    reply = httpx.post(TOKEN_URL, headers={"Accept": "application/json"}, timeout=10, data={
        "client_id": settings.github_client_id,
        "client_secret": settings.github_client_secret,
        "code": code,
        "redirect_uri": callback_url(),
    })
    reply.raise_for_status()
    return reply.json().get("access_token")


def github_user(token: str) -> dict:
    """{"id": 123, "login": "name", ...} of the signed-in GitHub user."""
    reply = httpx.get(USER_URL, timeout=10, headers={
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})
    reply.raise_for_status()
    return reply.json()


@router.get("/login")
def login_page(request: Request, user=Depends(current_user_or_none)):
    return render(request, "login.html", user, dev_login=settings.dev_login)


@router.get("/auth/github")
def github_start(request: Request):
    if not settings.github_client_id:
        return back_to_login("GitHub sign-in is not set up: GITHUB_CLIENT_ID is missing in .env")
    state = secrets.token_urlsafe(16)
    request.session["oauth_state"] = state
    query = urlencode({"client_id": settings.github_client_id, "redirect_uri": callback_url(), "state": state})
    return RedirectResponse(f"{AUTHORIZE_URL}?{query}", status_code=303)


@router.get("/auth/github/callback")
def github_callback(request: Request, code: str = "", state: str = "", error: str = "",
                    db: Session = Depends(get_db)):
    expected = request.session.pop("oauth_state", None)
    if error:  # e.g. "access_denied" when the user clicks Cancel on GitHub
        return back_to_login("Sign-in was cancelled.")
    if not code or not expected or not secrets.compare_digest(state, expected):
        return back_to_login("Sign-in expired or was not started here. Please try again.")
    try:
        token = exchange_code(code)
        if not token:
            return back_to_login("GitHub did not accept the sign-in. Please try again.")
        account = github_user(token)
    except httpx.HTTPError:
        return back_to_login("Could not reach GitHub. Please try again.")

    user = db.scalars(select(User).where(User.github_id == account["id"])).first()
    if user is None:
        user = User(github_id=account["id"], login=account["login"], commit_emails=[])
        db.add(user)
    else:
        user.login = account["login"]  # people can rename their GitHub account
    db.commit()

    request.session.clear()  # start a fresh session for the signed-in user
    request.session["user_id"] = user.id
    return RedirectResponse("/cases", status_code=303)


@router.get("/logout")
def logout(request: Request):
    request.session.clear()
    return RedirectResponse("/login", status_code=303)


# ---- Development only: sign in as any name without GitHub, so screens can be tested early.
# Turned off when DEV_LOGIN=false in .env: anyone could sign in as any user.

@router.get("/dev/login")
def dev_login_page(request: Request, user=Depends(current_user_or_none)):
    if not settings.dev_login:
        raise HTTPException(404)
    return render(request, "dev_login.html", user)


@router.post("/dev/login")
def dev_login(request: Request, login: str = Form(...), db: Session = Depends(get_db)):
    if not settings.dev_login:
        raise HTTPException(404)
    user = db.scalars(select(User).where(User.login == login)).first()
    if user is None:
        fake_github_id = -int(zlib.crc32(login.encode()))  # negative ids never clash with real GitHub ids
        user = User(github_id=fake_github_id, login=login, commit_emails=[])
        db.add(user)
        db.commit()
    request.session["user_id"] = user.id
    return RedirectResponse("/cases", status_code=303)
