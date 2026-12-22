"""Scope B accounting. Read-only. Missing cost is not zero. A receipt is not execution."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import attribute
import report as g1

G1 = Path(__file__).resolve().parent


def format_amount(micros):
    if micros is None:
        return "unpriced"
    return f"{micros} micros"


def settle_late(rows):
    """Same settlement counts once even when the delivery ids differ."""
    seen = {}
    for row in rows:
        key = row["settlement_id"]
        prior = seen.get(key)
        if prior is None:
            seen[key] = row
            continue
        if prior["spend_micros"] != row["spend_micros"] or prior["attempt"] != row["attempt"]:
            raise ValueError("conflicting settlement")
    unique = list(seen.values())
    priced = [row for row in unique if row["spend_micros"] is not None]
    unpriced = [row for row in unique if row["spend_micros"] is None]
    parts = [format_amount(row["spend_micros"]) for row in unique]
    return {
        "source_settlements": len(unique),
        "observer_settlements": sum(1 for row in unique if row.get("monitor") == "up"),
        "known_micros": sum(row["spend_micros"] for row in priced) if priced else None,
        "coverage": "incomplete" if unpriced else "complete",
        "display": " ".join(parts),
        "zero_is_priced": any(row["spend_micros"] == 0 for row in priced),
    }


def after_stop(priced, later):
    """Keep the stopped turn's charge. Show the later attempt. Do not invent execution from a receipt."""
    charges = [{"attempt": priced["attempt"], "micros": priced["spend_micros"], "source": "priced_turn"}]
    disposition = later["disposition"]
    if disposition == "executed" and later.get("spend_micros") is not None:
        charges.append({
            "attempt": later["attempt"],
            "micros": later["spend_micros"],
            "source": "separate_billable_attempt",
        })
    return {
        "attempt_shown": later["attempt"],
        "disposition": disposition,
        "executed": disposition == "executed",
        "charges": charges,
        "inferred_from_receipt": False,
    }


def _parse(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.astimezone(timezone.utc)


def pause_and_recover(events, trustworthy_at, resumed_at, as_of, freshness_s):
    start = _parse(trustworthy_at)
    resumed = _parse(resumed_at)
    now = _parse(as_of)
    stale = (resumed - start).total_seconds() > freshness_s
    before, during, after = [], [], []
    for row in events:
        observed = _parse(row["observed_at"])
        if observed <= start:
            before.append(row)
        elif observed < resumed:
            during.append(row)
        else:
            after.append(row)
    seen = {}
    for row in before + during + after:
        key = (row["instance"], row["event"])
        prior = seen.get(key)
        if prior is None:
            seen[key] = row
            continue
        if prior["kind"] != row["kind"]:
            raise ValueError("conflicting event id")
    return {
        "unknown_since": trustworthy_at if stale else None,
        "gap_retained": stale and now >= resumed,
        "source_before": len(before),
        "source_during": len(during),
        "source_after": len(after),
        "backfill": len(seen),
        "observer_before_resume": len(before),
        "observer_after_resume": len(before) + len(after),
    }


def _threshold(seconds, limit):
    if seconds is None:
        return "unknown"
    return seconds > limit


def _g2_attempt(row, confirmed, outcome, settlement_id):
    lead = row.get("sender")
    if lead not in attribute.LEADS or row.get("attempt") is None:
        return None
    return {
        "kind": "attempt",
        "work": row["work"],
        "ask": row["ask"],
        "attempt": row["attempt"],
        "delivery_id": row["event"],
        "lead": lead,
        "route": "not-in-source",
        "billing": "unavailable",
        "requested_model": None,
        "served_model": None,
        "account_ref": None,
        "reserved_micros": None,
        "confirmed_micros": confirmed,
        "fallback_approved": False,
        "channel": "text",
        "outcome": outcome,
        "settlement_id": settlement_id,
        "allowance_id": None,
        "caller": lead,
    }


def _evidence(events):
    """Turn retry and usage rows into G2 attempts. The usage price is applied once."""
    prices = {}
    settlement_ids = {}
    for row in events:
        if row["kind"] != "usage" or row.get("attempt") is None or row.get("spend_micros") is None:
            continue
        key = (row["work"], row["ask"], row["attempt"])
        prior = prices.get(key)
        if prior is not None and prior != row["spend_micros"]:
            raise ValueError("conflicting settlement")
        prices[key] = row["spend_micros"]
        settlement_ids.setdefault(key, [])
        if row["event"] not in settlement_ids[key]:
            settlement_ids[key].append(row["event"])
    grouped = {}
    seen = set()
    for row in events:
        if row["kind"] not in ("api_error", "api_ok"):
            continue
        key = (row["work"], row["ask"], row["attempt"])
        if key in seen:
            continue
        seen.add(key)
        price = prices.get(key) if row["kind"] == "api_ok" else None
        settlement = settlement_ids.get(key, [None])[0] if price is not None else None
        built = _g2_attempt(row, price, "failed" if row["kind"] == "api_error" else "ok", settlement)
        if built is None:
            continue
        grouped.setdefault((row["work"], row["ask"]), []).append(built)
    ids = {}
    for key, values in settlement_ids.items():
        ids.setdefault((key[0], key[1]), [])
        for value in values:
            if value not in ids[(key[0], key[1])]:
                ids[(key[0], key[1])].append(value)
    return grouped, ids


def _statuses(events):
    found = {}
    for row in events:
        if row["kind"] == "api_ok":
            status = "unknown" if row["error"] is None else row["error"]
        elif row["kind"] == "api_error":
            status = row["error"]
        else:
            continue
        found.setdefault((row["work"], row["ask"]), []).append(status)
    return found


def join_asks(source_rows):
    built = g1.build(source_rows)
    ingested = g1.ingest(source_rows)
    joined = []
    for instance, payload in sorted(built["instances"].items()):
        events = ingested.get(instance, [])
        evidence, settlement_ids = _evidence(events)
        coverage = {(row["work"], row["ask"]): row for row in payload["coverage"]}
        api = {(row["work"], row["ask"]): row for row in payload["api"]}
        statuses = _statuses(events)
        for ask in payload["asks"]:
            key = (ask["work"], ask["ask"])
            cost = coverage[key]
            calls = api.get(key, {})
            attributed = attribute.attribute(evidence.get(key, []))
            joined.append({
                "instance": instance,
                "work": ask["work"],
                "ask": ask["ask"],
                "missing": ask["missing"],
                "idle_start_over_10s": _threshold(ask["seconds"]["pickup_to_start"], 10),
                "tokens": cost["tokens"],
                "spend_micros": cost["spend_micros"],
                "coverage": cost["coverage"],
                "attempts": calls.get("attempts", 0),
                "http_status": statuses.get(key, []),
                "attribution": {
                    "enforces_caps": attributed["enforces_caps"],
                    "fixture_only": attributed["fixture_only"],
                    "attempts": attributed["attempts"],
                    "unknown_attempts": attributed["unknown_attempts"],
                    "known_micros": attributed["known_micros"],
                    "settlement_ids": settlement_ids.get(key, []),
                },
            })
    tokens = sum(item["tokens"] for item in joined if item["tokens"] is not None)
    spend = sum(item["spend_micros"] for item in joined if item["spend_micros"] is not None)
    text = json.dumps(joined)
    return {
        "source_rows": len(source_rows),
        "unique_events": sum(len(rows) for rows in ingested.values()),
        "asks": len(joined),
        "tokens": tokens,
        "spend_micros": spend,
        "rows": sorted(joined, key=lambda item: (item["instance"], item["work"], item["ask"])),
        "historical_36_included": "36" in text and "34" in text,
    }
