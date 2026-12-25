"""Fixed values used in more than one module. Use these names, never typed strings."""


class CaseState:
    DETECTED = "DETECTED"
    TRIAGING = "TRIAGING"
    FLAKY = "FLAKY"
    ENV_DRIFT = "ENV_DRIFT"
    CONFIRMED = "CONFIRMED"
    BISECTING = "BISECTING"
    CULPRIT_FOUND = "CULPRIT_FOUND"
    INCONCLUSIVE = "INCONCLUSIVE"
    EXPLAINING = "EXPLAINING"
    NOTIFYING = "NOTIFYING"
    NOTIFIED = "NOTIFIED"
    NOTIFY_FAILED = "NOTIFY_FAILED"
    FIXED = "FIXED"
    TEST_REMOVED = "TEST_REMOVED"
    ERROR = "ERROR"

    # States where the pipeline has nothing more to do until a later push
    FINISHED = {FLAKY, ENV_DRIFT, INCONCLUSIVE, NOTIFIED, NOTIFY_FAILED, FIXED, TEST_REMOVED, ERROR}

    # A case in one of these states no longer tracks its test, so the same test may get a new case.
    # Every other state counts as open. Used by the worker and by the Report Regression screen.
    NOT_OPEN = {FIXED, TEST_REMOVED, ERROR, FLAKY, ENV_DRIFT}


class TriageResult:
    REAL = "REAL"
    FLAKY = "FLAKY"
    ENV_DRIFT = "ENV_DRIFT"


class JobState:
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


class JobKind:
    RUN = "RUN"          # run the tests on a new push
    MANUAL = "MANUAL"    # a student reported a regression (Report Regression screen)
    HISTORY = "HISTORY"  # look through past commits for cases ("Load past cases")


class EvidenceLevel:
    VERIFIED = "verified"
    SUPPORTED = "supported"
    UNVERIFIED = "unverified"
    FACTS_ONLY = "facts_only"


BUG_TYPES = [
    "condition_changed",
    "none_check_removed",
    "off_by_one",
    "wrong_calculation",
    "signature_mismatch",
    "return_value_changed",
    "error_handling_changed",
    "dependency_config",
    "other",
]
