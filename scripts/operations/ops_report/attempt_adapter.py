"""Read-only adapter for a sanitized attempt export. An alias never fills served_model."""

from __future__ import annotations

from collections import defaultdict

LEADS = {"mc", "cos"}
CHANNELS = {"text", "voice"}
BILLING = {"plan", "api", "unknown", "reservation", "settled"}
OUTCOMES = {"ok", "failed", "late", "unresolved", "reserved", "exhausted"}


class Rejected(ValueError):
    pass


def _token(value, name, required=True):
    if value is None:
        if required:
            raise Rejected(f"missing {name}")
        return None
    if not isinstance(value, str) or not value or len(value) > 80:
        raise Rejected(f"bad {name}")
    return value


def _money(value, name):
    if value is None:
        return None
    if type(value) is not int or isinstance(value, bool) or value < 0:
        raise Rejected(f"bad {name}")
    return value


def adapt_row(raw):
    if not isinstance(raw, dict):
        raise Rejected("row is not an object")
    lead = raw.get("lead")
    channel = raw.get("channel", "text")
    billing = raw.get("billing", "unknown")
    outcome = raw.get("outcome")
    if lead not in LEADS:
        raise Rejected("bad lead")
    if channel not in CHANNELS:
        raise Rejected("bad channel")
    if billing not in BILLING:
        raise Rejected("bad billing")
    if outcome not in OUTCOMES:
        raise Rejected("bad outcome")
    requested = _token(raw.get("requested_model"), "requested_model")
    served = _token(raw.get("served_model"), "served_model", required=False)
    alias = _token(raw.get("alias"), "alias", required=False)
    if served is None:
        served_status = "unknown"
    elif served != requested:
        served_status = "differs"
    else:
        served_status = "matches_requested"
    return {
        "attempt": _token(raw.get("attempt"), "attempt"),
        "delivery_id": _token(raw.get("delivery_id"), "delivery_id"),
        "lead": lead,
        "channel": channel,
        "alias": alias,
        "requested_model": requested,
        "served_model": served,
        "served_status": served_status,
        "served_inferred_from_alias": False,
        "billing": billing,
        "outcome": outcome,
        "reserved_micros": _money(raw.get("reserved_micros"), "reserved_micros"),
        "confirmed_micros": _money(raw.get("confirmed_micros"), "confirmed_micros"),
        "failed": outcome == "failed",
        "late": outcome == "late",
        "unresolved": outcome == "unresolved",
    }


def adapt(rows):
    accepted = []
    rejected = 0
    for raw in rows:
        try:
            accepted.append(adapt_row(raw))
        except Rejected:
            rejected += 1
    by_lead = defaultdict(lambda: {"text": 0, "voice": 0})
    buckets = {name: 0 for name in BILLING}
    known = {"plan": 0, "api": 0, "settled": 0}
    reserved = 0
    unknown_spend = []
    failed = []
    late = []
    unresolved = []
    seen = {}
    unique = []
    for row in accepted:
        key = row["delivery_id"]
        prior = seen.get(key)
        if prior is None:
            seen[key] = row
            unique.append(row)
            continue
        if prior != row:
            raise ValueError("conflicting delivery")
    for row in unique:
        by_lead[row["lead"]][row["channel"]] += 1
        buckets[row["billing"]] += 1
        if row["billing"] == "reservation":
            reserved += row["reserved_micros"] or 0
        elif row["billing"] in known and row["confirmed_micros"] is not None:
            known[row["billing"]] += row["confirmed_micros"]
        elif row["confirmed_micros"] is None and row["billing"] != "reservation":
            unknown_spend.append(row["attempt"])
        if row["failed"]:
            failed.append(row["attempt"])
        if row["late"]:
            late.append(row["attempt"])
        if row["unresolved"]:
            unresolved.append(row["attempt"])
    return {
        "attempts": len(unique),
        "rejected": rejected,
        "by_lead_channel": dict(by_lead),
        "billing_counts": buckets,
        "known_micros": known,
        "reserved_micros": reserved,
        "unknown_spend_attempts": unknown_spend,
        "failed_attempts": failed,
        "late_attempts": late,
        "unresolved_attempts": unresolved,
        "rows": unique,
        "served_never_taken_from_alias": True,
        "enforces_caps": False,
        "missing_evidence": MISSING_FOR_CODEX,
    }


def main(argv=None):
    import json
    import sys
    from pathlib import Path
    args = argv if argv is not None else sys.argv[1:]
    if not args:
        raise SystemExit("usage: attempt_adapter.py EXPORT.json")
    rows = json.loads(Path(args[0]).read_text())
    json.dump(adapt(rows), sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")


MISSING_FOR_CODEX = [
    {
        "field": "served_model",
        "why": "Must come from the gateway or provider response. An alias or route name is not evidence.",
        "hosts": ["production OpenClaw MC", "production OpenClaw CoS", "staging gateway"],
    },
    {
        "field": "requested_model",
        "why": "The catalogue or caller request before routing.",
        "hosts": ["MC conversation route", "CoS conversation route", "voice summary and intent"],
    },
    {
        "field": "billing",
        "why": "Plan, API, reservation or settled must be taken from the access path actually used.",
        "hosts": ["xAI / OpenAI / Anthropic plan sign-in state", "gateway spend logs"],
    },
    {
        "field": "confirmed_micros",
        "why": "Provider usage on the attempt. Null stays unknown. Do not print $0.0000.",
        "hosts": ["provider usage export", "gateway spend logs"],
    },
    {
        "field": "channel",
        "why": "text versus realtime voice, including voice summary and intent calls.",
        "hosts": ["voice-summary keys", "voice-intent keys", "chat routes"],
    },
    {
        "field": "outcome",
        "why": "failed, late and unresolved attempts must remain visible.",
        "hosts": ["worker attempt log", "restart queue"],
    },
    {
        "field": "plan_sign_in",
        "why": "Codex host read left plan sign-ins unverified.",
        "hosts": ["production", "staging"],
    },
]


if __name__ == "__main__":
    main()

