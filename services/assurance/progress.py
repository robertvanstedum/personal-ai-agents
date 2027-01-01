"""Readiness, backlog and last progress, separate from functional grades."""

from datetime import datetime, timezone
from pathlib import Path

from .channel import socket_path
from .clock import format_utc
from .constants import PROGRESS_NAME, WORKER_VERSION
from .durable import read_doc, write_doc
from .inbox import list_items


def progress_path(state_dir):
    return Path(state_dir) / PROGRESS_NAME


def record_progress(state_dir, **fields):
    current = read_doc(progress_path(state_dir)) or {}
    current.update(fields)
    current["at"] = format_utc(datetime.now(timezone.utc))
    current["worker_version"] = WORKER_VERSION
    write_doc(progress_path(state_dir), current)
    return current


def readiness(state_dir):
    items = list_items(state_dir)
    backlog = sum(1 for i in items if i.get("status") in ("queued", "running"))
    listening = socket_path(state_dir).exists()
    stored = read_doc(progress_path(state_dir)) or {}
    return {
        "ready": listening,
        "listening": listening,
        "backlog": backlog,
        "open_queued": sum(1 for i in items if i.get("status") == "queued"),
        "open_running": sum(1 for i in items if i.get("status") == "running"),
        "last_progress_at": stored.get("at"),
        "last_request_id": stored.get("last_request_id"),
        "last_status": stored.get("last_status"),
        "worker_version": WORKER_VERSION,
        "functional_result_omitted": True,
    }
