"""Pinned limits and identity for the sealed offline checker."""

SERVICE_VERSION = "1.0.0-offline"
WORKER_VERSION = "1.1.0-offline"
JUDGE_ROLE = "minimoi-assurance-judge"
RUN_SCHEMA = "assurance.run/1"
REQUEST_SCHEMA = "assurance.request/1"
CASE_SCHEMA = "assurance.case/1"
SCENARIO_ID = "SA-001"
SCENARIO_EDITION = 2
# Independently pinned SA-001 edition 2 digest from the owner specification.
PINNED_SCENARIO_SHA256 = (
    "d5d787e526a1f9af497236cef29dc69aa70b786aff490ff9db6e0d7c505a2fc9"
)
MAX_INPUT_BYTES = 1048576
MAX_OBSERVATIONS = 64
MAX_SIMULATED_S = 300
MAX_WALL_S = 30
DEFAULT_CUTOFF_S = 120
SEALED_ENVIRONMENT = "sealed"
NOTE_ID_PREFIX = "reqres-"
RELEASE_ACTIONS = frozenset({"release_now", "release", "release-now"})
HOLD_ACTIONS = frozenset({"hold"})
UNKNOWN_STAGES = ("serving", "display", "acknowledgment")
GRADES = ("pass", "fail", "insufficient_evidence", "pending_review")
MAX_INBOX_OPEN = 8
MAX_CHANNEL_BYTES = 65536
SOCKET_NAME = "control.sock"
INBOX_DIRNAME = "inbox"
RUNS_DIRNAME = "runs"
PROGRESS_NAME = "progress.json"
WORKER_LOCK_NAME = "worker.lock"
INBOX_LOCK_NAME = "inbox.lock"
ALLOWED_ORIGINS = frozenset({"ad_hoc", "plan"})
FORBIDDEN_REQUEST_FIELDS = frozenset({
    "path",
    "case",
    "case_path",
    "command",
    "cmd",
    "credentials",
    "credential",
    "endpoint",
    "url",
    "model",
    "api_key",
    "token",
    "library",
    "gateway",
})
JUDGE_DEADLINE_S = 5
FIXTURE_ID_PATTERN = r"^[a-z0-9][a-z0-9-]{0,31}$"
