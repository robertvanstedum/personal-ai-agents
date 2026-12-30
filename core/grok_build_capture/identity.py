"""Record identity. Titles never select a chat, document or task."""
from __future__ import annotations

import hashlib
import re

UUID_RE = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$"
)
BC_RE = re.compile(
    r"^bc-([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})$"
)


def normalize_uuid(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    m = BC_RE.fullmatch(text)
    if m:
        return m.group(1).lower()
    if UUID_RE.fullmatch(text):
        return text.lower()
    return None


def chat_id(native: object) -> str | None:
    uid = normalize_uuid(native)
    return f"grok-build:chat:{uid}" if uid else None


def project_id(native: object) -> str | None:
    uid = normalize_uuid(native)
    return f"grok-build:project:{uid}" if uid else None


def document_id(project: object, root_kind: str, relative_path: str) -> str | None:
    uid = normalize_uuid(project)
    rel = relative_path.replace("\\", "/").lstrip("/")
    if not uid or not rel or ".." in rel.split("/"):
        return None
    return f"grok-build:{uid}:doc:{root_kind}:{rel}"


def task_id(project: object, key: object) -> str | None:
    uid = normalize_uuid(project)
    if not uid or not isinstance(key, str) or not key.strip():
        return None
    return f"grok-build:{uid}:task:{key.strip()}"


def work_note_id(native: object, n: int = 1) -> str | None:
    uid = normalize_uuid(native)
    return f"grok-build:note:{uid}:{n}" if uid else None


def derived_turn_id(record_id: str, ordinal: int, text: str) -> str:
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
    return f"{record_id}:{ordinal}:{digest}"


def reconcile_chat_ids(local_id: object, cloud_id: object, *,
                       local_project: object = None, cloud_project: object = None,
                       local_workspace: object = None, cloud_workspace: object = None
                       ) -> tuple[str | None, str | None]:
    """Return (chat record id, error code). Merge only with matching identity and project evidence."""
    local_uuid = normalize_uuid(local_id) if local_id else None
    cloud_uuid = normalize_uuid(cloud_id) if cloud_id else None
    if local_id and local_uuid is None:
        return None, "identity_mismatch"
    if cloud_id and cloud_uuid is None:
        return None, "identity_mismatch"
    if local_uuid and cloud_uuid and local_uuid != cloud_uuid:
        return None, "identity_mismatch"
    uid = local_uuid or cloud_uuid
    if not uid:
        return None, "identity_mismatch"
    lp, cp = normalize_uuid(local_project) if local_project else None, normalize_uuid(cloud_project) if cloud_project else None
    if local_project and lp is None:
        return None, "identity_mismatch"
    if cloud_project and cp is None:
        return None, "identity_mismatch"
    if lp and cp and lp != cp:
        return None, "identity_mismatch"
    if local_workspace and cloud_workspace and str(local_workspace) != str(cloud_workspace):
        return None, "identity_mismatch"
    # A cloud id without project evidence cannot join a local chat that has a project.
    if local_uuid and cloud_uuid:
        if not (lp or cp):
            return None, "identity_mismatch"
        if (lp and not cp) or (cp and not lp):
            return None, "identity_mismatch"
    return f"grok-build:chat:{uid}", None


def safe_record_dirname(record_id: str) -> str:
    return hashlib.sha256(record_id.encode("utf-8")).hexdigest()
