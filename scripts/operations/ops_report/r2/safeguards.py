"""Redaction and clock checks. Synthetic canaries must not leave the function."""

from __future__ import annotations

from datetime import datetime, timezone

CANARIES = ("CANARY-TITLE-91", "CANARY-PROMPT-92", "CANARY-ACCT-93", "CANARY-NEST-94")
ALLOWED_ERRORS = {"conflicting event id", "invalid timestamp"}
IDENTITY = ("ask", "work", "spend_micros")


def _walk(value, leaked):
    if isinstance(value, dict):
        for item in value.values():
            _walk(item, leaked)
    elif isinstance(value, list):
        for item in value:
            _walk(item, leaked)
    elif isinstance(value, str):
        for canary in CANARIES:
            if canary in value:
                leaked.append(canary)


def _timestamp(value):
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise ValueError("invalid timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        raise ValueError("invalid timestamp") from None
    if parsed.tzinfo is None:
        raise ValueError("invalid timestamp")
    return parsed.astimezone(timezone.utc)


def _disagrees(left, right):
    if left.get("instance") != right.get("instance") or left.get("event") != right.get("event"):
        return False
    for field in IDENTITY:
        if field not in left and field not in right:
            continue
        if left.get(field) != right.get(field):
            return True
    return False


def render(rows):
    leaked = []
    table = []
    for index, row in enumerate(rows):
        if any(_disagrees(prior, row) for prior in rows[:index]):
            raise ValueError("conflicting event id")
        source = _timestamp(row.get("source_at"))
        observed = _timestamp(row.get("observed_at"))
        if source is None or observed is None:
            skew = "unknown"
        else:
            skew = round((observed - source).total_seconds(), 3)
        table.append({
            "event": row.get("event"),
            "source_at": "unknown" if source is None else row["source_at"],
            "observed_at": "unknown" if observed is None else row["observed_at"],
            "skew_s": skew,
        })
    export = {"rows": table}
    _walk(export, leaked)
    return {"table": table, "export": export, "error": "", "leaked": leaked}


def conflict_error(rows):
    try:
        render(rows)
    except ValueError as exc:
        message = str(exc) if str(exc) in ALLOWED_ERRORS else "invalid input"
        return {"message": message, "leaked": [canary for canary in CANARIES if canary in message]}
    return {"message": "", "leaked": []}
