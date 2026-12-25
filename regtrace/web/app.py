"""The web app. Start it with:  uvicorn regtrace.web.app:app --reload

Screens and their files:
    Input:   Login, Connect Repository, Team Settings, Profile      (routes_auth.py, routes_team.py)
             Report Regression                                       (routes_report.py)
    Enquiry: Regression Cases, Case Detail, Dashboard                (routes_cases.py)
    Shared page layout                                               (templates/base.html)
"""
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from regtrace.config import settings
from regtrace.web import routes_auth, routes_cases, routes_report, routes_team
from regtrace.web.deps import LoginRequired

app = FastAPI(title="Regression Tracing System")
app.add_middleware(SessionMiddleware, secret_key=settings.secret_key, same_site="lax")
app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")

app.include_router(routes_auth.router)
app.include_router(routes_team.router)
app.include_router(routes_report.router)
app.include_router(routes_cases.router)


@app.exception_handler(LoginRequired)
async def login_required(request: Request, exc: LoginRequired):
    return RedirectResponse("/login", status_code=303)


@app.get("/")
def home(request: Request):
    return RedirectResponse("/cases" if request.session.get("user_id") else "/login", status_code=303)


@app.get("/health")
def health():
    return {"status": "ok"}
