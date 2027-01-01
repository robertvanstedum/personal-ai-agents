"""Format-only parser for MiniMoi Grok Build export records.

Accepts a well-formed invented conversation, document or task. Refuses a wrong
schema with ``schema_mismatch``. Does not infer speakers from prose.
"""
from __future__ import annotations

import json
from pathlib import Path

from core.grok_build_capture.codes import (
    BAD_EXPORT,
    CHAIR,
    FIDELITIES,
    FORBIDDEN_PAYLOAD,
    KINDS,
    PROVIDER,
    SCHEMA_MISMATCH,
    SCHEMA_VERSION,
    SPEAKERS,
)
from core.grok_build_capture.scrub import contains_secret, walk_forbidden


class ParseError(ValueError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def _need(ok: bool, code: str = BAD_EXPORT) -> None:
    if not ok:
        raise ParseError(code)


def load_record(source) -> dict:
    if isinstance(source, dict):
        return source
    if isinstance(source, (bytes, bytearray)):
        try:
            doc = json.loads(source.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise ParseError(BAD_EXPORT) from None
    elif isinstance(source, (str, Path)):
        path = Path(source)
        try:
            doc = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError, UnicodeDecodeError):
            raise ParseError(BAD_EXPORT) from None
    else:
        raise ParseError(BAD_EXPORT)
    _need(isinstance(doc, dict))
    return doc


def parse_record(source, *, refuse_forbidden: bool = True) -> dict:
    """Parse one export record. Wrong schema -> ``schema_mismatch``."""
    doc = load_record(source)
    schema = doc.get("schema")
    if schema != SCHEMA_VERSION:
        raise ParseError(SCHEMA_MISMATCH)
    kind = doc.get("kind")
    _need(kind in KINDS, BAD_EXPORT if kind is not None else BAD_EXPORT)
    if kind not in KINDS:
        raise ParseError(BAD_EXPORT)
    _need(isinstance(doc.get("record_id"), str) and doc["record_id"].startswith("grok-build:"))
    _need(isinstance(doc.get("revision"), int) and not isinstance(doc.get("revision"), bool) and doc["revision"] >= 1)
    _need(doc.get("fidelity") in FIDELITIES)
    _need(doc.get("chair") == CHAIR)
    _need(doc.get("provider") == PROVIDER)
    capture = doc.get("capture")
    _need(isinstance(capture, dict) and isinstance(capture.get("route"), str) and isinstance(capture.get("captured_at"), str))
    coverage = doc.get("coverage")
    _need(isinstance(coverage, dict) and isinstance(coverage.get("status"), str))
    _need(isinstance(coverage.get("missing"), list))
    if refuse_forbidden:
        hits = walk_forbidden({k: v for k, v in doc.items() if k != "coverage"})
        coverage = doc.get("coverage") if isinstance(doc.get("coverage"), dict) else {}
        hits.extend(walk_forbidden({k: v for k, v in coverage.items() if k != "omitted"}))
        if hits:
            raise ParseError(FORBIDDEN_PAYLOAD)
        blob = json.dumps(doc, ensure_ascii=False)
        if contains_secret(blob):
            raise ParseError(FORBIDDEN_PAYLOAD)
    if kind in {"conversation", "work_note"}:
        turns = doc.get("turns")
        _need(isinstance(turns, list))
        for turn in turns:
            _need(isinstance(turn, dict))
            _need(isinstance(turn.get("text"), str))
            _need(turn.get("speaker") in SPEAKERS)
            _need(isinstance(turn.get("speaker_basis"), str) and turn["speaker_basis"])
            if turn.get("speaker") == "human":
                # One basis only. A prefix test once let any basis that began with "owner" through.
                _need(turn.get("speaker_basis") == "local_top_level_user_line")
                # A human claim must agree with everything else the export says about the line (independent check,
                # 30 Dec): the session is a dialogue, the source's own role is user, the line is top level, and it is
                # not forwarded. Any one of these against it and the whole export is refused before mapping.
                _need(isinstance(doc.get("source"), dict) and doc["source"].get("session_class") == "dialogue")
                _need(turn.get("native_role") == "user")
                _need(turn.get("top_level") is True)
                _need(not turn.get("forwarded"))
        speakers = {turn.get("speaker") for turn in turns}
        # The export must not claim more than its turns show: no owner turn means the owner's messages are missing,
        # and a line of unestablished authorship is named as such in coverage.
        if "human" not in speakers:
            _need("verbatim_owner_messages" in coverage.get("missing"))
        if "unverified" in speakers:
            _need("owner_attribution_unverified" in coverage.get("missing"))
    elif kind == "document":
        document = doc.get("document")
        _need(isinstance(document, dict))
        _need(isinstance(document.get("path"), str) and document["path"])
        _need(isinstance(document.get("sha256"), str) and len(document["sha256"]) == 64)
        _need(document.get("text") is None or isinstance(document.get("text"), str))
        rid = doc["record_id"]
        _need(":doc:" in rid and document["path"] in rid)
    elif kind == "task":
        task = doc.get("task")
        _need(isinstance(task, dict))
        for field in ("key", "title", "status", "description"):
            _need(isinstance(task.get(field), str))
        _need(f":task:{task['key']}" in doc["record_id"])
    elif kind == "project":
        project = doc.get("project")
        _need(isinstance(project, dict))
        _need(isinstance(project.get("id"), str) and project["id"])
        _need(project.get("name") is None or isinstance(project.get("name"), str))
        _need(doc["record_id"].startswith("grok-build:project:"))
        _need(doc["record_id"].endswith(project["id"]) or project["id"] in doc["record_id"])
    return doc


def parse_records(source) -> list[dict]:
    """A file may hold one record or ``{"records": [...]}``."""
    doc = load_record(source) if not isinstance(source, list) else {"records": source}
    if isinstance(source, list):
        return [parse_record(item) for item in source]
    if "records" in doc and "schema" not in doc:
        records = doc["records"]
        _need(isinstance(records, list))
        return [parse_record(item) for item in records]
    return [parse_record(doc)]
