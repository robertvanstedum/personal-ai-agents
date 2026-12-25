"""Read-only spend attribution. Reports. Does not enforce a cap or call a provider."""

from __future__ import annotations

import re

SECRET = re.compile(r"(sk-|xai-|bearer\s|-----BEGIN|password|api[_-]?key)", re.I)
ACCOUNT = re.compile(r"^acct-[a-z0-9-]{1,40}$")
TOKEN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,80}$")
BILLING = {"plan", "api", "local", "unavailable"}
LEADS = {"mc", "cos"}
CHANNELS = {"text", "voice"}


class Rejected(ValueError):
    pass


def _token(value, name, required=True, secret=True):
    if value is None and not required:
        return None
    if not isinstance(value, str) or not TOKEN.match(value) or (secret and SECRET.search(value)):
        raise Rejected(f"bad {name}")
    return value


def _money(value, name):
    if value is None:
        return None
    if type(value) is not int or value < 0:
        raise Rejected(f"bad {name}")
    return value


def validate(row):
    if not isinstance(row, dict):
        raise Rejected("row is not an object")
    safe_names = {"route", "requested_model", "served_model"}
    for name, value in row.items():
        if name in safe_names or not isinstance(value, str):
            continue
        if SECRET.search(value):
            raise Rejected("secret-shaped value")
    kind = row.get("kind")
    if kind not in {"attempt", "settlement", "reservation", "exhaustion"}:
        raise Rejected("bad kind")
    lead = row.get("lead")
    if lead not in LEADS:
        raise Rejected("bad lead")
    billing = row.get("billing")
    if billing not in BILLING:
        raise Rejected("bad billing")
    account = row.get("account_ref")
    if account is not None and not ACCOUNT.match(str(account)):
        raise Rejected("bad account_ref")
    channel = row.get("channel", "text")
    if channel not in CHANNELS:
        raise Rejected("bad channel")
    clean = {
        "kind": kind,
        "work": _token(row.get("work"), "work"),
        "ask": _token(row.get("ask"), "ask"),
        "attempt": _token(row.get("attempt"), "attempt", required=False),
        "delivery_id": _token(row.get("delivery_id"), "delivery_id"),
        "lead": lead,
        "route": _token(row.get("route"), "route", secret=False),
        "billing": billing,
        "requested_model": row.get("requested_model"),
        "served_model": row.get("served_model"),
        "account_ref": account,
        "reserved_micros": _money(row.get("reserved_micros"), "reserved_micros"),
        "confirmed_micros": _money(row.get("confirmed_micros"), "confirmed_micros"),
        "fallback_approved": bool(row.get("fallback_approved", False)),
        "channel": channel,
        "outcome": row.get("outcome"),
        "settlement_id": _token(row.get("settlement_id"), "settlement_id", required=False),
        "allowance_id": _token(row.get("allowance_id"), "allowance_id", required=False),
        "caller": _token(row.get("caller"), "caller", required=False),
        "api_starts": row.get("api_starts"),
    }
    if kind == "attempt" and clean["attempt"] is None:
        clean["unresolved"] = True
    if clean["api_starts"] is not None and (type(clean["api_starts"]) is not int or clean["api_starts"] < 0):
        raise Rejected("bad api_starts")
    return clean


def _dedupe(rows):
    seen = {}
    for raw in rows:
        row = validate(raw)
        prior = seen.get(row["delivery_id"])
        if prior is None:
            seen[row["delivery_id"]] = row
            continue
        if prior != row:
            raise Rejected("conflicting duplicate")
    return list(seen.values())


def attribute(rows):
    """Sum what the rows actually say. A missing price stays missing. A cap is not applied."""
    clean = _dedupe(rows)
    known = {"text": 0, "voice": 0}
    known_seen = {"text": False, "voice": False}
    unknown_attempts = []
    unresolved = []
    flagged = []
    settlements = set()
    reservations = {}
    refused = []
    api_starts = 0
    exhaustion_known_zero = False
    by_attempt = {}

    for row in clean:
        if row["kind"] == "reservation":
            bucket = reservations.setdefault(row["allowance_id"], [])
            bucket.append(row)
            continue
        if row["kind"] == "exhaustion":
            if row["api_starts"] == 0 and row["billing"] == "plan":
                exhaustion_known_zero = True
            continue
        if row["kind"] == "settlement":
            if row["settlement_id"] in settlements:
                continue
            settlements.add(row["settlement_id"])
            if row["confirmed_micros"] is None:
                unknown_attempts.append(row["attempt"])
            else:
                known[row["channel"]] += row["confirmed_micros"]
                known_seen[row["channel"]] = True
            continue
        if row["attempt"] is None:
            unresolved.append({"work": row["work"], "ask": row["ask"], "delivery_id": row["delivery_id"]})
            continue
        if row["attempt"] in by_attempt:
            continue
        by_attempt[row["attempt"]] = row
        if row["billing"] == "api" and row["outcome"] != "racing_lost":
            api_starts += 1
        switched = (
            row["requested_model"]
            and row["served_model"]
            and row["requested_model"] != row["served_model"]
        )
        plan_to_api = str(row["route"]).startswith("plan-") and row["billing"] == "api"
        if (switched or plan_to_api) and not row["fallback_approved"]:
            flagged.append({
                "work": row["work"],
                "ask": row["ask"],
                "attempt": row["attempt"],
                "requested_model": row["requested_model"],
                "served_model": row["served_model"],
                "billing": row["billing"],
            })
        if row["confirmed_micros"] is None:
            if row["outcome"] != "exhausted":
                unknown_attempts.append(row["attempt"])
        else:
            known[row["channel"]] += row["confirmed_micros"]
            known_seen[row["channel"]] = True

    reserved = 0
    for allowance, claims in reservations.items():
        claims = sorted(claims, key=lambda item: item["delivery_id"])
        winner = claims[0]
        reserved += winner["reserved_micros"] or 0
        for loser in claims[1:]:
            refused.append({"allowance_id": allowance, "caller": loser["caller"]})

    text_known = known["text"] if known_seen["text"] else None
    voice_known = known["voice"] if known_seen["voice"] else None
    api_known = 0 if exhaustion_known_zero and api_starts == 0 else None
    return {
        "enforces_caps": False,
        "fixture_only": True,
        "attempts": len(by_attempt),
        "known_micros": {"text": text_known, "voice": voice_known},
        "unknown_attempts": unknown_attempts,
        "unresolved": unresolved,
        "unapproved_fallback": flagged,
        "reserved_micros": reserved,
        "reservation_refused": refused,
        "api_starts": api_starts,
        "api_known_micros": api_known,
        "plan_rows": sum(1 for row in by_attempt.values() if row["billing"] == "plan"),
        "api_rows": sum(1 for row in by_attempt.values() if row["billing"] == "api"),
    }
