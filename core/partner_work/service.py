"""Local read-only skill checkpoints. Only the authenticated host calls this module."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
import os
import stat
import time
from uuid import uuid4

from .evidence import canonical, digest, token, revision, verify_evidence, MAX_DOCUMENTS, MAX_CLAIMS

MAX_TASKS = 16
_INTERNAL = {"python-supervisor", "python-cross-check"}


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _bound(value, lo, hi):
    return type(value) is int and lo <= value <= hi


def _reason(value):
    _require(isinstance(value, str) and value.strip() and len(value) <= 512, "Missing or oversized public reason")
    return value


class PartnerWork:
    """One private database per host-authorized scope. Use an immutable run ID."""

    def __init__(self, path, *, clock=time.time):
        self.path, self.clock = Path(path), clock
        _require(self.path.is_absolute() and not self.path.is_symlink(), "Private absolute checkpoint path required")
        fd = os.open(self.path, os.O_CREAT | os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
        try:
            info = os.fstat(fd)
            _require(stat.S_ISREG(info.st_mode) and not info.st_mode & 0o077 and info.st_nlink == 1
                     and info.st_uid == os.geteuid(), "Private file required")
        finally:
            os.close(fd)
        with self._transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS runs(id TEXT PRIMARY KEY, data TEXT NOT NULL)")
            db.execute("""CREATE TABLE IF NOT EXISTS audit(
                        id TEXT NOT NULL, seq INTEGER NOT NULL, event TEXT NOT NULL, PRIMARY KEY(id,seq))""")

    @contextmanager
    def _transaction(self):
        db = sqlite3.connect(str(self.path), timeout=10)
        try:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        finally:
            db.close()

    @staticmethod
    def _read(db, run_id):
        row = db.execute("SELECT data FROM runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            raise KeyError("No such run")
        saved = json.loads(row[0])
        events = []
        for (raw,) in db.execute("SELECT event FROM audit WHERE id=? ORDER BY seq", (run_id,)):
            event = json.loads(raw)
            signature = event.pop("sha256")
            if (event["ref"] != f"{run_id}#{len(events)+1}" or digest(event) != signature
                    or event["previous"] != (events[-1]["sha256"] if events else None)):
                raise RuntimeError("Inconsistent audit chain")
            events.append(dict(event, sha256=signature))
        if not events or events[-1]["snapshot"] != digest(saved):
            raise RuntimeError("Inconsistent checkpoint")
        return saved, events

    def _save(self, db, state, events, actor, action, **detail):
        rid, seq = state["id"], len(events) + 1
        event = dict(ref=f"{rid}#{seq}", at=self.clock(), actor=actor, action=action,
                     previous=events[-1]["sha256"] if events else None, snapshot=digest(state), **detail)
        event["sha256"] = digest(event)
        db.execute("INSERT INTO audit VALUES(?,?,?)", (rid, seq, canonical(event)))
        db.execute("INSERT OR REPLACE INTO runs VALUES(?,?)", (rid, canonical(state)))
        events.append(event)

    def start(self, run_id, lead, objective, assignments, *, timeout_s=600, max_calls=8,
              max_attempts=2, budget_micros=0, lease_s=30):
        _require(token(run_id) and token(lead) and lead not in _INTERNAL, "Invalid run or lead")
        _reason(objective)
        _require(_bound(timeout_s, 1, 86400) and _bound(max_calls, 1, 64) and _bound(max_attempts, 1, 4)
                 and _bound(budget_micros, 0, 10**10) and _bound(lease_s, 1, 3600), "Invalid limits")
        _require(isinstance(assignments, list) and 1 <= len(assignments) <= MAX_TASKS, "Invalid assignment count")
        intent = digest([run_id, lead, objective, assignments, timeout_s, max_calls, max_attempts, budget_micros, lease_s])
        now = self.clock()
        state = dict(id=run_id, lead=lead, objective=objective, intent=intent, deadline=now+timeout_s, lease_s=lease_s,
                     calls=0, max_calls=max_calls, max_attempts=max_attempts, budget_micros=budget_micros,
                     spent_micros=0, reserved_micros=0, external_cost_micros=None, stopped=False, tasks={})
        for row in assignments:
            _require(isinstance(row, dict) and all(token(row.get(k)) for k in ("id", "actor", "grant"))
                     and row["id"] not in state["tasks"] and row["actor"] != lead
                     and row["actor"] not in _INTERNAL, "Invalid assignment")
            ids = row.get("claim_ids")
            _require(isinstance(ids, list) and 1 <= len(ids) <= MAX_CLAIMS and all(map(token, ids))
                     and len(set(ids)) == len(ids), "Invalid claim scope")
            expires = row.get("expires", state["deadline"])
            cost = row.get("cost_micros", 0)
            _require(type(expires) in (int, float) and _bound(cost, 0, 10**10), "Invalid expiry or unknown price")
            state["tasks"][row["id"]] = dict(id=row["id"], actor=row["actor"], grant=row["grant"],
                claim_ids=ids, expires=expires, cost_micros=cost, state="queued", attempts=0)
        _require(sum(len(t["claim_ids"]) for t in state["tasks"].values()) <= 2 * MAX_CLAIMS,
                 "Too many assigned checks")
        with self._transaction() as db:
            if db.execute("SELECT 1 FROM runs WHERE id=?", (run_id,)).fetchone():
                saved, _ = self._read(db, run_id)
                _require(saved["intent"] == intent, "Run ID already used for another plan")
            else:
                self._save(db, state, [], lead, "planned", reason=objective,
                           assignments=[dict(task=t["id"], actor=t["actor"], grant=t["grant"],
                                             claim_ids=t["claim_ids"]) for t in state["tasks"].values()])
        return self.projection(run_id)

    def propose(self, run_id, task_id, *, lead, replacement, reason):
        with self._transaction() as db:
            state, events = self._read(db, run_id)
            t = state["tasks"][task_id]
            _require(lead == state["lead"] and t["state"] == "queued" and not state["stopped"]
                     and token(replacement) and replacement not in _INTERNAL
                     and replacement not in (lead, t["actor"]) and "proposal" not in t
                     and not t.get("transferred") and self.clock() < state["deadline"], "Invalid substitution")
            t["proposal"] = dict(actor=replacement, id="proposal-"+uuid4().hex)
            self._save(db, state, events, lead, "proposed", task=task_id, reason=_reason(reason),
                       replacement=replacement, proposal=t["proposal"]["id"])
            return t["proposal"]["id"]

    def transfer(self, run_id, task_id, *, lead, proposal, grant, expires, reason):
        """The host has already verified a new grant for this proposal, actor and exact scope."""
        with self._transaction() as db:
            state, events = self._read(db, run_id)
            task = state["tasks"][task_id]
            _require(lead == state["lead"] and task["state"] == "queued" and not state["stopped"]
                     and token(proposal) and task.get("proposal", {}).get("id") == proposal
                     and token(grant) and grant != task["grant"] and type(expires) in (float, int)
                     and self.clock() < min(expires, state["deadline"]), "Invalid or expired grant")
            prior = task["actor"]
            task.update(actor=task.pop("proposal")["actor"], expires=expires, grant=grant, transferred=True)
            self._save(db, state, events, lead, "transferred", task=task_id, prior=prior,
                       replacement=task["actor"], proposal=proposal, grant=grant, reason=_reason(reason))

    @staticmethod
    def _release(state, task):
        if task["state"] == "running":
            state["reserved_micros"] -= task["cost_micros"]
            del task["lease"], task["ticket"]

    def _hold(self, db, state, events, task, reason):
        self._release(state, task)
        task.update(state="held", reason=reason)
        self._save(db, state, events, "python-supervisor", "held", task=task["id"], reason=reason)

    def stop(self, run_id, *, lead, reason):
        with self._transaction() as db:
            state, events = self._read(db, run_id)
            _require(lead == state["lead"], "Only the assigned lead may stop")
            if not state["stopped"]:
                state["stopped"] = True
                for task in state["tasks"].values():
                    if task["state"] not in ("completed", "held"):
                        self._release(state, task)
                        task.update(state="held", reason="stopped")
                self._save(db, state, events, lead, "stopped", reason=_reason(reason))
        return self.projection(run_id)

    def _claim(self, run_id, task_id, actor, packet):
        with self._transaction() as db:
            state, events = self._read(db, run_id)
            t = state["tasks"][task_id]
            now = self.clock()
            if t["state"] in ("completed", "held") or state["stopped"] or actor != t["actor"]:
                return None
            if "proposal" in t and now < state["deadline"]:
                return None
            if now >= state["deadline"] or now >= t["expires"]:
                return self._hold(db, state, events, t, "timeout" if now >= state["deadline"] else "grant_expired")
            if t.get("packet", packet) != packet:
                return self._hold(db, state, events, t, "changed_inputs")
            if t["state"] == "running" and now < t["lease"]:
                return None
            if t["attempts"] >= state["max_attempts"] or state["calls"] >= state["max_calls"]:
                return self._hold(db, state, events, t, "attempt_limit" if t["attempts"] >= state["max_attempts"] else "call_limit")
            self._release(state, t)
            projected = state["reserved_micros"] + state["spent_micros"] + t["cost_micros"]
            if projected > state["budget_micros"]:
                # The other worker may relinquish its reservation. No dispatch while capacity is uncertain.
                if state["spent_micros"] + t["cost_micros"] <= state["budget_micros"]:
                    return None
                return self._hold(db, state, events, t, "budget_limit")
            if (state["calls"] + 1 >= state["max_calls"] or
                    state["budget_micros"] and projected * 5 >= state["budget_micros"] * 4):
                self._save(db, state, events, "python-supervisor", "low_reserve", task=task_id,
                           calls_remaining=state["max_calls"]-state["calls"],
                           available_micros=state["budget_micros"]-state["spent_micros"]-state["reserved_micros"])
            state["calls"] += 1
            state["reserved_micros"] += t["cost_micros"]
            t.update(state="running", packet=packet, ticket=uuid4().hex, attempts=t["attempts"]+1,
                     lease=min(now+state["lease_s"], state["deadline"], t["expires"]))
            self._save(db, state, events, actor, "pickup" if t["attempts"] == 1 else "resume",
                       task=task_id, grant=t["grant"], packet=packet, attempt=t["attempts"])
            return t["ticket"]

    def _finish(self, run_id, task_id, ticket, result):
        with self._transaction() as db:
            state, events = self._read(db, run_id)
            t = state["tasks"][task_id]
            if t["state"] != "running" or ticket != t["ticket"]:
                return
            now = self.clock()
            if now >= state["deadline"] or now >= t["expires"]:
                return self._hold(db, state, events, t, "timeout" if now >= state["deadline"] else "grant_expired")
            if now >= t["lease"]:
                return  # A late result is fenced. The next pass can resume.
            self._release(state, t)
            if result is None:
                t.update(state="retry")
                self._save(db, state, events, t["actor"], "verification_failed", task=task_id)
                if t["attempts"] >= state["max_attempts"] or state["calls"] >= state["max_calls"]:
                    self._hold(db, state, events, t, "retry_limit")
                return
            state["spent_micros"] += t["cost_micros"]
            t.update(state="completed", result=result)
            self._save(db, state, events, t["actor"], "checked", task=task_id, result=digest(result),
                       status=result["status"], citations=result["citations"], cost_micros=t["cost_micros"])
            tasks = list(state["tasks"].values())
            if all(row["state"] == "completed" for row in tasks):
                # Deterministic second pass sees fingerprints only. No authority to accept the research.
                state["challenge"] = self._challenge(tasks)
                self._save(db, state, events, "python-cross-check", "compared",
                           sources={row["id"]: digest(row["result"]) for row in tasks},
                           issues=state["challenge"], reason="Compare claims across independently scoped checks")

    @staticmethod
    def _challenge(tasks):
        """Check contradictions across separate scopes by fingerprint, without moving the underlying files."""
        issues, prior, seen, ids = [], {}, {}, set()
        for item in tasks:
            for citation in item.get("result", {}).get("citations", []):
                cid = citation["claim_id"]
                if cid in ids:
                    continue  # A second independent check of one claim is not a duplicate claim.
                ids.add(cid)
                topic = citation["subject_digest"]
                value = citation["statement_digest"]
                key = (topic, value, citation["artifact_id"], citation["revision"])
                if key in seen:
                    issues.append(dict(code="duplicate_claim", ref=cid, other=seen[key]))
                elif topic in prior and prior[topic][0] != value:
                    issues.append(dict(code="conflict", ref=cid, other=prior[topic][1]))
                seen.setdefault(key, cid)
                prior.setdefault(topic, (value, cid))
        return issues

    def projection(self, run_id):
        with self._transaction() as db:
            state, events = self._read(db, run_id)
        tasks = list(state["tasks"].values())
        for task in tasks:
            task.pop("ticket", None)
        statuses = {t.get("result", {}).get("status", "unknown") for t in tasks}
        state["issues"] = self._challenge(tasks)
        if "challenge" in state and state.pop("challenge") != state["issues"]:
            raise RuntimeError("Cross-check no longer reproducible")
        state["status"] = ("unknown" if state["stopped"] or "unknown" in statuses else
                           "contested" if "contested" in statuses or state["issues"] else "verified")
        return dict(state, events=events, scope="literal_evidence_only", interpretation_review_required=True)

    @staticmethod
    def _scope(task, artifacts, claims):
        allowed = set(task["claim_ids"])
        selected = [c for c in claims if c.get("id") in allowed]
        refs = {(c.get("artifact_id"), c.get("revision")) for c in selected}
        docs = [a for a in artifacts if (a.get("id"), a.get("revision")) in refs]
        return docs, selected

    def _freeze(self, run_id, packets):
        """One atomic snapshot for all workers. Mixed revisions must never produce a clean aggregate."""
        with self._transaction() as db:
            state, events = self._read(db, run_id)
            if state["stopped"]:
                return
            if "packets" not in state:
                state["packets"] = packets
                self._save(db, state, events, state["lead"], "inputs_bound", packets=packets)
                return
            changed = {tid for tid, value in packets.items() if value != state["packets"][tid]}
            if any(state["tasks"][tid]["state"] == "completed" for tid in changed):
                raise ValueError("Completed receipt is for a different packet")
            for tid in sorted(changed):
                task = state["tasks"][tid]
                if task["state"] != "held":
                    self._hold(db, state, events, task, "changed_inputs")

    def work(self, run_id, artifacts, claims):
        """One bounded pass. Retry by calling with the same packet after the lease or a retryable failure."""
        _require(isinstance(artifacts, list) and len(artifacts) <= MAX_DOCUMENTS and
                 isinstance(claims, list) and len(claims) <= MAX_CLAIMS and
                 all(isinstance(row, dict) and token(row.get("id")) and revision(row.get("revision"))
                     for row in artifacts+claims) and all(token(c.get("artifact_id")) for c in claims),
                 "Invalid evidence pack")
        # Freeze before concurrent access. Do not put evidence text in the checkpoint.
        frozen = canonical([artifacts, claims])
        _require(len(frozen) <= 8*1024*1024, "Evidence pack too large")
        artifacts, claims = json.loads(frozen)
        tasks = self.projection(run_id)["tasks"]
        scoped = {tid: self._scope(task, artifacts, claims) for tid, task in tasks.items()}
        packets = {tid: digest(scope) for tid, scope in scoped.items()}
        self._freeze(run_id, packets)

        def check(task):
            tid = task["id"]
            docs, selected = scoped[tid]
            ticket = self._claim(run_id, tid, task["actor"], packets[tid])
            if not ticket:
                return
            try:
                result = verify_evidence(docs, selected)
                if {c.get("id") for c in selected} != set(task["claim_ids"]):
                    result["status"] = "unknown"
                    result["issues"].append(dict(code="missing_claim", ref=task["id"], level="unknown"))
            except Exception:
                result = None
            self._finish(run_id, task["id"], ticket, result)

        with ThreadPoolExecutor(max_workers=min(len(tasks), 4)) as pool:
            list(pool.map(check, tasks.values()))
        return self.projection(run_id)
