"""Fixed codes and schema identifiers. Messages never carry turn text."""
from __future__ import annotations

SCHEMA_NAME = "minimoi.grok-build-record"
SCHEMA_VERSION = "minimoi.grok-build-record/1"
ALLOWLIST_SCHEMA = "minimoi.grok-build-allowlist/1"
STATUS_SCHEMA = "minimoi.grok-build-status/1"
SUPPRESSION_SCHEMA = "minimoi.grok-build-suppression/1"
POLICY_VERSION = "grok-build-select-v1"

SCHEMA_MISMATCH = "schema_mismatch"
BAD_EXPORT = "bad_export"
FORBIDDEN_PAYLOAD = "forbidden_payload"
UNKNOWN_KIND = "unknown_kind"
SOURCE_OVER_CEILING = "source_over_ceiling"
NORMALIZED_TOO_LARGE = "normalized_too_large"
OVERSIZED_LINE = "oversized_line"
DISK_LOW = "disk_low"
UNSTABLE = "unstable"
READ_FAILED = "read_failed"
NEVER_COPY = "never_copy"
SYMLINK_ESCAPE = "symlink_escape"
NOT_REGULAR = "not_regular"
UNLISTED_WORKSPACE = "unlisted_workspace"
UNLISTED_PROJECT = "unlisted_project"
HELD_OTHER_PERSON = "held_other_person"
STALE_SHORTER_SNAPSHOT = "stale_shorter_snapshot"
STREAM_EXPIRED = "stream_expired"
CONFLICTING_REVISION = "conflicting_revision"
SUPPRESSED = "suppressed"
IDENTITY_MISMATCH = "identity_mismatch"
UNKNOWN_FORMAT = "unknown_format"      # a transcript whose shape is not the contract this collector reads: held, never guessed at
CLOUD_ROUTE_UNVERIFIED = "cloud_route_unverified"
TASK_ROUTE_UNVERIFIED = "task_route_unverified"
SIDE_CHATS_UNVERIFIED = "side_chats_unverified"
UNSTABLE_READ = "unstable"
INTERRUPTED_WRITE = "interrupted_write"
ALLOWLIST_INVALID = "allowlist_invalid"
EXPORT_ROOT_UNSAFE = "export_root_unsafe"
CAPTURE_LIMIT_INVALID = "capture_limit_invalid"
OK = "ok"
WARN = "warn"
FAILED = "failed"
DRY_RUN = "dry_run"

KINDS = frozenset({"conversation", "document", "task", "work_note", "project"})
CHAIR = "Grok Build"
PROVIDER = "grok-build"
FIDELITIES = frozenset({"verbatim", "agent_summary", "reported", "unknown"})
SPEAKERS = frozenset({"human", "assistant", "system", "coordination", "reported", "unverified"})
ROUTES = (
    "local_transcript",
    "session_metadata",
    "store_mirror",
    "results",
    "task_snapshot",
    "simulated_cloud",
    "cloud_inventory",
    "cloud_conversations",
    "side_chats",
)

DEFAULT_NEVER_COPY = (
    "**/.sync/**",
    ".sync",
    "**/*sqlite*",
    "*sqlite*",
    "**/*secret*",
    "*secret*",
    "**/*credential*",
    "*credential*",
    "**/*key*",
    "*key*",
    "**/*cookie*",
    "*cookie*",
    "**/*token*",
    "*token*",
    ".env",
    ".env*",
    "**/.env",
    "**/.env*",
)
