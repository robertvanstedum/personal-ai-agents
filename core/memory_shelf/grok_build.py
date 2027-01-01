"""Grok Build export files on the shared memory path (watcher kind ``grok-build``, provider ``grok-build``).

The collector writes one MiniMoi-owned JSON record per conversation, project, document or task under
``records/<hash>/current.json``. This module reads those files as a format-only parser. It does not
approve a source, run ``memory-watch``, or write the shelf by itself.

Chair ``Grok Build`` is distinct from chair ``Grok``, which stays the grok.com account export.
There is no ``Grok CLI`` chair.
"""
from __future__ import annotations

import json
import re
from typing import Iterable

from core.grok_build_capture.mapping import map_record_to_turns
from core.grok_build_capture.parser import ParseError, parse_record
from core.memory_shelf.mc import BadExport as _McBadExport
from core.memory_shelf.sessions import ASSISTANT, HUMAN, NORMALIZER_VERSION, SYSTEM, Parsed

PROVIDER = "grok-build"
CHAIR = "Grok Build"
KIND = "grok-build"
NORMALIZER = NORMALIZER_VERSION[PROVIDER]
MAX_BYTES = 48 * 1024 * 1024
FILE = re.compile(r"^records/[0-9a-f]{64}/current\.json$")
SHELF_SPEAKERS = {
    "human": HUMAN,
    "assistant": ASSISTANT,
    "system": SYSTEM,
    "coordination": "coordination",
    "reported": SYSTEM,
    "unverified": SYSTEM,
}


class BadExport(_McBadExport):
    """The file is not a Grok Build export. The message is a fixed code."""


def wanted(rel: str) -> bool:
    return bool(FILE.match(rel))


def _need(ok: bool) -> None:
    if not ok:
        raise BadExport("bad_export")


def load(lines: Iterable[bytes | str]) -> dict:
    chunks, total = [], 0
    for raw in lines:
        part = raw.encode("utf-8") if isinstance(raw, str) else raw
        total += len(part)
        if total > MAX_BYTES:
            raise BadExport("too_large")
        chunks.append(part)
    try:
        doc = json.loads(b"".join(chunks).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise BadExport("bad_export") from None
    _need(isinstance(doc, dict))
    try:
        return parse_record(doc)
    except ParseError as exc:
        raise BadExport(exc.code) from None


def parse(lines: Iterable[bytes | str]) -> Parsed:
    """One export file as ordered turns. Raises ``BadExport``."""
    doc = load(lines)
    _need(doc.get("chair") == CHAIR and doc.get("provider") == PROVIDER)
    started = (doc.get("capture") or {}).get("captured_at")
    out = Parsed(PROVIDER, CHAIR, source_id=doc["record_id"], started=started if isinstance(started, str) else None,
                 identity="source", normalizer=NORMALIZER)
    source = doc.get("source") if isinstance(doc.get("source"), dict) else {}
    klass = source.get("session_class")
    if isinstance(klass, str) and klass:
        out.session_class = klass
    mapped = map_record_to_turns(doc)
    for number, turn in enumerate(mapped, 1):
        out.lines = number
        speaker = SHELF_SPEAKERS.get(turn.get("speaker"), SYSTEM)
        text = turn.get("text") or ""
        basis = turn.get("speaker_basis") or "grok-build"
        if not str(text).strip():
            out.skip("empty", number)
            continue
        out.add(speaker, text, number, basis)
    missing = list((doc.get("coverage") or {}).get("missing") or [])
    out.coverage = {"seen": {"turns": len(mapped)}, "taken": {"turns": len(out.turns)},
                    "gap": {"turns": max(0, len(mapped) - len(out.turns))},
                    "flags": missing}
    out.manifest = {"grok_build_kind": doc.get("kind"), "grok_build_schema": doc.get("schema"),
                    "grok_build_revision": doc.get("revision")}
    return out


__all__ = ["parse", "load", "wanted", "BadExport", "PROVIDER", "CHAIR", "KIND", "NORMALIZER", "MAX_BYTES"]
