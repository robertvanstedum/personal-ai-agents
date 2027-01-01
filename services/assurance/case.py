"""Load and bound-check one assurance.case/1 object. Text is data."""

import hashlib
import json

from .clock import parse_utc
from .constants import (
    CASE_SCHEMA,
    DEFAULT_CUTOFF_S,
    MAX_INPUT_BYTES,
    MAX_OBSERVATIONS,
    MAX_SIMULATED_S,
    NOTE_ID_PREFIX,
    PINNED_SCENARIO_SHA256,
    SCENARIO_EDITION,
    SCENARIO_ID,
    SEALED_ENVIRONMENT,
)
from .errors import BoundError, RejectedInput


def _reject_constant(value):
    raise RejectedInput("nonfinite_json", "NaN and Infinity are not allowed")


def digest_bytes(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical_dumps(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def fingerprint(obj):
    return hashlib.sha256(canonical_dumps(obj).encode("utf-8")).hexdigest()


def expected_note_id(request):
    return NOTE_ID_PREFIX + request["request_id"]


def load_case_bytes(raw):
    if not isinstance(raw, (bytes, bytearray)):
        raise RejectedInput("not_bytes", "case input must be raw bytes")
    if len(raw) > MAX_INPUT_BYTES:
        raise BoundError(
            "input_size",
            "case exceeds 1 MiB cap",
            {"bytes": len(raw), "limit": MAX_INPUT_BYTES},
        )
    try:
        text = bytes(raw).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RejectedInput("not_utf8", "case is not UTF-8") from exc
    try:
        obj = json.loads(text, parse_constant=_reject_constant)
    except json.JSONDecodeError as exc:
        raise RejectedInput("malformed_json", "case is not JSON", {"error": str(exc)}) from exc
    if not isinstance(obj, dict):
        raise RejectedInput("not_object", "case must be a JSON object")
    validate_case(obj)
    return {
        "case": obj,
        "input_digest": digest_bytes(raw),
        "object_digest": fingerprint(obj),
        "byte_length": len(raw),
    }


def load_case_path(path):
    with open(path, "rb") as handle:
        raw = handle.read(MAX_INPUT_BYTES + 1)
    return load_case_bytes(raw)


def _require(obj, key, types):
    if key not in obj:
        raise RejectedInput("missing_field", "required field missing", {"field": key})
    value = obj[key]
    if not isinstance(value, types):
        raise RejectedInput("bad_type", "field has the wrong type", {"field": key})
    return value


def _require_str(obj, key):
    value = _require(obj, key, str)
    if not value:
        raise RejectedInput("empty_field", "field must be a non-empty string", {"field": key})
    return value


def validate_case(obj):
    if _require_str(obj, "schema") != CASE_SCHEMA:
        raise RejectedInput("unsupported_schema", "schema must be assurance.case/1")
    if _require_str(obj, "scenario") != SCENARIO_ID:
        raise RejectedInput("unsupported_scenario", "only SA-001 is accepted in this build")
    edition = _require(obj, "edition", int)
    if edition != SCENARIO_EDITION:
        raise RejectedInput("unsupported_edition", "only edition 2 is accepted", {"edition": edition})
    digest = _require_str(obj, "scenario_sha256").lower()
    if digest != PINNED_SCENARIO_SHA256:
        raise RejectedInput(
            "scenario_digest_mismatch",
            "SA-001 edition 2 digest does not match the pinned value",
            {"got": digest, "pinned": PINNED_SCENARIO_SHA256},
        )
    _require_str(obj, "case_id")
    environment = _require_str(obj, "environment")
    if environment != SEALED_ENVIRONMENT:
        raise RejectedInput(
            "unsupported_access",
            "only the sealed environment is authorized",
            {"environment": environment},
        )
    parse_utc(_require_str(obj, "stored_at"))
    request = _require(obj, "request", dict)
    for key in ("request_id", "conversation_id", "note_request_id", "asked_at", "to"):
        _require_str(request, key)
    parse_utc(request["asked_at"])
    expect = _require(obj, "expect", dict)
    thread_answer = _require(expect, "thread_answer", dict)
    _require_str(thread_answer, "kind")
    _require(thread_answer, "reply_no", int)
    _require_str(expect, "chat_note_id")
    observe_for_s = _require(expect, "observe_for_s", int)
    if observe_for_s < 0 or observe_for_s > MAX_SIMULATED_S:
        raise BoundError("observe_for_s", "observe interval outside simulated cap")
    functional = _require(obj, "functional", dict)
    for key in ("objective", "source", "constraint", "advice_action"):
        _require_str(functional, key)
    _require(functional, "confirmed", bool)
    observations = _require(obj, "observations", list)
    if len(observations) > MAX_OBSERVATIONS:
        raise BoundError(
            "observation_count",
            "too many observations",
            {"count": len(observations), "limit": MAX_OBSERVATIONS},
        )
    last_t = 0
    for index, item in enumerate(observations):
        if not isinstance(item, dict):
            raise RejectedInput("bad_observation", "observation must be an object", {"index": index})
        source = _require_str(item, "source")
        available = _require(item, "available_after_s", int)
        if available < 0:
            raise RejectedInput("negative_time", "available_after_s must be >= 0", {"index": index})
        if available > MAX_SIMULATED_S:
            raise BoundError(
                "observation_time",
                "observation is beyond the simulated cap",
                {"index": index, "available_after_s": available},
            )
        if available < last_t:
            raise RejectedInput(
                "observation_order",
                "observations must be non-decreasing in available_after_s",
                {"index": index},
            )
        last_t = available
        if source == "thread":
            _require_str(item, "observer")
            _require(item, "complete", bool)
            thread = _require(item, "thread", dict)
            work = _require(thread, "work", dict)
            _require(work, "head", int)
            _require(thread, "messages", list)
        elif source == "chat":
            _require_str(item, "observer")
            _require_str(item, "conversation_id")
            _require(item, "complete", bool)
            notes = _require(item, "notes", list)
            for note in notes:
                if not isinstance(note, dict) or "id" not in note:
                    raise RejectedInput("bad_note", "chat notes need an id", {"index": index})
        elif source in ("decision", "partner", "open"):
            _require_str(item, "body")
        else:
            raise RejectedInput("unknown_source", "unsupported observation source", {"source": source})
    computed = expected_note_id(request)
    if expect["chat_note_id"] != computed:
        raise RejectedInput(
            "note_id_mismatch",
            "expect.chat_note_id must equal reqres- plus request_id",
            {"expected": computed},
        )
    if observe_for_s == 0:
        # Zero is legal as a test parameter; the kit uses 120.
        pass
    return obj


def cutoff_s(case):
    return int(case.get("expect", {}).get("observe_for_s", DEFAULT_CUTOFF_S))
