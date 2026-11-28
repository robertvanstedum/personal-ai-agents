"""Registry coverage over saved observations (WS3 C3.2, smallest slice; contract OPS_REGISTRY_COVERAGE_BUILD_CONTRACT_v0.1).

Pure and offline: it compares what is **registered** (``config/scheduled_jobs.json`` through the existing parser, plus
a small selected service register) with what was **observed** in saved, typed observation envelopes, through
**reviewed exact bindings**. It never collects, runs a command, evaluates shell, guesses an identity from a name,
retires a row or judges whether a job failed.

**Comparison identity** (Codex C3.2 review 1): ``(host, environment, collector, namespace, plane)``. A staging
observation never answers for production, and a source definition (``plane=source``) never answers for an installed
(``configured``) or ``runtime`` binding; neither can replace the other in the index.

**Evidence validity** (review 2), one rule for bound and unbound rows: an ``invalid`` or ``unavailable`` envelope, or
one dated in the future, establishes nothing, positive or negative. ``partial`` may establish a positive but never an
absence. Without a freshness policy every result is *historical*; with ``max_age_s`` an older envelope is *stale* (its
positives kept and marked, no absence). Each row carries ``evidence``: current | historical | stale | none.

**Scope** (review 3): the bindings document declares ``selected_scope`` ``{hosts, environment, exclude}``. Every
registered job and selected service on those hosts without a binding is reported ``identity_unresolved`` (flag
``unbound``); an excluded id is ``out_of_scope`` (flag ``excluded``). Expectations on other hosts are not reported.

**Provenance** (review 4): ``evidence_index`` records each envelope used (snapshot, host, environment, collector,
namespace, plane, observed_at, status, scope, the *asserted* source hash, and the hash of the envelope bytes actually
read), and every row references the envelopes it used.

Results: registered_observed, observed_unregistered, identity_unresolved, registered_not_observed, retired_observed,
retired_not_observed, observation_unknown, out_of_scope. Flags: historical, stale, future, partial_collection,
uninstrumented, trap_declared, unbound, excluded.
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
EVIDENCE = ("current", "historical", "stale", "none")
SKEW_S = 60
_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")
_HOST = re.compile(r"^[a-z0-9][a-z0-9_-]{0,23}$")
_ENV = re.compile(r"^[a-z][a-z0-9-]{0,23}$")       # "unscoped" is used only when no scope was declared
_SHA = re.compile(r"^[0-9a-f]{64}$")


class CoverageInputError(ValueError):
    """An input breaks the contract. The message is a fixed code; it never contains input values."""


@dataclass
class Envelope:
    snapshot_id: str
    host: str
    environment: str
    collector: str
    namespace: str
    plane: str
    observed_at: datetime
    status: str
    scope: str
    provenance: str
    input_sha256: str | None = None
    items: dict = field(default_factory=dict)
    duplicates: int = 0

    @property
    def key(self) -> tuple:
        return (self.host, self.environment, self.collector, self.namespace, self.plane)

    @property
    def ref(self) -> str:
        return hashlib.sha256("\x1f".join((self.snapshot_id, *self.key)).encode()).hexdigest()[:12]


def parse_envelope(doc, input_sha256: str | None = None) -> Envelope:
    if not isinstance(doc, dict) or doc.get("schema_version") != 1:
        raise CoverageInputError("envelope_schema")
    for key in ("snapshot_id", "host", "environment", "collector", "namespace", "plane", "status", "scope",
                "provenance_sha256"):
        if not isinstance(doc.get(key), str) or not doc[key]:
            raise CoverageInputError("envelope_field")
    if doc["collector"] not in COLLECTORS or doc["plane"] not in PLANES or doc["status"] not in STATES:
        raise CoverageInputError("envelope_enum")
    if not _HOST.match(doc["host"]) or not _ENV.match(doc["environment"]) or not _SHA.match(doc["provenance_sha256"]):
        raise CoverageInputError("envelope_field")
    observed = status.parse_time(doc.get("observed_at"))
    if observed is None or not isinstance(doc.get("items"), list):
        raise CoverageInputError("envelope_field")
    env = Envelope(doc["snapshot_id"], doc["host"], doc["environment"], doc["collector"], doc["namespace"], doc["plane"],
                   observed, doc["status"], doc["scope"], doc["provenance_sha256"], input_sha256)
    for item in doc["items"]:
        native = item.get("native_id") if isinstance(item, dict) else None
        if not isinstance(native, str) or not native:
            if env.status == "complete":
                env.status = "partial"                   # an entry that could not be read: the scope is not complete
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
    environment: str
    plane: str
    mode: str
    entries: tuple                                     # ((collector, namespace, native_id), ...)


def parse_bindings(doc, reg, services: dict) -> tuple[list[Target], set, dict]:
    """Reviewed bindings. Returns (targets, complete_scopes, selected_scope). Refuses unknown targets, cross-host
    bindings, one native identity bound twice, duplicate targets, and missing environment or plane."""
    if not isinstance(doc, dict) or doc.get("schema_version") != 1 or not isinstance(doc.get("targets"), list):
        raise CoverageInputError("bindings_schema")
    seen_native, seen_target, targets = {}, set(), []
    for raw in doc["targets"]:
        if not isinstance(raw, dict) or raw.get("kind") not in ("job", "service") or raw.get("mode") not in ("all", "any"):
            raise CoverageInputError("binding_field")
        tid, host, envname, plane = raw.get("id"), raw.get("host"), raw.get("environment"), raw.get("plane")
        if not (isinstance(tid, str) and _ID.match(tid) and isinstance(host, str) and _HOST.match(host)
                and isinstance(envname, str) and _ENV.match(envname) and plane in PLANES):
            raise CoverageInputError("binding_field")
        if raw["kind"] == "job":
            job = reg.get(tid)
            if job is None or job.host != host:
                raise CoverageInputError("binding_unknown_or_cross_host")
        else:
            svc = services.get(tid)
            if svc is None or svc["host"] != host:
                raise CoverageInputError("binding_unknown_or_cross_host")
        if (raw["kind"], tid, host, envname, plane) in seen_target:
            raise CoverageInputError("binding_duplicate_target")
        seen_target.add((raw["kind"], tid, host, envname, plane))
        entries = []
        for e in raw.get("entries") or []:
            if not isinstance(e, dict) or e.get("collector") not in COLLECTORS:
                raise CoverageInputError("binding_field")
            ns, native = e.get("namespace"), e.get("native_id")
            if not (isinstance(ns, str) and ns and isinstance(native, str) and native):
                raise CoverageInputError("binding_field")
            ident = (host, envname, e["collector"], ns, plane, native)
            if ident in seen_native and seen_native[ident] != (raw["kind"], tid):
                raise CoverageInputError("binding_ambiguous")
            seen_native[ident] = (raw["kind"], tid)
            entries.append((e["collector"], ns, native))
        if not entries:
            raise CoverageInputError("binding_field")
        targets.append(Target(raw["kind"], tid, host, envname, plane, raw["mode"], tuple(entries)))
    scopes = set()
    for s in doc.get("complete_scopes") or []:
        if not (isinstance(s, dict) and s.get("collector") in COLLECTORS and s.get("plane") in PLANES
                and isinstance(s.get("host"), str) and isinstance(s.get("environment"), str)
                and isinstance(s.get("namespace"), str)):
            raise CoverageInputError("binding_field")
        scopes.add((s["host"], s["environment"], s["collector"], s["namespace"], s["plane"]))
    sel = doc.get("selected_scope")
    if not (isinstance(sel, dict) and isinstance(sel.get("hosts"), list) and isinstance(sel.get("environment"), str)
            and all(isinstance(h, str) and _HOST.match(h) for h in sel["hosts"]) and _ENV.match(sel["environment"])
            and all(isinstance(x, str) for x in sel.get("exclude") or [])):
        raise CoverageInputError("selected_scope")
    return targets, scopes, {"hosts": tuple(sel["hosts"]), "environment": sel["environment"],
                             "exclude": tuple(sel.get("exclude") or ())}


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
    """One envelope per comparison identity (the latest). The same snapshot with a different asserted provenance is a
    changed input and is refused."""
    by_snapshot, out = {}, {}
    for e in envelopes:
        key = (e.snapshot_id, *e.key)
        if key in by_snapshot and by_snapshot[key] != e.provenance:
            raise CoverageInputError("provenance_changed")
        by_snapshot[key] = e.provenance
        if e.key not in out or e.observed_at > out[e.key].observed_at:
            out[e.key] = e
    return out


def _validity(e: Envelope, now: datetime, policy: dict | None) -> tuple[bool, bool, str]:
    """(may_show_presence, may_show_absence, evidence)."""
    if e.status in ("invalid", "unavailable") or (e.observed_at - now).total_seconds() > SKEW_S:
        return False, False, "none"
    if policy and policy.get("max_age_s"):
        if (now - e.observed_at).total_seconds() > policy["max_age_s"]:
            return True, False, "stale"
        timing = "current"
    else:
        timing = "historical"
    return True, e.status == "complete", timing


def _worst_evidence(values) -> str:
    order = {"none": 0, "stale": 1, "historical": 2, "current": 3}
    vals = [v for v in values]
    return min(vals, key=lambda v: order[v]) if vals else "none"


def compare(reg, services: dict, targets: list[Target], complete_scopes: set, envelopes: list[Envelope],
            now: datetime, policy: dict | None = None, selected: dict | None = None) -> list[dict]:
    index = _index(envelopes)
    collected = {(h, env, c, p) for (h, env, c, _ns, p) in index}
    if selected is None:                               # no declared scope: every registered expectation is in it,
        selected = {"hosts": tuple({j.host for j in reg.jobs} | {v["host"] for v in services.values()}),
                    "environment": "unscoped", "exclude": ()}           # so a missing binding can never hide
    rows, bound, bound_targets = [], set(), set()
    for t in targets:
        if t.id in selected["exclude"]:
            for collector, ns, native in t.entries:    # its native identities are still known: never "unregistered"
                bound.add((t.host, t.environment, collector, ns, t.plane, native))
            continue                                   # deliberately excluded: reported as out_of_scope, not evaluated
        if t.environment == selected["environment"] or selected["environment"] == "unscoped":
            bound_targets.add((t.kind, t.id))          # only a binding in the selected environment covers it
        states, flags, evidence, refs = [], set(), [], []
        for collector, ns, native in t.entries:
            bound.add((t.host, t.environment, collector, ns, t.plane, native))
            env = index.get((t.host, t.environment, collector, ns, t.plane))
            if env is None:
                states.append("out_of_scope" if (t.host, t.environment, collector, t.plane) not in collected else "unknown")
                continue
            refs.append(env.ref)
            show_present, show_absent, timing = _validity(env, now, policy)
            if timing == "none":
                flags.add("future" if env.status not in ("invalid", "unavailable") else env.status)
                states.append("unknown")
                continue
            if timing in ("historical", "stale"):
                flags.add(timing)
            if env.status == "partial":
                flags.add("partial_collection")
            if native in env.items and show_present:
                states.append("present")
                evidence.append(timing)
            elif show_absent:
                states.append("absent")
                evidence.append(timing)
            else:
                states.append("unknown")
        if t.mode == "all":
            seen = ("observed" if states and all(s == "present" for s in states) else
                    "absent" if "absent" in states and "unknown" not in states and "out_of_scope" not in states else
                    "out_of_scope" if states and all(s == "out_of_scope" for s in states) else "unknown")
        else:
            seen = ("observed" if "present" in states else
                    "absent" if states and all(s == "absent" for s in states) else
                    "out_of_scope" if states and all(s == "out_of_scope" for s in states) else "unknown")
        active = _active(reg, services, t.kind, t.id, flags)
        result = _result(seen, active)
        rows.append({"target": f"{t.kind}:{t.id}", "host": t.host, "environment": t.environment, "plane": t.plane,
                     "source": t.entries[0][0], "result": result,
                     "evidence": _worst_evidence(evidence) if result not in ("observation_unknown", "out_of_scope") else "none",
                     "flags": sorted(flags), "evidence_refs": sorted(set(refs))})
    for key, env in index.items():
        host, envname, collector, ns, plane = key
        show_present, _absent, timing = _validity(env, now, policy)
        if not show_present:
            continue                                      # invalid, unavailable or future: no positive at all
        for native in env.items:
            if (host, envname, collector, ns, plane, native) in bound:
                continue
            flags = sorted({timing} & {"historical", "stale"} | ({"partial_collection"} if env.status == "partial" else set()))
            result = "observed_unregistered" if key in complete_scopes else "identity_unresolved"
            rows.append({"native": native, "namespace": ns, "host": host, "environment": envname, "plane": plane,
                         "source": collector, "result": result, "evidence": timing, "flags": flags,
                         "evidence_refs": [env.ref]})
    rows += _unbound_expectations(reg, services, bound_targets, selected)
    return rows


def _active(reg, services, kind, tid, flags) -> bool:
    if kind == "job":
        job = reg.get(tid)
        if job.evidence.get("kind") == "none":
            flags.add("uninstrumented")
        return not job.retired
    if services[tid]["trap"]:
        flags.add("trap_declared")
    return services[tid]["active"]


def _result(seen: str, active: bool) -> str:
    return {("observed", True): "registered_observed", ("observed", False): "retired_observed",
            ("absent", True): "registered_not_observed", ("absent", False): "retired_not_observed",
            ("unknown", True): "observation_unknown", ("unknown", False): "observation_unknown",
            ("out_of_scope", True): "out_of_scope", ("out_of_scope", False): "out_of_scope"}[(seen, active)]


def _unbound_expectations(reg, services, bound_targets, selected) -> list[dict]:
    rows = []
    expected = [("job", j.id, j.host, j.retired) for j in reg.jobs if j.host in selected["hosts"]]
    expected += [("service", sid, s["host"], not s["active"]) for sid, s in services.items() if s["host"] in selected["hosts"]]
    for kind, tid, host, retired in expected:
        if (kind, tid) in bound_targets:
            continue
        excluded = tid in selected["exclude"]
        rows.append({"target": f"{kind}:{tid}", "host": host, "environment": selected["environment"], "plane": "none",
                     "source": "none", "result": "out_of_scope" if excluded else "identity_unresolved",
                     "evidence": "none", "flags": sorted({"excluded" if excluded else "unbound"}
                                                         | ({"retired"} if retired else set())),
                     "evidence_refs": []})
    return rows


def evidence_index(envelopes: list[Envelope]) -> list[dict]:
    """The private record of every envelope read, so a saved report can be interpreted without the mutable inputs."""
    return [{"ref": e.ref, "snapshot_id": e.snapshot_id, "host": e.host, "environment": e.environment,
             "collector": e.collector, "namespace": e.namespace, "plane": e.plane,
             "observed_at": status.iso(e.observed_at), "status": e.status, "scope": e.scope,
             "asserted_provenance_sha256": e.provenance, "input_sha256": e.input_sha256,
             "items": len(e.items), "duplicates": e.duplicates} for e in envelopes]


def public_counts(rows: list[dict], aliases: dict) -> tuple[dict, int]:
    """Counts keyed by (host, source, result, evidence) from the committed alias allowlist; nothing else. Returns
    (counts, dropped). Native identities, namespaces, environments and target ids never appear."""
    hosts = set(aliases.get("hosts") or ())
    sources = set(aliases.get("coverage_sources") or ()) | {"none"}
    counts, dropped = {}, 0
    for r in rows:
        key = (r.get("host"), r.get("source"), r.get("result"), r.get("evidence"))
        if key[0] not in hosts or key[1] not in sources or key[2] not in RESULTS or key[3] not in EVIDENCE:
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
