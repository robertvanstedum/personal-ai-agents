"""Measure owner effort on comparable days. See specs/partner-effort-replication-p2.md."""
from collections import Counter
from datetime import date
from fractions import Fraction
import json
from zoneinfo import ZoneInfo

from .history import digest, encode
from .opening import _timestamp
from .returns import _hash, _object, _require, _token

HELP = ("relay", "repeat", "correction", "intervention")
MIX = ("delivery", "planning", "operations", "other")
MEASURES = ("complete", "wrong", "uncertain", "unintended_write")


def _admit(record):
    _require(record["access_current"] is True and record["evaluation_allowed"] is True)
    _require(all(record.get(k, False) is False for k in ("private", "revoked", "off_record", "withdrawn", "uat")))


def _day(batch, rows):
    decisions = [e for e in rows if e["kind"] == "decision"]
    help_rows = [e for e in rows if e["kind"] in HELP]
    mix = Counter(e["category"] for e in decisions)
    _require(set(mix) <= set(MIX))
    counts = Counter(e["kind"] for e in rows)
    complete = all(batch[key] is True for key in ("decisions_checked", "internal_checked", "external_checked"))
    for e in decisions:
        _require(all(e[key] is None or type(e[key]) is bool for key in MEASURES))
        _require(e["recovery_seconds"] is None or
                 (type(e["recovery_seconds"]) is int and e["recovery_seconds"] >= 0))
    outcomes = {key: dict(yes=sum(e[key] is True for e in decisions),
                          unknown=sum(e[key] is None for e in decisions)) for key in MEASURES}
    return dict(day=batch["day"], coverage="complete" if complete else "partial", decisions=len(decisions),
                mix=dict(mix), help=len(help_rows), relays=counts["relay"], explanations=counts["repeat"],
                corrections=counts["correction"], other=counts["intervention"],
                external=sum(e["channel"] == "external" for e in help_rows), outcomes=outcomes,
                recovery_seconds=[e["recovery_seconds"] for e in decisions if e["recovery_seconds"] is not None],
                per_100=round(100*len(help_rows)/len(decisions), 2) if complete and decisions else None)


def _compare(first, last):
    if not first["decisions"] or not last["decisions"]:
        return "no denominator"
    if any(day["coverage"] != "complete" for day in (first, last)):
        return "partial coverage"
    if any(first["mix"].get(k, 0)*last["decisions"] != last["mix"].get(k, 0)*first["decisions"] for k in MIX):
        return "different case mix"
    if any(v["unknown"] for day in (first, last) for v in day["outcomes"].values()):
        return "outcome evidence incomplete"
    if last["outcomes"]["unintended_write"]["yes"]:
        return "investigate unintended write"
    for key in MEASURES:
        a, b = (Fraction(day["outcomes"][key]["yes"], day["decisions"]) for day in (first, last))
        if (b < a if key == "complete" else b > a):
            return "review adverse outcome rate"
    a, b = (Fraction(d["help"], d["decisions"]) for d in (first, last))
    return "lower observed effort" if b < a else "higher observed effort" if b > a else "same observed effort"


def review(raw):
    """Input is a selection of reviewed events, not a dump of handoff files or messages."""
    packet = json.loads(raw, object_pairs_hook=_object)
    _admit(packet)
    _require(packet["schema"] == "owner-effort/1" and packet["environment"] == "production")
    installation = _token(packet["installation"])
    zone = ZoneInfo(_token(packet["timezone"]))
    batches = packet["days"]
    _require(isinstance(batches, list) and batches)
    days, seen = {}, {}
    for batch in batches:
        _admit(batch)
        day = date.fromisoformat(batch["day"]).isoformat()
        _require(day == batch["day"] and day not in days and isinstance(batch["events"], list))
        _require(all(type(batch[key]) is bool for key in ("decisions_checked", "internal_checked", "external_checked")))
        accepted = []
        for e in batch["events"]:
            _admit(e)
            _require(e["environment"] == "production" and e["installation"] == installation)
            _require(_timestamp(e["at"]).astimezone(zone).date().isoformat() == day)
            _require(e["kind"] in (*HELP, "decision") and e["channel"] in ("internal", "external"))
            key = _hash(e["event_sha256"])
            if key in seen:
                _require(seen[key] == encode(e))
                continue
            seen[key] = encode(e)
            accepted.append(e)
        days[day] = _day(batch, accepted)
    ordered = [days[d] for d in sorted(days)]
    comparison = _compare(ordered[0], ordered[-1]) if len(ordered) > 1 else "one day only"
    lines = ["# Owner effort", "", "First and last supplied days · " + comparison, "",
             "| Day | Coverage | Decisions | Owner interventions | Relays | Repeated explanations | Outside | Per 100 |",
             "|---|---|---|---|---|---|---|---|"]
    for d in ordered:
        rate = d["per_100"] if d["per_100"] is not None else "unknown"
        lines.append(f"| {d['day']} | {d['coverage']} | {d['decisions']} | {d['help']} | {d['relays']} | "
                     f"{d['explanations']} | {d['external']} | {rate} |")
    for d in ordered:
        detail = ", ".join(f"{k.replace('_',' ')} {v['yes']} ({v['unknown']} unknown)" for k,v in d["outcomes"].items())
        recovery = d["recovery_seconds"]
        lines += ["", f"{d['day']} · {detail}. Recovery seconds recorded for {len(recovery)} of {d['decisions']} decisions."]
    lines += ["", "Partial counts are lower bounds. Missing days are unmeasured. Rates alone cannot establish learning."]
    return dict(input_sha256=digest(raw), days=ordered, comparison=comparison, authority="none"), "\n".join(lines)+"\n"
