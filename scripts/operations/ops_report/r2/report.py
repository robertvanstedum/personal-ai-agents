#!/usr/bin/env python3
"""Local read-only operational report. Synthetic source only. No network."""

from __future__ import annotations

import json
import re
import sys
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

AS_OF = datetime(2026, 12, 17, 18, 0, tzinfo=timezone.utc)
CHICAGO = ZoneInfo("America/Chicago")
ROOT = Path(__file__).resolve().parent
SOURCE = ROOT / "source-v1.json"

FIELDS = {
    "v", "instance", "work", "ask", "event", "attempt", "sender", "recipient",
    "kind", "source_at", "observed_at", "error", "tokens", "spend_micros",
}
REQUIRED = {
    "v", "instance", "work", "ask", "event", "sender", "recipient", "kind",
    "source_at", "observed_at",
}
KINDS = {
    "committed", "visible", "picked_up", "started", "reply",
    "api_error", "api_ok", "usage", "pause", "stall", "present", "absent",
}
ROUTES = {
    ("mc", "codex"), ("mc", "claude"), ("mc", "grok"),
    ("cos", "codex"), ("cos", "claude"), ("cos", "grok"),
}
ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,80}$")
SECRET = re.compile(r"(sk-|xai-|bearer\s|-----BEGIN|password|api[_-]?key)", re.I)
STAGES = ("committed", "visible", "picked_up", "started", "reply")


class Rejected(ValueError):
    pass


def _id(value, name):
    if not isinstance(value, str) or not ID.match(value) or SECRET.search(value):
        raise Rejected(f"bad {name}")
    return value


def _time(value, name):
    if not isinstance(value, str):
        raise Rejected(f"bad {name}")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise Rejected(f"bad {name}") from None
    if parsed.tzinfo is None:
        raise Rejected(f"bad {name}")
    return parsed.astimezone(timezone.utc)


def validate(row):
    if not isinstance(row, dict):
        raise Rejected("row is not an object")
    extra = set(row) - FIELDS
    if extra:
        raise Rejected("unknown field")
    missing = [name for name in REQUIRED if name not in row or row[name] in (None, "")]
    if missing:
        raise Rejected("missing id or required field")
    if row["v"] != 1:
        raise Rejected("bad version")
    for name in ("instance", "work", "ask", "event"):
        _id(row[name], name)
    sender, recipient = _id(row["sender"], "sender"), _id(row["recipient"], "recipient")
    if (sender, recipient) not in ROUTES:
        raise Rejected("disallowed route")
    if row["kind"] not in KINDS:
        raise Rejected("disallowed kind")
    attempt = row.get("attempt")
    if attempt is not None:
        _id(attempt, "attempt")
    source_at, observed_at = _time(row["source_at"], "source_at"), _time(row["observed_at"], "observed_at")
    error = row.get("error")
    if error is not None and (type(error) is not int or isinstance(error, bool) or not 100 <= error <= 599):
        raise Rejected("bad error")
    tokens, spend = row.get("tokens"), row.get("spend_micros")
    for name, value in (("tokens", tokens), ("spend_micros", spend)):
        if value is not None and (type(value) is not int or isinstance(value, bool) or value < 0):
            raise Rejected(f"bad {name}")
    for value in row.values():
        if isinstance(value, str) and SECRET.search(value):
            raise Rejected("secret-shaped value")
    return {
        **row,
        "source_at": source_at,
        "observed_at": observed_at,
        "attempt": attempt,
        "error": error,
        "tokens": tokens,
        "spend_micros": spend,
    }


def ingest(rows):
    """Identical event ids collapse once per instance. Conflicts reject. Instances stay apart."""
    seen = {}
    for raw in rows:
        row = validate(raw)
        key = (row["instance"], row["event"])
        prior = seen.get(key)
        if prior is None:
            seen[key] = row
            continue
        if _signature(prior) != _signature(row):
            raise Rejected("conflicting duplicate")
    by_instance = defaultdict(list)
    for row in seen.values():
        by_instance[row["instance"]].append(row)
    for rows_ in by_instance.values():
        rows_.sort(key=lambda item: (item["source_at"], item["event"]))
    return dict(by_instance)


def _signature(row):
    return tuple(sorted((key, _plain(value)) for key, value in row.items()))


def _plain(value):
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%dT%H:%M:%SZ")
    return value


def _seconds(later, earlier):
    if later is None or earlier is None:
        return None
    return round((later - earlier).total_seconds(), 3)


def trace(events):
    grouped = defaultdict(list)
    for row in events:
        grouped[(row["work"], row["ask"])].append(row)
    asks = []
    for (work, ask), rows in sorted(grouped.items()):
        first = {}
        for row in rows:
            first.setdefault(row["kind"], row["source_at"])
        stages = {name: _plain(first.get(name)) if name in first else None for name in STAGES}
        visibility = _seconds(first.get("visible"), first.get("committed"))
        idle_start = _seconds(first.get("started"), first.get("picked_up"))
        asks.append({
            "work": work,
            "ask": ask,
            "stages": stages,
            "seconds": {
                "commit_to_visible": visibility,
                "visible_to_pickup": _seconds(first.get("picked_up"), first.get("visible")),
                "pickup_to_start": idle_start,
                "start_to_reply": _seconds(first.get("reply"), first.get("started")),
            },
            "over_target": {
                "visibility_over_2s": visibility is not None and visibility > 2,
                "idle_start_over_10s": idle_start is not None and idle_start > 10,
            },
            "missing": [name for name in STAGES if name not in first],
            "pickup_proves_execution": False,
        })
    return asks


def _windows(as_of):
    local = as_of.astimezone(CHICAGO)
    today = local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
    return {
        "last_1h": (as_of - timedelta(hours=1), as_of),
        "last_4h": (as_of - timedelta(hours=4), as_of),
        "today": (today, as_of),
    }


def routes(events, as_of=AS_OF):
    tables = {}
    for name, (start, end) in _windows(as_of).items():
        chosen = [row for row in events if start <= row["source_at"] <= end]
        buckets = defaultdict(list)
        for row in chosen:
            buckets[(row["sender"], row["recipient"])].append(row)
        lines = []
        for (sender, recipient), rows in buckets.items():
            asks = {(row["work"], row["ask"]) for row in rows if row["kind"] == "committed"}
            replied = {(row["work"], row["ask"]) for row in rows if row["kind"] == "reply"}
            open_ages = []
            for work, ask in asks - replied:
                committed = min(row["source_at"] for row in rows if row["kind"] == "committed" and (row["work"], row["ask"]) == (work, ask))
                open_ages.append(round((as_of - committed).total_seconds(), 3))
            errors = [row for row in rows if row["kind"] == "api_error"]
            api_ok = [row for row in rows if row["kind"] == "api_ok"]
            retry_asks = {(row["work"], row["ask"]) for row in errors} & {(row["work"], row["ask"]) for row in api_ok}
            lines.append({
                "sender": sender,
                "recipient": recipient,
                "committed_asks": len(asks),
                "open_age_s": open_ages or None,
                "errors": len(errors),
                "retries": len(retry_asks),
                "availability": "unknown",
                "stalls": "unknown",
                "pauses": "unknown",
            })
        lines.sort(key=lambda line: (-line["committed_asks"], line["sender"], line["recipient"]))
        tables[name] = lines
    return tables


def api_attempts(events):
    calls = [row for row in events if row["kind"] in ("api_error", "api_ok")]
    by_ask = defaultdict(list)
    for row in calls:
        by_ask[(row["work"], row["ask"])].append(row)
    found = []
    for key, rows in sorted(by_ask.items()):
        attempts = []
        seen = set()
        for row in rows:
            if row["attempt"] in seen:
                continue
            seen.add(row["attempt"])
            attempts.append({"attempt": row["attempt"], "result": row["error"] or 200})
        recoveries = 0
        saw_429 = False
        for item in attempts:
            if item["result"] == 429:
                saw_429 = True
            elif saw_429 and item["result"] == 200:
                recoveries += 1
                saw_429 = False
        found.append({
            "work": key[0],
            "ask": key[1],
            "attempts": len(attempts),
            "retries": max(0, len(attempts) - 1),
            "recoveries": recoveries,
            "detail": attempts,
            "traffic": "synthetic",
            "real_route_proof": "open",
        })
    return found


def coverage(events):
    usage = [row for row in events if row["kind"] == "usage"]
    committed = {(row["work"], row["ask"]) for row in events if row["kind"] == "committed"}
    by_ask = defaultdict(list)
    for row in usage:
        by_ask[(row["work"], row["ask"])].append(row)
    rows = []
    for work, ask in sorted(committed):
        items = by_ask.get((work, ask), [])
        if not items:
            rows.append({"work": work, "ask": ask, "coverage": "missing", "tokens": None, "spend_micros": None})
            continue
        known_tokens = [row["tokens"] for row in items if row["tokens"] is not None]
        known_spend = [row["spend_micros"] for row in items if row["spend_micros"] is not None]
        partial = len(known_tokens) != len(items) or len(known_spend) != len(items)
        rows.append({
            "work": work,
            "ask": ask,
            "coverage": "partial" if partial else "complete",
            "tokens": sum(known_tokens) if known_tokens else None,
            "spend_micros": sum(known_spend) if known_spend else None,
        })
    return rows


def host_view(snapshot):
    if not snapshot:
        return {"status": "unknown", "cpu": "unknown", "memory": "unknown", "disk": "unknown", "database": "unknown"}
    return snapshot


def outage(events, gap_start, gap_end, as_of=AS_OF):
    """Hide observations inside the gap. The gap remains after later events resume."""
    visible = [row for row in events if not (gap_start < row["observed_at"] < gap_end)]
    source_asks = {(row["work"], row["ask"]) for row in events if row["kind"] == "committed"}
    seen_asks = {(row["work"], row["ask"]) for row in visible if row["kind"] == "committed"}

    def spend(rows):
        return sum(row["spend_micros"] or 0 for row in rows if row["kind"] == "usage" and row["spend_micros"] is not None)

    return {
        "unknown_since": _plain(gap_start),
        "gap": [_plain(gap_start), _plain(gap_end)],
        "gap_retained_after_resume": as_of > gap_end,
        "source_committed_asks": len(source_asks),
        "observer_committed_asks": len(seen_asks),
        "source_spend_micros": spend(events),
        "observer_spend_micros": spend(visible),
        "classification": "observer_gap" if source_asks - seen_asks else "no_source_loss",
        "agent_outage": False,
        "live_cap_check": "open",
        "overnight_observer": "open",
    }


def build(rows, as_of=AS_OF, snapshot=None, gap=None):
    by_instance = ingest(rows)
    instances = {}
    for instance, events in sorted(by_instance.items()):
        skew = [
            round((row["observed_at"] - row["source_at"]).total_seconds(), 3)
            for row in events
        ]
        instances[instance] = {
            "clock": "source_at is the measurement. observed_at is the monitor. Equal values are not a skew measurement.",
            "max_abs_skew_s": max((abs(item) for item in skew), default=None),
            "asks": trace(events),
            "routes": routes(events, as_of),
            "api": api_attempts(events),
            "coverage": coverage(events),
            "host": host_view(snapshot),
            "outage": outage(
                events,
                gap[0] if gap else datetime(2026, 12, 17, 15, 59, tzinfo=timezone.utc),
                gap[1] if gap else datetime(2026, 12, 17, 17, 9, tzinfo=timezone.utc),
                as_of,
            ),
        }
    return {
        "v": 1,
        "as_of": _plain(as_of),
        "zone": "America/Chicago",
        "controls_execution": False,
        "instances": instances,
    }


def main():
    rows = json.loads(SOURCE.read_text())
    report = build(rows)
    text = json.dumps(report, indent=2, sort_keys=True)
    sys.stdout.write(text + "\n")
    (ROOT / "report.json").write_text(text + "\n")


if __name__ == "__main__":
    main()
