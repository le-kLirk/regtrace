"""Fill the database with sample data so every screen has something to show.

Run:  python -m regtrace.seed
Then sign in at /dev/login as "ali" (team leader) or "mei" (member).
Running it again does nothing if the sample team already exists.
"""
from datetime import datetime, timedelta, timezone

from sqlalchemy import select

from regtrace.db import SessionLocal
from regtrace.models import CaseStep, Membership, Notification, RegressionCase, Repository, Team, TestRun, User
from regtrace.states import CaseState, EvidenceLevel

T = "tests/test_fines.py::"


def seed(db) -> bool:
    if db.scalars(select(Team).where(Team.name == "Sample Team")).first():
        return False
    now = datetime.now(timezone.utc)
    ali = User(github_id=-1, login="ali", discord_user_id="100000000000000001", commit_emails=["ali@example.com"])
    mei = User(github_id=-2, login="mei", discord_user_id="100000000000000002", commit_emails=["mei@example.com"])
    db.add_all([ali, mei])
    db.flush()
    team = Team(name="Sample Team", leader_id=ali.id, tagging_enabled=True)
    db.add(team)
    db.flush()
    db.add_all([Membership(user_id=ali.id, team_id=team.id, role="leader"),
                Membership(user_id=mei.id, team_id=team.id, role="member")])
    repo = Repository(team_id=team.id, full_name="sample-team/library-app", branch="main", last_checked_sha="c" * 40)
    db.add(repo)
    db.flush()

    db.add_all([
        TestRun(repo_id=repo.id, commit_sha="a" * 40, status="ok", duration=12.5,
                results={T + "test_fine_one_day_late": "passed", T + "test_no_fine_on_time": "passed"}),
        TestRun(repo_id=repo.id, commit_sha="c" * 40, status="ok", duration=13.1,
                results={T + "test_fine_one_day_late": "failed", T + "test_no_fine_on_time": "passed"}),
    ])

    notified = RegressionCase(
        repo_id=repo.id, good_sha="a" * 40, bad_sha="c" * 40, test_ids=[T + "test_fine_one_day_late"],
        state=CaseState.NOTIFIED, culprit_sha="b" * 40, author_id=ali.id, author_email="ali@example.com",
        bug_type="condition_changed", bug_type_source="rule", evidence_level=EvidenceLevel.SUPPORTED,
        explanation="The condition in calculate_fine() changed from days_late > 0 to days_late > 1, "
                    "so a book returned one day late is no longer fined. The test expects RM0.50.",
        suspect_function="calculate_fine", opened_at=now - timedelta(hours=3),
        commit_message="Only fine books more than one day late")
    fixed = RegressionCase(
        repo_id=repo.id, good_sha="1" * 40, bad_sha="3" * 40, test_ids=[T + "test_member_limit"],
        state=CaseState.FIXED, culprit_sha="2" * 40, author_id=mei.id, author_email="mei@example.com",
        bug_type="off_by_one", bug_type_source="rule", evidence_level=EvidenceLevel.SUPPORTED,
        explanation="range(1, limit) stops one item early, so a member can borrow only 4 books instead of 5.",
        suspect_function="can_borrow", opened_at=now - timedelta(days=2), fixed_at=now - timedelta(days=1))
    flaky = RegressionCase(
        repo_id=repo.id, good_sha="4" * 40, bad_sha="5" * 40, test_ids=[T + "test_due_date_today"],
        state=CaseState.FLAKY, opened_at=now - timedelta(days=1))
    db.add_all([notified, fixed, flaky])
    db.flush()

    opened = notified.opened_at

    def step(case, name, seconds_after, output=None, error=None):
        """A step that finished `seconds_after` the case was opened, like the worker saves it."""
        return CaseStep(case_id=case.id, step_name=name, output=output, error=error,
                        started_at=opened, finished_at=opened + timedelta(seconds=seconds_after))

    test = T + "test_fine_one_day_late"
    db.add_all([
        step(notified, "detect", 2, {"failures": {test: {"message": "AssertionError: assert 0.0 == 0.5"}}}),
        step(notified, "triage", 12, {"result": "REAL", "tests": {test: "REAL"}}),
        step(notified, "bisect", 19, {"culprit": "b" * 40, "confirmed": True, "skipped": [],
                                      "author_email": "ali@example.com", "author_name": "Ali"}),
        step(notified, "context", 20, {"tokens": 1262, "dropped": [],
                                       "parts": ["failure", "call_path", "diff", "functions", "test"]}),
        step(notified, "rules", 20, {"bug_type": "condition_changed"}),
        step(notified, "explain", 28, {"bug_type": "condition_changed", "suspect_function": "calculate_fine",
                                       "explanation": notified.explanation, "not_sure": False}),
        step(notified, "verify", 28, {"level": "supported", "checks": {
            "format": True, "names_exist": True, "rule_agrees": True, "safe_text": True, "sure": True}}),
        step(notified, "notify", 29, {"sent": True, "message_id": "sample", "error": None}),
        CaseStep(case_id=flaky.id, step_name="triage", output={"result": "FLAKY"}, finished_at=now),
        Notification(case_id=notified.id, status="sent", message_id="sample", attempts=1),
    ])
    db.commit()
    return True


if __name__ == "__main__":
    with SessionLocal() as session:
        print("Sample data added." if seed(session) else "Sample data already there.")
