"""What a language page measured about its realtime calls: numbers and ids, one JSON line per call or rating.

Serves specs/realtime-model-switching-2026-12-30.md (German and Portuguese; MC and CoS do not register it). The page
measures (static/realtime-measure.js), this module checks and keeps, scripts/voice/realtime_comparison_report.py reads.
No audio, no transcript and no name of the learner can be kept here: a field this module does not know is refused, not
dropped, so a page that starts sending words fails loudly instead of being stored.

The store is apart from the sessions on purpose. Activity, status, the reviewer and the persona rounds never read it, so
a comparison run cannot count as practice.
"""
from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
import re
import threading
from pathlib import Path

from flask import Blueprint, jsonify, request

from core.realtime_voice.config import ALLOWED_PROVIDERS

MODE_SETTING = "VOICE_REALTIME_MEASURE"
MODES = ("off", "compare", "all")
DIRECTORY = "realtime_measurements"
MAX_BODY_BYTES = 16 * 1024
# One file per learner, and the one before it: at most about 4 MB each learner, the oldest lines go first.
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_WAITS = 200
MAX_SEGMENTS = 20
MAX_MS = 3_600_000

OUTCOMES = ("valid", "superseded", "no_response", "noisy", "no_level", "overlap", "gap", "unmeasured", "unfinished")
FLOW = ("stalls", "cut_offs", "barge_ins", "provider_errors", "not_transcribed")
STARTUP = ("microphone_ms", "credential_ms", "connected_ms", "first_audio_ms")

_TOKEN = re.compile(r"[\w][\w.:/-]{0,79}", re.UNICODE)
_USER = re.compile(r"[A-Za-z0-9_-]{1,64}")
_LOCK = threading.Lock()


class InvalidMeasurement(ValueError):
    """The body is not a measurement; nothing is kept."""


def measure_mode(environ=None) -> str:
    """What the language pages measure on this host. ``compare`` (the default): comparison runs in full, and for lessons
    only start and switch times and counts from the call's own events, with no audio analyser. ``all``: lessons in full
    too. ``off``: nothing, and no comparison is offered. Any other value reads as ``compare``."""
    value = str((os.environ if environ is None else environ).get(MODE_SETTING, "") or "").strip().lower()
    return value if value in MODES else "compare"


# ── the shapes ──

def _token(value, name, *, optional=False):
    if value is None and optional:
        return None
    if not isinstance(value, str) or not _TOKEN.fullmatch(value):
        raise InvalidMeasurement(f"{name} is not a short id")
    return value


def _ms(value, name):
    """A duration in milliseconds, or None for one that was not measured."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= MAX_MS:
        raise InvalidMeasurement(f"{name} is not a duration in milliseconds")
    return round(float(value), 1)


def _count(value, name, high=10_000):
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= high:
        raise InvalidMeasurement(f"{name} is not a count")
    return value


def _when(value, name):
    try:
        if not isinstance(value, str) or len(value) > 40:
            raise ValueError
        return dt.datetime.fromisoformat(value.replace("Z", "+00:00")).isoformat()
    except ValueError:
        raise InvalidMeasurement(f"{name} is not a time") from None


def _provider(value):
    if value not in ALLOWED_PROVIDERS:
        raise InvalidMeasurement("provider is unknown")
    return value


def _known(body, allowed, name):
    if not isinstance(body, dict):
        raise InvalidMeasurement(f"{name} is not an object")
    extra = set(body) - set(allowed)
    if extra:
        raise InvalidMeasurement(f"{name} has a field that is not a measurement")


def _durations(value, name):
    if not isinstance(value, list) or len(value) > MAX_WAITS:
        raise InvalidMeasurement(f"{name} is not a short list")
    cleaned = [_ms(item, name) for item in value]
    if None in cleaned:
        raise InvalidMeasurement(f"{name} has an empty entry")
    return cleaned


def _segment(body: dict) -> dict:
    _known(body, ("type", "kind", "lesson_id", "segment_id", "segment", "started_at", "ended_at", "build", "provider",
                  "requested_model", "served_model", "voice", "persona", "scene", "browser", "device", "method",
                  "connected", "startup", "switch_ms", "waits_ms", "turns", "flow", "barge_in_stop_ms", "end_reason",
                  "output_latency_ms"), "the call")
    if body.get("kind") not in ("lesson", "comparison"):
        raise InvalidMeasurement("kind is lesson or comparison")
    if body.get("method") not in ("level", "events"):
        raise InvalidMeasurement("method is level or events")
    if not isinstance(body.get("connected"), bool):
        raise InvalidMeasurement("connected is true or false")
    startup, turns, flow = body.get("startup"), body.get("turns"), body.get("flow")
    _known(startup, STARTUP, "startup")
    _known(turns, OUTCOMES, "turns")
    _known(flow, FLOW, "flow")
    waits = _durations(body.get("waits_ms"), "waits_ms")
    return {
        "type": "segment", "kind": body["kind"],
        "lesson_id": _token(body.get("lesson_id"), "lesson_id"), "segment_id": _token(body.get("segment_id"), "segment_id"),
        "segment": _count(body.get("segment"), "segment", 1000),
        "started_at": _when(body.get("started_at"), "started_at"), "ended_at": _when(body.get("ended_at"), "ended_at"),
        "build": _token(body.get("build"), "build"),
        "provider": _provider(body.get("provider")),
        "requested_model": _token(body.get("requested_model"), "requested_model"),
        "served_model": _token(body.get("served_model"), "served_model"),
        "voice": _token(body.get("voice"), "voice", optional=True),
        "persona": _token(body.get("persona"), "persona"), "scene": _token(body.get("scene"), "scene"),
        "browser": _token(body.get("browser"), "browser"), "device": _token(body.get("device"), "device"),
        "method": body["method"], "connected": body["connected"],
        "startup": {name: _ms(startup.get(name), name) for name in STARTUP},
        "switch_ms": _ms(body.get("switch_ms"), "switch_ms"),
        "waits_ms": waits,
        "turns": {name: _count(turns.get(name, 0), name) for name in OUTCOMES},
        "flow": {name: _count(flow.get(name, 0), name) for name in FLOW},
        "barge_in_stop_ms": _durations(body.get("barge_in_stop_ms"), "barge_in_stop_ms"),
        "end_reason": _token(body.get("end_reason"), "end_reason"),
        "output_latency_ms": _ms(body.get("output_latency_ms"), "output_latency_ms"),
    }


def _rating(body: dict) -> dict:
    _known(body, ("type", "kind", "lesson_id", "segment_id", "provider", "requested_model", "naturalness", "delay"), "the rating")
    if body.get("kind") not in ("lesson", "comparison"):
        raise InvalidMeasurement("kind is lesson or comparison")
    scores = {}
    for name in ("naturalness", "delay"):
        score = body.get(name)
        if score is not None and (isinstance(score, bool) or not isinstance(score, int) or not 1 <= score <= 5):
            raise InvalidMeasurement(f"{name} is 1 to 5")
        scores[name] = score
    if not any(scores.values()):
        raise InvalidMeasurement("the rating is empty")
    return {"type": "rating", "kind": body["kind"], "lesson_id": _token(body.get("lesson_id"), "lesson_id"),
            "segment_id": _token(body.get("segment_id"), "segment_id"), "provider": _provider(body.get("provider")),
            "requested_model": _token(body.get("requested_model"), "requested_model"), **scores}


def clean(body) -> dict:
    """The one record ``body`` describes, rebuilt from known fields. Raises InvalidMeasurement for anything else."""
    kind = body.get("type") if isinstance(body, dict) else None
    if kind == "segment":
        return _segment(body)
    if kind == "rating":
        return _rating(body)
    raise InvalidMeasurement("type is segment or rating")


def clean_segments(value) -> list[dict]:
    """The calls one saved lesson was made of, for its session record (``realtime_segments``). It describes the lesson and
    never decides anything, so an entry that does not hold is left out and the review and the save go on without it."""
    kept = []
    for item in value[:MAX_SEGMENTS] if isinstance(value, list) else []:
        try:
            _known(item, ("provider", "requested_model", "served_model", "voice", "started_at", "ended_at", "end_reason",
                          "turns"), "the segment")
            kept.append({
                "provider": _provider(item.get("provider")),
                "requested_model": _token(item.get("requested_model"), "requested_model"),
                "served_model": _token(item.get("served_model"), "served_model"),
                "voice": _token(item.get("voice"), "voice", optional=True),
                "started_at": _when(item.get("started_at"), "started_at"),
                "ended_at": _when(item.get("ended_at"), "ended_at"),
                "end_reason": _token(item.get("end_reason"), "end_reason"),
                "turns": _count(item.get("turns"), "turns"),
            })
        except InvalidMeasurement:
            continue
    return kept


# ── the store ──

def path_for(data_dir, user_id) -> Path | None:
    """The learner's file, or None where the identity cannot name one: nothing is then kept."""
    key = str(user_id) if user_id is not None and not isinstance(user_id, bool) else ""
    return Path(data_dir) / DIRECTORY / f"user_{key}.jsonl" if _USER.fullmatch(key) else None


def append(path: Path, record: dict) -> None:
    """Add one line. The thread lock and the lock file keep two calls' lines whole, as the session stores do."""
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n"
    with _LOCK, open(path.with_name(path.name + ".lock"), "a+b") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        if path.exists() and path.stat().st_size + len(line.encode("utf-8")) > MAX_FILE_BYTES:
            os.replace(path, path.with_name(path.stem + ".1.jsonl"))
        with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "a", encoding="utf-8") as out:
            out.write(line)


def create_measurements_blueprint(*, domain: str, data_dir, user_id, is_guest) -> Blueprint:
    """POST ./api/realtime-voice/measurements for one language host. ``data_dir``, ``user_id`` and ``is_guest`` are the
    host's own callables, so the learner is the one the page is signed in as. A guest's numbers are checked and not kept,
    like a guest's review. Refuses: no identity (401), a body that is too large (413) or not a measurement (400), and
    everything while measuring is off (404)."""
    bp = Blueprint(f"realtime_voice_measurements_{domain}", __name__)

    @bp.route("/api/realtime-voice/measurements", methods=["POST"])
    def keep():
        if measure_mode() == "off":
            return jsonify({"ok": False, "error": "measuring is off"}), 404
        guest = is_guest()
        who = user_id()
        path = path_for(data_dir(), who)
        if not guest and path is None:
            return jsonify({"ok": False, "error": "identity required"}), 401
        if (request.content_length or 0) > MAX_BODY_BYTES or len(request.get_data(cache=True)) > MAX_BODY_BYTES:
            return jsonify({"ok": False, "error": "the measurement is too large"}), 413
        try:
            record = clean(request.get_json(force=True, silent=True))
        except InvalidMeasurement as error:
            return jsonify({"ok": False, "error": str(error)}), 400
        if guest:
            return jsonify({"ok": True, "saved": False, "guest": True})
        record = {"v": 1, "language": domain, "received_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), **record}
        append(path, record)
        return jsonify({"ok": True, "saved": True})

    return bp
