"""Database tables. See docs/ERD.md for the diagram.

Anyone who needs a new column adds it here AND creates a new Alembic migration:
    alembic revision --autogenerate -m "add <column>"
"""
from datetime import datetime, timezone

from sqlalchemy import (JSON, BigInteger, Boolean, DateTime, Float, ForeignKey, Integer, String, Text,
                        UniqueConstraint, event, false, func, select)
from sqlalchemy.orm import Mapped, Session, mapped_column, object_session, relationship

from regtrace.db import Base
from regtrace.states import CaseState, JobState


def now():
    return datetime.now(timezone.utc)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    github_id: Mapped[int] = mapped_column(BigInteger, unique=True)
    login: Mapped[str] = mapped_column(String(100))
    discord_user_id: Mapped[str | None] = mapped_column(String(40))
    commit_emails: Mapped[list] = mapped_column(JSON, default=list)
    # The team (= repository) the sidebar has open. No foreign key: teams already point to users (the leader).
    selected_team_id: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)

    memberships: Mapped[list["Membership"]] = relationship(back_populates="user")

    def teams(self) -> list["Team"]:
        """Every team the user is in, the one connected first on top. Each team has one repository.
        Asks the database each time, so a team joined a moment ago is never missing."""
        session = object_session(self)
        if session is None or self.id is None:
            return []
        return list(session.scalars(select(Team).join(Membership, Membership.team_id == Team.id)
                                    .where(Membership.user_id == self.id).order_by(Team.id)))

    def active_team(self) -> "Team | None":
        """The team picked in the sidebar. If none is picked (or the user left it), the first team."""
        teams = self.teams()
        for team in teams:
            if team.id == self.selected_team_id:
                return team
        return teams[0] if teams else None


class Team(Base):
    __tablename__ = "teams"

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    leader_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    webhook_url: Mapped[str | None] = mapped_column(Text)  # encrypted with regtrace.secret_box, never the plain link
    tagging_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)

    memberships: Mapped[list["Membership"]] = relationship(back_populates="team")
    repository: Mapped["Repository | None"] = relationship(back_populates="team", uselist=False)


class Membership(Base):
    __tablename__ = "memberships"
    __table_args__ = (UniqueConstraint("user_id", "team_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"))
    role: Mapped[str] = mapped_column(String(20), default="member")  # "leader" or "member"

    user: Mapped[User] = relationship(back_populates="memberships")
    team: Mapped[Team] = relationship(back_populates="memberships")


class Repository(Base):
    __tablename__ = "repositories"

    id: Mapped[int] = mapped_column(primary_key=True)
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id"), unique=True)  # one repository per team
    full_name: Mapped[str] = mapped_column(String(200))  # e.g. "student/library-app"
    branch: Mapped[str] = mapped_column(String(100), default="main")
    last_checked_sha: Mapped[str | None] = mapped_column(String(40))
    etag: Mapped[str | None] = mapped_column(String(200))
    # Set by the watcher when GitHub no longer has the repository, so the pages can say so
    missing_on_github: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)

    team: Mapped[Team] = relationship(back_populates="repository")


class TestRun(Base):
    __tablename__ = "test_runs"
    __test__ = False  # tell pytest this is not a test class

    id: Mapped[int] = mapped_column(primary_key=True)
    repo_id: Mapped[int] = mapped_column(ForeignKey("repositories.id"))
    commit_sha: Mapped[str] = mapped_column(String(40))
    mode: Mapped[str] = mapped_column(String(20), default="full")  # "full" or "single"
    status: Mapped[str] = mapped_column(String(20))  # "ok", "build_error", "timeout"
    results: Mapped[dict] = mapped_column(JSON, default=dict)  # {test_id: "passed"|"failed"|"skipped"|"error"}
    env_image: Mapped[str | None] = mapped_column(String(200))
    duration: Mapped[float | None] = mapped_column(Float)  # seconds
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class RegressionCase(Base):
    __tablename__ = "cases"
    __table_args__ = (UniqueConstraint("repo_id", "number", name="uq_cases_repo_number"),)

    id: Mapped[int] = mapped_column(primary_key=True)  # one counter for all repositories: used in web addresses
    repo_id: Mapped[int] = mapped_column(ForeignKey("repositories.id"))
    number: Mapped[int] = mapped_column(Integer)  # 1, 2, 3 ... inside the repository: shown to people
    good_sha: Mapped[str] = mapped_column(String(40))
    bad_sha: Mapped[str] = mapped_column(String(40))
    test_ids: Mapped[list] = mapped_column(JSON, default=list)
    state: Mapped[str] = mapped_column(String(20), default=CaseState.DETECTED)
    culprit_sha: Mapped[str | None] = mapped_column(String(40))
    commit_message: Mapped[str | None] = mapped_column(Text)  # the guilty commit's message
    author_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    author_email: Mapped[str | None] = mapped_column(String(200))
    bug_type: Mapped[str | None] = mapped_column(String(40))
    bug_type_source: Mapped[str | None] = mapped_column(String(10))  # "rule", "ai" or "human"
    evidence_level: Mapped[str | None] = mapped_column(String(20))
    explanation: Mapped[str | None] = mapped_column(Text)
    suspect_function: Mapped[str | None] = mapped_column(String(200))
    error_message: Mapped[str | None] = mapped_column(Text)  # set when state is ERROR
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    fixed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    repository: Mapped[Repository] = relationship()
    author: Mapped[User | None] = relationship()
    steps: Mapped[list["CaseStep"]] = relationship(back_populates="case", order_by="CaseStep.id")


class CaseStep(Base):
    __tablename__ = "case_steps"

    id: Mapped[int] = mapped_column(primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("cases.id"))
    step_name: Mapped[str] = mapped_column(String(40))  # "triage", "bisect", "context", ...
    attempt: Mapped[int] = mapped_column(Integer, default=1)
    output: Mapped[dict | None] = mapped_column(JSON)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(Text)

    case: Mapped[RegressionCase] = relationship(back_populates="steps")


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(20))
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    state: Mapped[str] = mapped_column(String(20), default=JobState.QUEUED)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Notification(Base):
    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(primary_key=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("cases.id"), unique=True)  # one message per case
    channel: Mapped[str] = mapped_column(String(20), default="discord")
    status: Mapped[str] = mapped_column(String(20), default="pending")  # "pending", "sent", "failed"
    message_id: Mapped[str | None] = mapped_column(String(40))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


@event.listens_for(Session, "before_flush")
def give_case_numbers(session, flush_context, instances):
    """Number each new case 1, 2, 3 ... inside its own repository, just before it is saved.
    Code that creates a case (worker, seed, tests) does not have to think about it.
    Several new cases of one repository in the same save get 1, 2, 3 in the order they were added."""
    last = {}  # repository id -> the highest number given so far
    for obj in session.new:
        if not isinstance(obj, RegressionCase) or obj.number is not None:
            continue
        repo_id = obj.repo_id if obj.repo_id is not None else getattr(obj.repository, "id", None)
        if repo_id not in last:
            last[repo_id] = session.scalar(select(func.max(RegressionCase.number))
                                           .where(RegressionCase.repo_id == repo_id)) or 0
        last[repo_id] += 1
        obj.number = last[repo_id]
