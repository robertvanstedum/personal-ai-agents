"""Explicit allowlist. Selection is by id and path, never by title."""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from core.grok_build_capture.codes import (
    ALLOWLIST_INVALID,
    ALLOWLIST_SCHEMA,
    DEFAULT_NEVER_COPY,
    POLICY_VERSION,
)
from core.grok_build_capture.identity import normalize_uuid
from core.grok_build_capture.limits import max_line_bytes, max_normalized_bytes, source_ceiling
from core.grok_build_capture.safe_fs import read_json


class AllowlistError(ValueError):
    def __init__(self, code: str = ALLOWLIST_INVALID):
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class Allowlist:
    project_id: str
    workspace: Path
    transcript_root: Path
    session_metadata_root: Path | None
    store_files_root: Path | None
    results_root: Path | None
    task_snapshot_root: Path | None
    simulated_cloud_root: Path | None
    export_root: Path
    trusted_owner_ids: tuple[str, ...]
    never_copy: tuple[str, ...]
    routes: tuple[str, ...]
    min_free_bytes: int
    source_ceiling_bytes: int
    max_normalized_bytes: int
    max_line_bytes: int
    policy_version: str = POLICY_VERSION

    def fingerprint(self) -> str:
        doc = {
            "kind": "grok-build",
            "project": self.project_id,
            "workspace": str(self.workspace),
            "transcript_root": str(self.transcript_root),
            "session_metadata_root": str(self.session_metadata_root) if self.session_metadata_root else None,
            "store_files_root": str(self.store_files_root) if self.store_files_root else None,
            "results_root": str(self.results_root) if self.results_root else None,
            "task_snapshot_root": str(self.task_snapshot_root) if self.task_snapshot_root else None,
            "simulated_cloud_root": str(self.simulated_cloud_root) if self.simulated_cloud_root else None,
            "routes": sorted(self.routes),
            "never_copy": sorted(self.never_copy),
            "trusted_owner_ids": sorted(self.trusted_owner_ids),
            "policy": self.policy_version,
        }
        return hashlib.sha256(json.dumps(doc, sort_keys=True).encode()).hexdigest()


def _path(value, *, required: bool) -> Path | None:
    if value in (None, ""):
        if required:
            raise AllowlistError()
        return None
    if not isinstance(value, str):
        raise AllowlistError()
    path = Path(value).expanduser()
    try:
        return path.resolve()
    except OSError:
        return path


def load_allowlist(path: Path) -> Allowlist:
    doc = read_json(path)
    if not isinstance(doc, dict) or doc.get("schema") != ALLOWLIST_SCHEMA:
        raise AllowlistError()
    project = normalize_uuid(doc.get("project_id"))
    if not project:
        raise AllowlistError()
    routes = doc.get("routes") or [
        "local_transcript", "session_metadata", "store_mirror", "results",
    ]
    if not isinstance(routes, list) or not all(isinstance(x, str) for x in routes):
        raise AllowlistError()
    never = doc.get("never_copy")
    if never is None:
        never_copy = DEFAULT_NEVER_COPY
    elif isinstance(never, list) and all(isinstance(x, str) for x in never):
        never_copy = tuple(dict.fromkeys([*DEFAULT_NEVER_COPY, *never]))
    else:
        raise AllowlistError()
    owners = doc.get("trusted_owner_ids") or ["owner"]
    if not isinstance(owners, list) or not all(isinstance(x, str) for x in owners):
        raise AllowlistError()
    ceiling = source_ceiling(doc.get("source_ceiling_bytes"))
    normalized = max_normalized_bytes(doc.get("max_normalized_bytes"))
    line = max_line_bytes(doc.get("max_line_bytes"))
    if ceiling is None or normalized is None or line is None:
        raise AllowlistError()
    min_free = doc.get("min_free_bytes", 0)
    if type(min_free) is not int or min_free < 0:
        raise AllowlistError()
    return Allowlist(
        project_id=project,
        workspace=_path(doc.get("workspace"), required=True),
        transcript_root=_path(doc.get("transcript_root"), required=True),
        session_metadata_root=_path(doc.get("session_metadata_root"), required=False),
        store_files_root=_path(doc.get("store_files_root"), required=False),
        results_root=_path(doc.get("results_root"), required=False),
        task_snapshot_root=_path(doc.get("task_snapshot_root"), required=False),
        simulated_cloud_root=_path(doc.get("simulated_cloud_root"), required=False),
        export_root=_path(doc.get("export_root"), required=True),
        trusted_owner_ids=tuple(owners),
        never_copy=never_copy,
        routes=tuple(routes),
        min_free_bytes=min_free,
        source_ceiling_bytes=ceiling,
        max_normalized_bytes=normalized,
        max_line_bytes=line,
        policy_version=str(doc.get("policy_version") or POLICY_VERSION),
    )


def export_root_is_safe(cfg: Allowlist) -> bool:
    export = cfg.export_root.resolve() if cfg.export_root.exists() else cfg.export_root
    blocked = [
        cfg.workspace, cfg.transcript_root, cfg.session_metadata_root, cfg.store_files_root,
        cfg.results_root, cfg.task_snapshot_root, cfg.simulated_cloud_root,
    ]
    for root in blocked:
        if root is None:
            continue
        try:
            resolved = root.resolve() if root.exists() else root
            export.relative_to(resolved)
            return False
        except ValueError:
            continue
        except OSError:
            continue
    parts = {p.lower() for p in Path(export).parts}
    if ".sync" in parts or "planning-studio" in parts:
        return False
    return True
