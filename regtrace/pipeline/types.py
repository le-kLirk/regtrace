"""The data passed between pipeline steps. Every step depends on these shapes.

"""
from dataclasses import dataclass, field


@dataclass
class RunResult:
    """Returned by runner.run_tests()."""
    status: str                                   # "ok", "build_error" or "timeout"
    results: dict[str, str] = field(default_factory=dict)  # {"tests/test_fines.py::test_one_day_late": "failed", ...}
    env_image: str | None = None
    duration: float = 0.0                         # seconds
    details: dict[str, dict] = field(default_factory=dict)  # per failed test: {"message":..., "traceback":[...]}

    def failed(self) -> set[str]:
        return {t for t, r in self.results.items() if r in ("failed", "error")}

    def passed(self) -> set[str]:
        return {t for t, r in self.results.items() if r == "passed"}


@dataclass
class BisectResult:
    """Returned by bisector.bisect()."""
    culprit: str | None                           # guilty commit SHA, or None if it could not be found
    confirmed: bool = False                       # culprit fails 3/3 and its parent passes 3/3
    skipped: list[str] = field(default_factory=list)  # commits that could not be tested (exit 125)
    author_email: str | None = None
    author_name: str | None = None


@dataclass
class Bundle:
    """Evidence for the AI, returned by context.build_context()."""
    parts: dict[str, str] = field(default_factory=dict)  # "failure", "diff", "functions", "test", "call_path"
    tokens: int = 0
    dropped: list[str] = field(default_factory=list)      # parts removed to fit the token limit
    names: set[str] = field(default_factory=set)          # every function/file name in the evidence


@dataclass
class Explanation:
    """Returned by explainer.explain(). Matches the JSON answer format in prompts/explain_v1.txt."""
    bug_type: str
    explanation: str
    suspect_function: str
    evidence_used: list[str] = field(default_factory=list)
    not_sure: bool = False


@dataclass
class Verdict:
    """Returned by verifier.verify()."""
    level: str                                    # see states.EvidenceLevel
    checks: dict[str, bool] = field(default_factory=dict)
    explanation: Explanation | None = None        # None means facts only (the AI answer was dropped)


@dataclass
class NotifyResult:
    """Returned by notifier.notify()."""
    sent: bool
    message_id: str | None = None
    error: str | None = None
