"""Bounded durable inbox. Same receipt on identical retry. Conflict on change."""

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from .clock import format_utc, parse_utc
from .constants import (
    ALLOWED_ORIGINS,
    FORBIDDEN_REQUEST_FIELDS,
    INBOX_DIRNAME,
    MAX_INBOX_OPEN,
    REQUEST_SCHEMA,
    SCENARIO_EDITION,
    SCENARIO_ID,
    WORKER_VERSION,
)
from .durable import read_doc, write_doc
from .errors import ConflictError, OverloadError, RejectedInput, ResumeError
from . import state as store

_REQUEST_ID = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._:-]{0,80}$")


def _now():
    return format_utc(datetime.now(timezone.utc))


def inbox_dir(state_dir):
    return Path(state_dir) / INBOX_DIRNAME


def item_path(state_dir, request_id):
    return inbox_dir(state_dir) / (request_id + ".json")


def _payload_fields(body):
    return {
        "request_id": body["request_id"],
        "scenario": body["scenario"],
        "edition": body["edition"],
        "fixture_id": body["fixture_id"],
        "origin": body["origin"],
        "reason": body["reason"],
        "due_at": body.get("due_at"),
    }


def payload_digest(body):
    blob = json.dumps(_payload_fields(body), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _validate_submit(body):
    if not isinstance(body, dict):
        raise RejectedInput("not_object", "request must be an object")
    extra = set(body) & FORBIDDEN_REQUEST_FIELDS
    if extra:
        raise RejectedInput(
            "client_authority_refused",
            "paths, commands, credentials, endpoints and model overrides are not accepted",
            {"fields": sorted(extra)},
        )
    request_id = body.get("request_id")
    if not isinstance(request_id, str) or not _REQUEST_ID.fullmatch(request_id):
        raise RejectedInput("bad_request_id", "request_id is missing or illegal")
    if body.get("scenario") != SCENARIO_ID:
        raise RejectedInput("unsupported_scenario", "only SA-001 is admitted")
    if body.get("edition") != SCENARIO_EDITION:
        raise RejectedInput("unsupported_edition", "only edition 2 is admitted")
    if not isinstance(body.get("fixture_id"), str):
        raise RejectedInput("missing_fixture_id", "approved fixture_id is required")
    if body.get("origin") not in ALLOWED_ORIGINS:
        raise RejectedInput("bad_origin", "origin must be ad_hoc or plan")
    if not isinstance(body.get("reason"), str) or not body.get("reason").strip():
        raise RejectedInput("missing_reason", "reason is required")
    due_at = body.get("due_at")
    if due_at is not None:
        parse_utc(due_at)
    return request_id


def _open_count(state_dir):
    folder = inbox_dir(state_dir)
    if not folder.is_dir():
        return 0
    n = 0
    for path in folder.glob("*.json"):
        item = read_doc(path) or {}
        if item.get("status") in ("queued", "running", "blocked"):
            n += 1
    return n


def list_items(state_dir):
    folder = inbox_dir(state_dir)
    if not folder.is_dir():
        return []
    items = []
    for path in sorted(folder.glob("*.json")):
        item = read_doc(path)
        if item:
            items.append(item)
    return items


def load_item(state_dir, request_id):
    path = item_path(state_dir, request_id)
    item = read_doc(path)
    if item is None:
        raise ResumeError("unknown_request", "no inbox item for that request id")
    return item


def save_item(state_dir, item):
    write_doc(item_path(state_dir, item["request_id"]), item)


def admit(state_dir, body):
    """Durable accept. Identical retry returns the same receipt. Changed payload conflicts."""
    request_id = _validate_submit(body)
    directory = Path(state_dir)
    directory.mkdir(parents=True, exist_ok=True)
    inbox_dir(state_dir).mkdir(parents=True, exist_ok=True)
    handle = store.acquire_lock(str(directory / "_inbox_lock"))
    try:
        path = item_path(state_dir, request_id)
        existing = read_doc(path)
        digest = payload_digest(
            {
                "request_id": request_id,
                "scenario": body["scenario"],
                "edition": body["edition"],
                "fixture_id": body["fixture_id"],
                "origin": body["origin"],
                "reason": body["reason"].strip(),
                "due_at": body.get("due_at"),
            }
        )
        if existing is not None:
            if existing.get("payload_sha256") != digest:
                raise ConflictError("request_conflict", "request id exists with a different payload")
            return existing, False
        if _open_count(state_dir) >= MAX_INBOX_OPEN:
            raise OverloadError("inbox_overload", "durable inbox is at capacity")
        now = _now()
        item = {
            "schema": REQUEST_SCHEMA,
            "request_id": request_id,
            "scenario": body["scenario"],
            "edition": body["edition"],
            "fixture_id": body["fixture_id"],
            "origin": body["origin"],
            "reason": body["reason"].strip(),
            "due_at": body.get("due_at"),
            "payload_sha256": digest,
            "receipt_id": digest[:16],
            "accepted_at": now,
            "status": "queued",
            "worker_version": WORKER_VERSION,
            "run_id": None,
            "started_at": None,
            "completed_at": None,
            "error": None,
            "overdue": False,
            "retry_count": 0,
            "result": None,
            "judgment": None,
            "latencies": {},
        }
        write_doc(path, item)
        return item, True
    finally:
        store.release_lock(handle)


def due_ready(item, now=None):
    now = now or datetime.now(timezone.utc)
    due = item.get("due_at")
    if not due:
        return True
    return parse_utc(due) <= now


def next_due_at(state_dir, now=None):
    now = now or datetime.now(timezone.utc)
    soonest = None
    for item in list_items(state_dir):
        if item.get("status") != "queued":
            continue
        due = item.get("due_at")
        if not due:
            continue
        instant = parse_utc(due)
        if instant > now and (soonest is None or instant < soonest):
            soonest = instant
    return soonest


def pick_ready(state_dir, now=None):
    now = now or datetime.now(timezone.utc)
    queued = [i for i in list_items(state_dir) if i.get("status") == "queued" and due_ready(i, now)]
    queued.sort(key=lambda i: i.get("accepted_at") or "")
    return queued[0] if queued else None


def interrupted(state_dir):
    return [i for i in list_items(state_dir) if i.get("status") == "running"]
