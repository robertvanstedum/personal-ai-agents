"""Registry coverage over saved observations (WS3 C3.2, smallest slice; contract OPS_REGISTRY_COVERAGE_BUILD_CONTRACT_v0.1).

Pure and offline: it compares what is **registered** (``config/scheduled_jobs.json`` through the existing parser, plus
a small selected service register) with what was **observed** in saved, typed observation envelopes, through
**reviewed exact bindings**. It never collects, runs a command, evaluates shell, guesses an identity from a name,
retires a row or judges whether a job failed.

Inputs (JSON documents, schema_version 1):

* **observation envelope**: ``snapshot_id, host, environment, collector, namespace, plane, observed_at, status,
  scope, provenance_sha256, items`` with ``status`` one of complete | partial | unavailable | invalid (per namespace;
  an empty list proves absence only when that exact scope was completely enumerated). ``collector``: cron | systemd |
  launchd | compose | docker; ``plane``: source | configured | runtime. Each item is ``{native_id, state?}`` or
  ``{unparseable: true}`` (which makes the envelope partial). Items are private: never printed in public output.
* **bindings**: ``targets``: ``{kind: job|service, id, host, mode: all|any, entries: [{collector, namespace,
  native_id}]}``; ``complete_scopes``: the ``(host, collector, namespace)`` scopes whose bindings are reviewed as
  complete (only there can an unbound observation be ``observed_unregistered``).
* **services**: ``services``: ``{id, host, active}``; ``scope: "selected"`` (not exhaustive).
* **policy** (optional): ``{"max_age_s": N}``. Without it the comparison is *historical*: an absence is a fact about
  the recorded complete scope at its recorded time, never about the host now.

Results per target or unbound observation (fixed codes): registered_observed, observed_unregistered,
identity_unresolved, registered_not_observed, retired_observed, retired_not_observed, observation_unknown,
out_of_scope. Flags: historical, stale, uninstrumented (``evidence.kind == none``), trap_declared.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from core.jobs import status

COLLECTORS = ("cron", "systemd", "launchd", "compose", "docker")
PLANES = ("source", "configured", "runtime")
STATES = ("complete", "partial", "unavailable", "invalid")
RESULTS = ("registered_observed", "observed_unregistered", "identity_unresolved", "registered_not_observed",
           "retired_observed", "retired_not_observed", "observation_unknown", "out_of_scope")
SKEW_S = 60
_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")
_HOST = re.compile(r"^[a-z0-9][a-z0-9_-]{0,23}$")
_SHA = re.compile(r"^[0-9a-f]{64}$")


class CoverageInputError(ValueError):
    """An input breaks the contract. The message is a fixed code; it never contains input values."""


@dataclass
class Envelope:
    snapshot_id: str
    host: str
    collector: str
    namespace: str
    plane: str
    observed_at: datetime
    status: str
    provenance: str
    items: dict = field(default_factory=dict)          # native_id -> count
    duplicates: int = 0


def parse_envelope(doc) -> Envelope:
    if not isinstance(doc, dict) or doc.get("schema_version") != 1:
        raise CoverageInputError("envelope_schema")
    for key in ("snapshot_id", "host", "collector", "namespace", "plane", "status", "provenance_sha256"):
        if not isinstance(doc.get(key), str) or not doc[key]:
            raise CoverageInputError("envelope_field")
    if doc["collector"] not in COLLECTORS or doc["plane"] not in PLANES or doc["status"] not in STATES:
        raise CoverageInputError("envelope_enum")
    if not _HOST.match(doc["host"]) or not _SHA.match(doc["provenance_sha256"]):
        raise CoverageInputError("envelope_field")
    observed = status.parse_time(doc.get("observed_at"))
    if observed is None or not isinstance(doc.get("items"), list):
        raise CoverageInputError("envelope_field")
    env = Envelope(doc["snapshot_id"], doc["host"], doc["collector"], doc["namespace"], doc["plane"], observed,
                   doc["status"], doc["provenance_sha256"])
    for item in doc["items"]:
        if isinstance(item, dict) and item.get("unparseable") is True:
            if env.status == "complete":
                env.status = "partial"                   # an entry that could not be read: the scope is not complete
            continue
        native = item.get("native_id") if isinstance(item, dict) else None
        if not isinstance(native, str) or not native:
            if env.status == "complete":
                env.status = "partial"
            continue
        if native in env.items:
            env.duplicates += 1                          # counted, never inflating coverage
        env.items[native] = env.items.get(native, 0) + 1
    return env


@dataclass(frozen=True)
class Target:
    kind: str
    id: str
    host: str
    mode: str
    entries: tuple                                     # ((collector, namespace, native_id), ...)


def parse_bindings(doc, reg, services: dict) -> tuple[list[Target], set]:
    """Reviewed bindings. Rejects unknown targets, cross-host bindings, one native identity bound twice, and duplicate
    targets. Returns (targets, complete_scopes)."""
    if not isinstance(doc, dict) or doc.get("schema_version") != 1 or not isinstance(doc.get("targets"), list):
        raise CoverageInputError("bindings_schema")
    seen_native, seen_target, targets = {}, set(), []
    for raw in doc["targets"]:
        if not isinstance(raw, dict) or raw.get("kind") not in ("job", "service") or raw.get("mode") not in ("all", "any"):
            raise CoverageInputError("binding_field")
        tid, host = raw.get("id"), raw.get("host")
        if not (isinstance(tid, str) and _ID.match(tid) and isinstance(host, str) and _HOST.match(host)):
            raise CoverageInputError("binding_field")
        if raw["kind"] == "job":
            job = reg.get(tid)
            if job is None or job.host != host:
                raise CoverageInputError("binding_unknown_or_cross_host")
        else:
            svc = services.get(tid)
            if svc is None or svc["host"] != host:
                raise CoverageInputError("binding_unknown_or_cross_host")
        if (raw["kind"], tid, host) in seen_target:
            raise CoverageInputError("binding_duplicate_target")
        seen_target.add((raw["kind"], tid, host))
        entries = []
        for e in raw.get("entries") or []:
            if not isinstance(e, dict) or e.get("collector") not in COLLECTORS:
                raise CoverageInputError("binding_field")
            ns, native = e.get("namespace"), e.get("native_id")
            if not (isinstance(ns, str) and ns and isinstance(native, str) and native):
                raise CoverageInputError("binding_field")
            ident = (host, e["collector"], ns, native)
            if ident in seen_native and seen_native[ident] != (raw["kind"], tid):
                raise CoverageInputError("binding_ambiguous")
            seen_native[ident] = (raw["kind"], tid)
            entries.append((e["collector"], ns, native))
        if not entries:
            raise CoverageInputError("binding_field")
        targets.append(Target(raw["kind"], tid, host, raw["mode"], tuple(entries)))
    scopes = set()
    for s in doc.get("complete_scopes") or []:
        if not (isinstance(s, dict) and s.get("collector") in COLLECTORS and isinstance(s.get("host"), str)
                and isinstance(s.get("namespace"), str)):
            raise CoverageInputError("binding_field")
        scopes.add((s["host"], s["collector"], s["namespace"]))
    return targets, scopes


def parse_services(doc) -> dict:
    if not isinstance(doc, dict) or doc.get("schema_version") != 1 or not isinstance(doc.get("services"), list):
        raise CoverageInputError("services_schema")
    out = {}
    for raw in doc["services"]:
        if not (isinstance(raw, dict) and isinstance(raw.get("id"), str) and _ID.match(raw["id"])
                and isinstance(raw.get("host"), str) and _HOST.match(raw["host"]) and isinstance(raw.get("active"), bool)):
            raise CoverageInputError("service_field")
        if raw["id"] in out:
            raise CoverageInputError("service_duplicate")
        out[raw["id"]] = {"host": raw["host"], "active": raw["active"], "trap": bool(raw.get("monitoring_ref"))}
    return out


def _index(envelopes: list[Envelope]) -> dict:
    """One envelope per (host, collector, namespace): the latest. The same snapshot id with a different provenance
    hash is a changed input and is refused, never silently reused."""
    by_snapshot, out = {}, {}
    for e in envelopes:
        key = (e.snapshot_id, e.host, e.collector, e.namespace)
        if key in by_snapshot and by_snapshot[key] != e.provenance:
            raise CoverageInputError("provenance_changed")
        by_snapshot[key] = e.provenance
        scope = (e.host, e.collector, e.namespace)
        if scope not in out or e.observed_at > out[scope].observed_at:
            out[scope] = e
    return out


def _usable_for_absence(e: Envelope, now: datetime, policy: dict | None) -> tuple[bool, set]:
    flags = set()
    if (e.observed_at - now).total_seconds() > SKEW_S:
        return False, {"future"}
    if policy and policy.get("max_age_s"):
        if (now - e.observed_at).total_seconds() > policy["max_age_s"]:
            return False, {"stale"}
    else:
        flags.add("historical")
    return e.status == "complete", flags


def compare(reg, services: dict, targets: list[Target], complete_scopes: set, envelopes: list[Envelope],
            now: datetime, policy: dict | None = None) -> list[dict]:
    index = _index(envelopes)
    collected = {(h, c) for (h, c, _ns) in index}
    rows, bound = [], set()
    for t in targets:
        states, flags = [], set()
        for collector, ns, native in t.entries:
            bound.add((t.host, collector, ns, native))
            env = index.get((t.host, collector, ns))
            if env is None:
                states.append("out_of_scope" if (t.host, collector) not in collected else "unknown")
                continue
            if (env.observed_at - now).total_seconds() > SKEW_S:
                states.append("unknown")
                flags.add("future")
                continue
            if native in env.items:
                states.append("present")
                if policy and policy.get("max_age_s") and (now - env.observed_at).total_seconds() > policy["max_age_s"]:
                    flags.add("stale")
                elif not policy:
                    flags.add("historical")
                continue
            ok, f = _usable_for_absence(env, now, policy)
            flags |= f
            states.append("absent" if ok else "unknown")
        if t.mode == "all":
            seen = ("observed" if all(s == "present" for s in states) else
                    "absent" if "absent" in states and "unknown" not in states and "out_of_scope" not in states else
                    "out_of_scope" if all(s == "out_of_scope" for s in states) else "unknown")
        else:
            seen = ("observed" if "present" in states else
                    "absent" if states and all(s == "absent" for s in states) else
                    "out_of_scope" if all(s == "out_of_scope" for s in states) else "unknown")
        if t.kind == "job":
            job = reg.get(t.id)
            active = not job.retired
            if job.evidence.get("kind") == "none":
                flags.add("uninstrumented")
        else:
            active = services[t.id]["active"]
            if services[t.id]["trap"]:
                flags.add("trap_declared")
        result = {("observed", True): "registered_observed", ("observed", False): "retired_observed",
                  ("absent", True): "registered_not_observed", ("absent", False): "retired_not_observed",
                  ("unknown", True): "observation_unknown", ("unknown", False): "observation_unknown",
                  ("out_of_scope", True): "out_of_scope", ("out_of_scope", False): "out_of_scope"}[(seen, active)]
        rows.append({"target": f"{t.kind}:{t.id}", "host": t.host, "source": t.entries[0][0], "result": result,
                     "flags": sorted(flags)})
    for (host, collector, ns), env in index.items():
        for native in env.items:
            if (host, collector, ns, native) in bound:
                continue
            result = "observed_unregistered" if (host, collector, ns) in complete_scopes else "identity_unresolved"
            rows.append({"native": native, "namespace": ns, "host": host, "source": collector, "result": result,
                         "flags": [] if env.status == "complete" else ["partial_collection"]})
    return rows


def public_counts(rows: list[dict], aliases: dict) -> tuple[dict, int]:
    """Aggregate counts keyed by (host, source, result) from the committed alias allowlist; nothing else. Returns
    (counts, dropped). Native identities, namespaces and target ids never appear."""
    hosts, sources = set(aliases.get("hosts") or ()), set(aliases.get("coverage_sources") or ())
    counts, dropped = {}, 0
    for r in rows:
        key = (r.get("host"), r.get("source"), r.get("result"))
        if key[0] not in hosts or key[1] not in sources or key[2] not in RESULTS:
            dropped += 1
            continue
        counts[key] = counts.get(key, 0) + 1
    return counts, dropped


def import_docker_compact(path, host: str, environment: str) -> dict:
    """An observation envelope from a saved SSM compact inventory (``evidence/*-compact-inventory.json``): one docker
    runtime item per ``{"name": ...}`` line of its output. The original collection did not establish that every
    container namespace was enumerated (the SSM ``Success`` is command status), so the envelope is ``partial``."""
    raw = Path(path).read_bytes()
    doc = json.loads(raw)
    out = doc.get("StandardOutputContent") or ""
    observed = None
    items = []
    for line in out.splitlines():
        if line.startswith("OBSERVED_UTC "):
            observed = line.split(" ", 1)[1].strip()
        elif line.startswith("{"):
            try:
                row = json.loads(line)
            except ValueError:
                items.append({"unparseable": True})
                continue
            name = row.get("name") if isinstance(row, dict) else None
            items.append({"native_id": name.lstrip("/"), "state": row.get("state")} if isinstance(name, str)
                         else {"unparseable": True})
    if observed is None:
        raise CoverageInputError("import_no_time")
    moment = status.parse_time(observed.replace("+00:00", "Z"))
    return {"schema_version": 1, "snapshot_id": f"compact-{doc.get('CommandId', 'unknown')}", "host": host,
            "environment": environment, "collector": "docker", "namespace": "engine", "plane": "runtime",
            "observed_at": status.iso(moment), "status": "partial", "scope": "docker ps -a via SSM compact inventory",
            "provenance_sha256": hashlib.sha256(raw).hexdigest(), "items": items}
