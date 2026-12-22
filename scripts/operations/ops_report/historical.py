"""Historical staging asks. Recorded time is the message stamp, not a commit."""

from __future__ import annotations

import csv
import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

CHICAGO = ZoneInfo("America/Chicago")
ALLOWED = {"codex", "claude-code", "grok"}
UNKNOWN = ("visibility", "pickup", "start", "api", "usage", "cap", "presence", "heartbeat")
HOST_FRESH_S = 120


def parse_time(value):
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def iso(moment):
    return None if moment is None else moment.astimezone(timezone.utc).isoformat()


def _cell(value):
    if value in (None, "", "None"):
        return None
    if value in ("True", "False"):
        return value == "True"
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number.is_integer() and "." not in str(value):
        return int(number)
    return number


def _unknown(value):
    return "unknown" if value is None else value


def load_asks(path):
    doc = json.loads(Path(path).read_text())
    extra = set(doc) - {"as_of", "asks"}
    as_of = parse_time(doc.get("as_of") if isinstance(doc.get("as_of"), str) else None)
    rows = doc.get("asks")
    validation = {
        "input_rows": 0,
        "accepted": 0,
        "duplicates_ignored": 0,
        "conflicts_rejected": 0,
        "schema_rejected": 1 if extra or not isinstance(rows, list) else 0,
        "type_rejected": 0,
        "route_rejected": 0,
        "time_rejected": 0,
    }
    if as_of is None or not isinstance(rows, list):
        validation["type_rejected"] += 1
        return None, [], validation
    grouped = defaultdict(list)
    order = []
    validation["input_rows"] = len(rows)
    for row in rows:
        if not isinstance(row, list) or len(row) != 7:
            validation["schema_rejected"] += 1
            continue
        instance, work, ask, sender, recipient, recorded_raw, answer_raw = row
        if not all(isinstance(v, int) and not isinstance(v, bool) and v >= 1 for v in (instance, work, ask)):
            validation["type_rejected"] += 1
            continue
        if not isinstance(sender, str) or not isinstance(recipient, str) or sender == recipient:
            validation["route_rejected"] += 1
            continue
        if recipient not in ALLOWED or sender != "mc":
            validation["route_rejected"] += 1
            continue
        recorded = parse_time(recorded_raw)
        answer = None if answer_raw is None else parse_time(answer_raw)
        if recorded is None or (answer_raw is not None and answer is None):
            validation["type_rejected"] += 1
            continue
        if recorded > as_of or (answer is not None and (answer < recorded or answer > as_of)):
            validation["time_rejected"] += 1
            continue
        item = {
            "instance": instance,
            "work": work,
            "ask": ask,
            "sender": sender,
            "recipient": recipient,
            "recorded": recorded,
            "answer": answer,
        }
        key = (instance, work, ask, recipient)
        if key not in grouped:
            order.append(key)
        grouped[key].append(item)
    accepted = []
    for key in order:
        variants = grouped[key]
        if all(item == variants[0] for item in variants):
            accepted.append(variants[0])
            validation["duplicates_ignored"] += len(variants) - 1
        else:
            validation["conflicts_rejected"] += len(variants)
    validation["accepted"] = len(accepted)
    return as_of, accepted, validation


def load_timings(path):
    rows = {}
    conflicts = 0
    with Path(path).open(newline="") as handle:
        reader = csv.DictReader(handle)
        for raw in reader:
            ask = _cell(raw.get("ask"))
            if not isinstance(ask, int):
                continue
            item = {
                "ask": ask,
                "target": raw.get("target"),
                "state": raw.get("state"),
                "created": _cell(raw.get("created")),
                "delivery": _cell(raw.get("delivery")),
                "dispatch": _cell(raw.get("dispatch")),
                "accepted": _cell(raw.get("accepted")),
                "receipt": _cell(raw.get("receipt")),
                "result": _cell(raw.get("result")),
                "answer": _cell(raw.get("answer")),
                "attempts": _cell(raw.get("attempts")),
                "needs_you": _cell(raw.get("needs_you")),
            }
            prior = rows.get(ask)
            if prior is None:
                rows[ask] = item
            elif prior != item:
                conflicts += 1
                rows.pop(ask, None)
    return rows, conflicts


def completed_overnight(as_of):
    local = as_of.astimezone(CHICAGO)
    end_day = local.date()
    end_local = datetime(end_day.year, end_day.month, end_day.day, 6, 0, tzinfo=CHICAGO)
    if local < end_local:
        previous = end_day - timedelta(days=1)
        end_local = datetime(previous.year, previous.month, previous.day, 6, 0, tzinfo=CHICAGO)
    start_day = end_local.date() - timedelta(days=1)
    start_local = datetime(start_day.year, start_day.month, start_day.day, 22, 0, tzinfo=CHICAGO)
    return start_local, end_local


def window_counts(asks, start, end):
    directed = [row for row in asks if start <= row["recorded"] <= end]
    linked = [row for row in asks if row["answer"] is not None and start <= row["answer"] <= end]
    outstanding = [
        row for row in asks if row["answer"] is None and row["recorded"] <= end
    ]
    return {
        "start_utc": iso(start),
        "end_utc": iso(end),
        "directed_asks": len(directed),
        "linked_answers": len(linked),
        "outstanding_count": len(outstanding),
        "outstanding": [
            {
                "instance": row["instance"],
                "work": row["work"],
                "ask": row["ask"],
                "recipient": row["recipient"],
                "recorded": iso(row["recorded"]),
                "age_seconds": round((end - row["recorded"]).total_seconds(), 6),
                "opened_before_window": row["recorded"] < start,
            }
            for row in sorted(outstanding, key=lambda item: (item["recorded"], item["ask"]))
        ],
    }


def by_route(asks, as_of):
    start_local, end_local = completed_overnight(as_of)
    overnight_start, overnight_end = start_local.astimezone(timezone.utc), end_local.astimezone(timezone.utc)
    hour_start = as_of - timedelta(hours=1)
    four_start = as_of - timedelta(hours=4)
    chicago = as_of.astimezone(CHICAGO)
    today_start = datetime(chicago.year, chicago.month, chicago.day, tzinfo=CHICAGO).astimezone(timezone.utc)
    rows = []
    for recipient in ("claude-code", "codex", "grok"):
        owned = [row for row in asks if row["recipient"] == recipient]
        in_overnight = [row for row in owned if overnight_start <= row["recorded"] < overnight_end]
        rows.append({
            "recipient": recipient,
            "all_asks": len(owned),
            "linked_answers": sum(1 for row in owned if row["answer"] is not None),
            "last_hour": sum(1 for row in owned if hour_start <= row["recorded"] <= as_of),
            "last_four_hours": sum(1 for row in owned if four_start <= row["recorded"] <= as_of),
            "chicago_today": sum(1 for row in owned if today_start <= row["recorded"] <= as_of),
            "overnight_asks": len(in_overnight),
            "answered_by_0600": sum(
                1 for row in in_overnight if row["answer"] is not None and row["answer"] <= overnight_end
            ),
        })
    total = {
        "recipient": "total",
        "all_asks": sum(row["all_asks"] for row in rows),
        "linked_answers": sum(row["linked_answers"] for row in rows),
        "last_hour": sum(row["last_hour"] for row in rows),
        "last_four_hours": sum(row["last_four_hours"] for row in rows),
        "chicago_today": sum(row["chicago_today"] for row in rows),
        "overnight_asks": sum(row["overnight_asks"] for row in rows),
        "answered_by_0600": sum(row["answered_by_0600"] for row in rows),
    }
    return rows + [total], overnight_start, overnight_end, today_start, hour_start, four_start


def join_timings(asks, timings):
    joined = []
    for row in sorted(asks, key=lambda item: item["ask"]):
        timing = timings.get(row["ask"], {})
        delivery = timing.get("delivery")
        dispatch = timing.get("dispatch")
        wait = None if delivery is None or dispatch is None else round(dispatch - delivery, 6)
        joined.append({
            "ask": row["ask"],
            "recipient": row["recipient"],
            "recorded": iso(row["recorded"]),
            "answer_recorded": iso(row["answer"]),
            "state": timing.get("state") or "unknown",
            "delivery_s": _unknown(delivery),
            "dispatch_s": _unknown(dispatch),
            "receipt_s": _unknown(timing.get("receipt")),
            "result_s": _unknown(timing.get("result")),
            "answer_s": _unknown(timing.get("answer")),
            "attempts": _unknown(timing.get("attempts")),
            "needs_you": _unknown(timing.get("needs_you")),
            "wait_delivery_to_dispatch_s": _unknown(wait),
            "pickup_inferred": False,
            "execution_inferred": False,
            "charge_inferred": False,
        })
    return joined


def host_view(path, as_of):
    if path is None or not Path(path).is_file():
        return {
            "source": "missing",
            "stale": True,
            "stale_interval_s": "unknown",
            "cpu_busy_pct": "unknown",
            "memory_available_pct": "unknown",
            "disk_available_pct": "unknown",
            "postgres_connections": "unknown",
        }
    raw = json.loads(Path(path).read_text())
    captured = parse_time(raw.get("captured_at"))
    stale_s = None if captured is None else round((as_of - captured).total_seconds(), 3)
    cpu_total = raw.get("cpu_total_delta") or 0
    cpu_idle = raw.get("cpu_idle_delta") or 0
    mem_total = raw.get("memory_total_kib") or 0
    mem_avail = raw.get("memory_available_kib") or 0
    disk_total = raw.get("root_size_bytes") or 0
    disk_avail = raw.get("root_available_bytes") or 0
    return {
        "source": Path(path).name,
        "captured_at": raw.get("captured_at"),
        "stale": stale_s is None or stale_s > HOST_FRESH_S,
        "stale_interval_s": "unknown" if stale_s is None else stale_s,
        "cpu_busy_pct": None if not cpu_total else round(100 * (1 - cpu_idle / cpu_total), 2),
        "memory_available_pct": None if not mem_total else round(100 * mem_avail / mem_total, 2),
        "disk_available_pct": None if not disk_total else round(100 * disk_avail / disk_total, 2),
        "postgres_connections": raw.get("postgres_connections", "unknown"),
        "postgres_deadlocks_total": raw.get("postgres_deadlocks_total", "unknown"),
    }


def build_historical(asks_path, timings_path, host_path=None):
    as_of, asks, validation = load_asks(asks_path)
    if as_of is None:
        return {
            "provenance": "historical-staging-2026-12-18",
            "sample": "historical sample",
            "validation": validation,
            "unknown": {name: "unknown" for name in UNKNOWN},
        }
    timings, timing_conflicts = load_timings(timings_path)
    routes, overnight_start, overnight_end, today_start, hour_start, four_start = by_route(asks, as_of)
    windows = {
        "trailing_hour": window_counts(asks, hour_start, as_of),
        "trailing_four_hours": window_counts(asks, four_start, as_of),
        "america_chicago_today": window_counts(asks, today_start, as_of),
        "all_captured": window_counts(asks, min(row["recorded"] for row in asks), as_of),
    }
    in_overnight = [row for row in asks if overnight_start <= row["recorded"] < overnight_end]
    queue = [row for row in join_timings(asks, timings) if row["answer_recorded"] is None]
    return {
        "provenance": "historical-staging-2026-12-18",
        "sample": "historical sample",
        "continuous_monitoring": False,
        "controls_execution": False,
        "as_of": iso(as_of),
        "source_time_meaning": "message timestamp, not confirmed commit time",
        "validation": validation,
        "timing_conflicts": timing_conflicts,
        "unknown": {name: "unknown" for name in UNKNOWN},
        "not_inferred": {"pickup": False, "execution": False, "charge": False, "outage": False},
        "routes": routes,
        "windows": windows,
        "overnight": {
            "start_utc": iso(overnight_start),
            "end_utc": iso(overnight_end),
            "asks_recorded_in_window": len(in_overnight),
            "answers_recorded_by_window_end": sum(
                1 for row in in_overnight if row["answer"] is not None and row["answer"] <= overnight_end
            ),
            "missing_answer_evidence": sum(1 for row in in_overnight if row["answer"] is None),
        },
        "timelines": join_timings(asks, timings),
        "queue": queue,
        "retries": {
            "ledger_attempts_gt_one": sum(
                1 for row in timings.values() if isinstance(row.get("attempts"), int) and row["attempts"] > 1
            ),
            "api_retry": "unknown",
        },
        "spending": {
            "known_micros": None,
            "coverage": "unknown",
            "display": "unpriced",
        },
        "host": host_view(host_path, as_of),
        "last_heartbeat": "unknown",
        "recovery_at": "unknown",
        "missing_sources": [
            "visibility", "pickup", "execution start", "API retries", "usage",
            "caps", "worker heartbeat", "clock skew", "recovery gap",
        ],
    }
