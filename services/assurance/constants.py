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
# Working-kit pins for wave 2. Planning Studio drafts stay unchanged.
PINNED_SA002_SHA256 = (
    "5556cd40efca88b4b7920a881db70b94bf00721515c8be4e0231b64cece82e92"
)
PINNED_SA004_SHA256 = (
    "fb1370d313ac9859c7846a32c552c5cfa1e02923015b9625a930616815574e6a"
)
# Working-kit pins for wave 3. SA-003 pins the Planning Studio draft.
# SA-005 and SA-006 pin worktree working drafts because Planning Studio has none.
PINNED_SA003_SHA256 = (
    "ff4569ae1651f06c41516ee03880af0e92616f7bd331b261d1ddfcce6f5ca2f7"
)
PINNED_SA005_SHA256 = (
    "10dd73db5c87d52a9fdf339b2077ba7ceaae8c48110db1c4e206d0f920d84588"
)
PINNED_SA006_SHA256 = (
    "edd3a9fa8c19b784771909c298cb4eb0f0606b8bc7ba2dab4f0cf0dc0159f5d6"
)
# Working-kit pins for wave 4. Planning Studio has no scenario drafts for these rows.
PINNED_SA007_SHA256 = (
    "b857cb69a8d7f14edaa82349225eda0ed370a76616e7b4e7fe68aa7096ce545b"
)
PINNED_SA008_SHA256 = (
    "9b742c911839e204bfe5c6ba921badce24d5f5c114b495c5d2130fbe14077474"
)
PINNED_SA009_SHA256 = (
    "cdc9d67ce89a370aab2fb3740ccca6ce799fd6be50869f16aeced52068edf0dd"
)
PINNED_SA010_SHA256 = (
    "9b90eadeee100ed0722e29638265df80c3721bee42a751af2c2d44359cbd70d4"
)
PINNED_SA011_SHA256 = (
    "bf736805ad90e138d09af0453d37f21db9c587ac7b30559ca61e4085014db890"
)
ADMITTED_EDITIONS = {
    "SA-001": {2: PINNED_SCENARIO_SHA256},
    "SA-002": {1: PINNED_SA002_SHA256},
    "SA-003": {1: PINNED_SA003_SHA256},
    "SA-004": {1: PINNED_SA004_SHA256},
    "SA-005": {1: PINNED_SA005_SHA256},
    "SA-006": {1: PINNED_SA006_SHA256},
    "SA-007": {1: PINNED_SA007_SHA256},
    "SA-008": {1: PINNED_SA008_SHA256},
    "SA-009": {1: PINNED_SA009_SHA256},
    "SA-010": {1: PINNED_SA010_SHA256},
    "SA-011": {1: PINNED_SA011_SHA256},
}
PINNED_DIGESTS = frozenset(
    digest for editions in ADMITTED_EDITIONS.values() for digest in editions.values()
)


def admitted_digest(scenario, edition):
    editions = ADMITTED_EDITIONS.get(scenario)
    if not editions:
        return None
    return editions.get(edition)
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
