"""Map a document or task record to one deterministic system turn. Does not write the shelf."""
from __future__ import annotations

import json

from core.grok_build_capture.codes import BAD_EXPORT
from core.grok_build_capture.parser import ParseError


def _canon(doc: dict) -> str:
    return json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def map_record_to_turns(record: dict) -> list[dict]:
    """Return the later-parser turn list. Documents and tasks become one system turn each."""
    kind = record.get("kind")
    if kind == "document":
        document = record.get("document") or {}
        payload = {
            "kind": "document",
            "path": document.get("path"),
            "sha256": document.get("sha256"),
            "text": document.get("text"),
            "root": document.get("root"),
        }
        return [{
            "speaker": "system",
            "speaker_basis": "document_record",
            "text": _canon(payload),
            "typed": payload,
        }]
    if kind == "project":
        project = record.get("project") or {}
        payload = {
            "kind": "project",
            "id": project.get("id"),
            "name": project.get("name"),
        }
        return [{
            "speaker": "system",
            "speaker_basis": "project_record",
            "text": _canon(payload),
            "typed": payload,
        }]
    if kind == "task":
        task = record.get("task") or {}
        payload = {
            "kind": "task",
            "key": task.get("key"),
            "title": task.get("title"),
            "status": task.get("status"),
            "description": task.get("description"),
            "links": record.get("links") or [],
        }
        return [{
            "speaker": "system",
            "speaker_basis": "task_record",
            "text": _canon(payload),
            "typed": payload,
        }]
    if kind in {"conversation", "work_note"}:
        from core.grok_build_capture.parser import parse_record
        parse_record(record)        # a contradictory speaker claim is refused here too, never mapped
        turns = []
        for turn in record.get("turns") or []:
            turns.append({
                "speaker": turn.get("speaker"),
                "speaker_basis": turn.get("speaker_basis"),
                "text": turn.get("text"),
                "turn_id": turn.get("turn_id"),
            })
        return turns
    raise ParseError(BAD_EXPORT)
