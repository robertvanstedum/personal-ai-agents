"""Offline P2 evidence inventory and historical interpretation. See specs/partner-learning-p2.md."""
from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import sqlite3


def digest(data):
    """Identify one exact byte sequence without preserving its contents."""
    return hashlib.sha256(data).hexdigest()


def encode(value):
    """Canonical form for reproducible local comparisons."""
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False).encode()


def instant(value):
    """Require a dated, timezone-aware observation before comparing records."""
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
    for e in events:
        if not isinstance(e["visible_to"], list) or not set(e["visible_to"]) <= {"MC", "CoS"}:
            raise ValueError("invalid visibility list")
        if role not in e["visible_to"] or instant(e["available_at"]) > when:
            continue
        if e["id"] in seen or e["kind"] not in ("original", "forward", "summary"):
            raise ValueError("ambiguous occurrence")
        seen.add(e["id"])
        if not all(isinstance(e[k], str) and e[k].strip()
                   for k in ("id", "source", "revision", "claim", "value")):
            raise ValueError("incomplete provenance")
        if e.get("evaluation_allowed") is not True:
            continue
        grouped.setdefault(e["claim"], []).append(e)
    results = {}
    for claim, evidence in grouped.items():
        # Copies never vote. A conflicting direct version needs reconciliation by a reader.
        originals = {(e["source"], e["revision"], e["value"]) for e in evidence if e["kind"] == "original"}
        values = {item[2] for item in originals}
        state = "reported only" if not values else "contested" if len(values) > 1 else "direct"
        results[claim] = {"state": state, "distinct_originals": len(originals),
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
