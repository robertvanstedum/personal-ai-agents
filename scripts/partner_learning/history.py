"""Offline P2 evidence inventory and historical interpretation. See specs/partner-learning-p2.md."""
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import re
import sqlite3


def digest(data):
    """Identify one exact byte sequence without preserving its contents."""
    return hashlib.sha256(data).hexdigest()


def encode(value):
    """Canonical form for reproducible local comparisons."""
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()


def instant(value):
    """Require a dated, timezone-aware observation before comparing records."""
    # Reject fractions the datetime parser would silently truncate at a decision boundary.
    if not isinstance(value, str) or re.search(r"[.,][0-9]{7}", value):
        raise ValueError("unsupported timestamp precision")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("missing timezone")
    return parsed.astimezone(timezone.utc)


def inventory(catalogue, index):
    """Compare session identities read-only. Never retrieve messages, titles or embeddings."""
    data = catalogue.read_bytes()
    sources = {}
    for row in json.loads(data).values():
        if row["kind"] != "session":
            continue
        key = digest(encode([row["provider"], row["id"]]))
        if key in sources:
            raise ValueError("duplicate source identity")
        sources[key] = {"provider": row["provider"], "year": str(row["date"])[:4]}
    indexed = {}
    db = sqlite3.connect(index.resolve(strict=True).as_uri() + "?mode=ro", uri=True)
    try:
        db.execute("PRAGMA query_only=ON")
        for provider, rid, edition, edition_hash, stamp, normalizer in db.execute(
            "SELECT provider,record_id,edition,edition_hash,indexed_at,normalizer FROM records "
            "WHERE state='indexed' AND kind='session' AND canary=0"
        ):
            key = digest(encode([provider, rid]))
            if key in indexed:
                raise ValueError("duplicate indexed identity")
            indexed[key] = {"provider": provider, "edition": edition,
                            "edition_hash": edition_hash, "indexed_at": stamp, "normalizer": normalizer}
    finally:
        db.close()
    if catalogue.read_bytes() != data:
        raise ValueError("catalogue changed during inventory")
    counts = Counter()
    rows = []
    for key in sorted(sources.keys() | indexed.keys()):
        status = ("both" if key in indexed else "source_only") if key in sources else "index_only"
        row = {**sources.get(key, {}), **indexed.get(key, {}), "identity": key, "presence": status}
        counts[row["provider"], status] += 1
        rows.append(row)
    body = {"catalogue_sha256": digest(data), "records": rows, "format": 1,
            "eligibility": {"training": False, "teaching": False, "evaluation": False}}
    body["snapshot_sha256"] = digest(encode(body))
    body["observed_utc"] = datetime.now(timezone.utc).isoformat()
    lines = ["# Local session inventory", "", body["observed_utc"], "",
             "| Source | Both | Catalogue only | Index only |", "|---|---:|---:|---:|"]
    for p in sorted({r["provider"] for r in rows}):
        lines.append(f"| {p} | {counts[p,'both']} | {counts[p,'source_only']} | {counts[p,'index_only']} |")
    lines.extend(["", "A shared identity does not verify the current edition, production visibility or permission to reuse it.",
                  "No transcript material was selected for teaching, evaluation or training."])
    return body, "\n".join(lines) + "\n"


def reconcile(events, role, cutoff):
    """Separate direct evidence from relays as of a chosen time. No event authorizes an effect."""
    when = instant(cutoff)
    if role not in ("MC", "CoS"):
        raise ValueError("unknown role")
    grouped, seen = {}, set()
    lineage, extracted = {}, {}
    for e in events:
        if not isinstance(e["visible_to"], list) or not set(e["visible_to"]) <= {"MC", "CoS"}:
            raise ValueError("invalid visibility list")
        if role not in e["visible_to"] or e.get("evaluation_allowed") is not True:
            continue
        # Current restrictions override an earlier evaluation grant in both historical views.
        if (any(e.get(k, False) is not False for k in ("private", "withdrawn", "revoked", "off_record", "uat"))
                or any(e.get(k, "on_record") != "on_record" for k in ("privacy_mode", "record_mode"))
                or e.get("access_current", True) is not True):
            continue
        # A shared publication time cannot stand in for two arrivals.
        arrival = e["available_at"]
        if isinstance(arrival, dict):
            if not set(arrival) <= set(e["visible_to"]):
                raise ValueError("unexpected recipient")
            arrival = arrival.get(role)
        elif len(e["visible_to"]) != 1:
            raise ValueError("provide each recipient's arrival")
        if arrival is None or instant(arrival) > when:
            continue
        if e.get("material", "work") in ("book", "assessment", "tutor"):
            continue
        if e.get("material", "work") != "work":
            raise ValueError("unknown material")
        if e.get("recorded_at") is not None and instant(e["recorded_at"]) > instant(arrival):
            raise ValueError("arrival precedes record")
        if e.get("scope", "statement") not in ("statement", "delivery", "read", "decision", "effect"):
            raise ValueError("unknown claim scope")
        origin = e.get("origin") if e.get("origin_verified") is True else None
        if origin is not None and (not isinstance(origin, str) or not origin or origin != origin.strip()):
            raise ValueError("use canonical origin identifiers")
        e = dict(e, origin=origin)
        if e["id"] in seen or e["kind"] not in ("original", "forward", "summary"):
            raise ValueError("ambiguous occurrence")
        seen.add(e["id"])
        if not all(isinstance(e[k], str) and e[k].strip()
                   for k in ("id", "source", "revision", "claim", "value")):
            raise ValueError("incomplete provenance")
        if e["kind"] == "original":
            key = (e["source"], e["revision"], e["claim"])
            if extracted.setdefault(key, e["value"]) != e["value"]:
                raise ValueError("inconsistent extraction")
            if origin and lineage.setdefault(e["source"], origin) != origin:
                raise ValueError("inconsistent source lineage")
        grouped.setdefault(e["claim"], []).append(e)
    results = {}
    for claim, evidence in grouped.items():
        # Copies never vote. A conflicting direct version needs reconciliation by a reader.
        originals = {(e["source"], e["revision"], e["value"]) for e in evidence if e["kind"] == "original"}
        values = {item[2] for item in originals}
        state = "reported only" if not values else "contested" if len(values) > 1 else "direct"
        scopes = {e.get("scope", "statement") for e in evidence}
        if len(scopes) != 1:
            raise ValueError("separate statements, receipts and effects")
        direct = [e for e in evidence if e["kind"] == "original"]
        known = {item["origin"] for item in direct if item["origin"]}
        results[claim] = {"state": state, "scope": scopes.pop(), "distinct_originals": len(originals),
                          "declared_origins": len(known),
                          "unattributed_direct_rows": sum(e.get("origin") is None for e in direct),
                          "versions": sorted(originals), "occurrences": sorted(e["id"] for e in evidence),
                          "conflicting_copy": bool(values) and any(e["value"] not in values for e in evidence)}
    return {"role": role, "cutoff": cutoff, "claims": results, "authority": "none"}


def catalogue(root, selection):
    """Hash selected documents under a trusted root. Return metadata only and flag missing or changed bytes."""
    root = root.resolve(strict=True)
    out = {}
    for entry in selection:
        key = entry["id"]
        if key in out or not key:
            raise ValueError("duplicate or empty reference")
        path = (root / entry["path"]).resolve()
        if not path.is_relative_to(root):
            raise ValueError("source outside library")
        actual = digest(path.read_bytes()) if path.is_file() else None
        expected = entry["sha256"]
        state = "missing" if actual is None else "matched" if actual == expected else "changed"
        out[key] = {"kind": entry["kind"], "expected": expected, "actual": actual, "state": state}
    return {"sources": out, "selection_sha256": digest(encode(selection)),
            "observed_utc": datetime.now(timezone.utc).isoformat(), "training": False}
