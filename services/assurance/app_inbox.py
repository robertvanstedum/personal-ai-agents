"""Durable ad hoc intake for isolated application journeys. Same receipt rules."""

import hashlib
import json
import re
from datetime import datetime, timezone
from pathlib import Path

from .clock import format_utc
from .constants import ALLOWED_ORIGINS, MAX_INBOX_OPEN, WORKER_VERSION
from .durable import read_doc, write_doc
from .errors import ConflictError, OverloadError, RejectedInput, ResumeError
from . import state as store

APP_INBOX_DIRNAME = "app-inbox"
_REQUEST_ID = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._:-]{0,80}$")
APPROVED_APP_PROFILES = frozenset({"isolated_ledger", "isolated_portal"})
FORBIDDEN = frozenset({
    "path", "command", "cmd", "credentials", "credential", "endpoint", "url",
    "model", "api_key", "token", "library", "gateway",
})


def _now():
    return format_utc(datetime.now(timezone.utc))


def inbox_dir(state_dir):
    return Path(state_dir) / APP_INBOX_DIRNAME


def item_path(state_dir, request_id):
    return inbox_dir(state_dir) / (request_id + ".json")


def payload_digest(body):
    fields = {
        "request_id": body["request_id"],
        "profile": body["profile"],
        "text": body["text"],
        "origin": body["origin"],
        "reason": body["reason"],
        "variant": body.get("variant") or "control",
    }
    blob = json.dumps(fields, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


def _validate(body):
    if not isinstance(body, dict):
        raise RejectedInput("not_object", "request must be an object")
    extra = set(body) & FORBIDDEN
    if extra:
        raise RejectedInput(
            "client_authority_refused",
            "paths, commands, credentials, endpoints and model overrides are not accepted",
            {"fields": sorted(extra)},
        )
    request_id = body.get("request_id")
    if not isinstance(request_id, str) or not _REQUEST_ID.fullmatch(request_id):
        raise RejectedInput("bad_request_id", "request_id is missing or illegal")
    if body.get("profile") not in APPROVED_APP_PROFILES:
        raise RejectedInput("unknown_profile", "operator must choose an approved target profile")
    if not isinstance(body.get("text"), str) or not body.get("text").strip():
        raise RejectedInput("missing_text", "natural-language request text is required")
    if body.get("origin") not in ALLOWED_ORIGINS:
        raise RejectedInput("bad_origin", "origin must be ad_hoc or plan")
    if not isinstance(body.get("reason"), str) or not body.get("reason").strip():
        raise RejectedInput("missing_reason", "reason is required")
    variant = body.get("variant") or "control"
    if variant not in ("control", "withheld", "incomplete", "weak"):
        raise RejectedInput("bad_variant", "variant must be an approved journey name")
    return request_id, variant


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
    item = read_doc(item_path(state_dir, request_id))
    if item is None:
        raise ResumeError("unknown_request", "no application inbox item for that request id")
    return item


def save_item(state_dir, item):
    write_doc(item_path(state_dir, item["request_id"]), item)


def _open_count(state_dir):
    return sum(1 for item in list_items(state_dir) if item.get("status") in ("queued", "running", "blocked"))


def admit(state_dir, body):
    request_id, variant = _validate(body)
    directory = Path(state_dir)
    directory.mkdir(parents=True, exist_ok=True)
    inbox_dir(state_dir).mkdir(parents=True, exist_ok=True)
    handle = store.acquire_lock(str(directory / "_app_inbox_lock"), wait=True)
    try:
        path = item_path(state_dir, request_id)
        existing = read_doc(path)
        digest = payload_digest(
            {
                "request_id": request_id,
                "profile": body["profile"],
                "text": body["text"].strip(),
                "origin": body["origin"],
                "reason": body["reason"].strip(),
                "variant": variant,
            }
        )
        if existing is not None:
            if existing.get("payload_sha256") != digest:
                raise ConflictError("request_conflict", "request id exists with a different payload")
            return existing, False
        if _open_count(state_dir) >= MAX_INBOX_OPEN:
            raise OverloadError("inbox_overload", "application inbox is at capacity")
        item = {
            "schema": "assurance.app_request/1",
            "request_id": request_id,
            "profile": body["profile"],
            "text": body["text"].strip(),
            "origin": body["origin"],
            "reason": body["reason"].strip(),
            "variant": variant,
            "payload_sha256": digest,
            "receipt_id": digest[:16],
            "accepted_at": _now(),
            "status": "queued",
            "worker_version": WORKER_VERSION,
            "result": None,
            "error": None,
        }
        write_doc(path, item)
        return item, True
    finally:
        store.release_lock(handle)


def pick_ready(state_dir):
    queued = [i for i in list_items(state_dir) if i.get("status") == "queued"]
    queued.sort(key=lambda i: i.get("accepted_at") or "")
    return queued[0] if queued else None


def interrupted(state_dir):
    return [i for i in list_items(state_dir) if i.get("status") == "running"]
