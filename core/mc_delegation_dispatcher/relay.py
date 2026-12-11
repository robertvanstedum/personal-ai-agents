"""The jobs-manager relay for delegated work (same interface as minimoi_portal/guild_ui/mc/job_relay.JobRelay).

The portal's JobManager already gives a delegated job everything the owner sees: a live line in the
conversation, Stop, a durable lifecycle and exactly one result note. This relay puts the job in the
dispatcher queue for the Mac runner instead of on MC's own runtime, and reports its state back.

``RoutingRelay`` sends a job to this relay when its spec names a delegate agent ("claude-code", "codex" or
"grok"), and everything else to MC's runtime relay, so ordinary MC jobs are unchanged.
"""
from __future__ import annotations

import logging

from .store import LEASE_SECONDS, DispatcherStore

_log = logging.getLogger("mc_delegation")

DELEGATE_AGENTS = ("claude-code", "codex", "grok")
# Codex runs on Robert's plan: research only, 30 minutes per job (Robert, 26 Oct). Codex builds are built on the Mac but
# held until Codex runs under the builders' read rules (cross review, 10 Dec); add "build" here then. Grok CLI (10 Dec)
# runs on his plan as well, fenced on the Mac: research at 30 minutes, builds at a build's 60.
CODEX_SCOPES, CODEX_DEADLINE_S = ("research",), 30 * 60
PLAN_AGENTS = ("codex", "grok")              # no dollar cap: the deadline (and Grok's turn limit) bound the job
# A build (#693; Robert, 27 Nov 2026: 60 minutes; raised from 5 to 10 USD by Robert, 10 Dec 2026). Research stays at 2 USD
# and what the job asks (30 min).
BUILD_COST_CAP_USD, BUILD_DEADLINE_S = 10.0, 60 * 60
_MAP = {"queued": "running", "claimed": "running", "running": "running", "completed": "completed",
        "cancelled": "stopped", "failed": "failed", "refused": "failed", "timed_out": "failed",
        "output_limit": "failed", "interrupted": "failed",
        # Version 2's: an item waiting on a decision, lapsed, paused or unknown is never shown as running (spec §5.1).
        "proposed": "unknown", "lapsed": "unknown", "paused": "unknown", "unknown": "unknown", "expired": "failed"}


class DelegationRelay:
    def __init__(self, store: DispatcherStore, *, ref_for, repository="personal-ai-agents", scope="research",
                 cost_cap_usd=2.0, build_cost_cap_usd=BUILD_COST_CAP_USD):
        """``ref_for(repository)`` returns the exact commit the delegate works from (e.g. main's head)."""
        self.store, self.ref_for, self.repository, self.scope, self.cost_cap = store, ref_for, repository, scope, cost_cap_usd
        self.build_cost_cap = build_cost_cap_usd

    connected = True

    def start(self, spec: dict) -> tuple[str, dict]:
        agent = spec.get("agent")
        if agent not in DELEGATE_AGENTS:
            return "refused", {"reason": "not_a_delegate"}
        try:
            ref = self.ref_for(self.repository)
        except Exception:
            return "refused", {"reason": "ref_unavailable"}
        try:
            # A job names its scope: research by default; build only from Robert's confirmed build proposal.
            scope = spec.get("scope") or self.scope
            if scope not in ("research", "build") or (agent == "codex" and scope not in CODEX_SCOPES):
                return "refused", {"reason": "scope_invalid"}
            deadline_s = spec.get("deadline_s") or 1800
            if agent in PLAN_AGENTS and scope == "research":
                deadline_s = min(deadline_s, CODEX_DEADLINE_S)
            elif scope == "build":
                # The queue's own deadline for a build is never under 60 minutes. The portal's job clock is separate
                # (minimoi_portal/guild_ui/jobs.py asks for a stop at the job's own deadline_s): it must allow 60 too.
                deadline_s = max(deadline_s, BUILD_DEADLINE_S)
            outcome = self.store.enqueue(job_id=spec["job_id"], actor=agent, scope=scope, repository=self.repository,
                                         ref=ref, brief=spec["task"],
                                         cost_cap_usd=self.build_cost_cap if scope == "build" else self.cost_cap,
                                         deadline_s=deadline_s)
        except Exception:
            return "ambiguous", {"reason": "dispatcher_unavailable"}
        return outcome, {}

    def status(self, job_id: str):
        try:
            row = self.store.by_job(job_id)
        except Exception:
            return "unreachable", None
        if row is None:
            return "not_found", None
        lapsed = row["lease_until"] is not None and (row["now"] - row["lease_until"]).total_seconds() > LEASE_SECONDS
        # Only then, and only where no sweeper runs: where one does, it writes lapse transitions instead (spec R3.3).
        if row["state"] in ("claimed", "running") and lapsed and not self.store.sweeps:
            try:
                if self.store.reap_lapsed(job_id):     # the runner died mid-job: say so instead of "running" forever
                    row = self.store.by_job(job_id)
            except Exception:
                _log.warning("delegation %s: lapsed claim could not be ended", job_id)
        state = _MAP[row["state"]]
        if (self.store.sweeps and row["state"] in ("claimed", "running") and row["lease_until"] is not None
                and row["lease_until"] <= row["now"]):
            state = "unknown"            # lapsed: derived here, never written, never shown as running (E11)
        error = None
        if row["state"] == "queued" and row["deadline"] <= row["now"]:
            state, error = "failed", "not_picked_up"
        elif state == "failed":
            error = row["state"] if row["state"] != "failed" else (row["result_detail"] or {}).get("code", "failed")
        elapsed = ((row["finished_at"] or row["now"]) - (row["started_at"] or row["created_at"])).total_seconds()
        hb = (row["now"] - row["heartbeat_at"]).total_seconds() if row["heartbeat_at"] else None
        text = None
        if row["state"] in ("completed", "cancelled", "failed", "timed_out", "output_limit", "interrupted"):
            text = row["output_text"] or _plain_outcome(row)
        waiting = None
        if row["state"] == "queued" and state == "running":      # nothing has picked it up: never shown as running
            waiting = {"runner_silent_since": self._runner_silent_since(row.get("actor"))}
        from minimoi_portal.guild_ui.mc.job_relay import clean_status
        return "ok", clean_status({"waiting": waiting, "state": state, "elapsed_s": max(0, elapsed), "heartbeat_age_s": hb,
                                   "result": {"text": text} if text is not None else None,
                                   "audit": {"available": False}, "writes": [], "error_class": error,
                                   "detail": row["result_detail"]})     # a build's branch, tests, pull request (#693)

    def _runner_silent_since(self, actor):
        """Unix time of the last contact of the runners that do ``actor``'s jobs when none has been heard from for
        RUNNER_SILENT_S, else None. A read that fails claims nothing."""
        try:
            mine = [r for r in self.store.runner_contacts() if _does(r["capabilities"], actor)]
            if not mine or any((r["now"] - r["seen_at"]).total_seconds() < RUNNER_SILENT_S for r in mine):
                return None
            return max(r["seen_at"] for r in mine).timestamp()
        except Exception:
            return None

    def stop(self, job_id: str) -> str:
        try:
            return self.store.stop(job_id)
        except Exception:
            return "unreachable"


RUNNER_SILENT_S = 15 * 60               # as the supervisor tells the owner (core/supervision/watch.py)


def _does(capabilities, actor) -> bool:
    """Version 1 reports an object, version 2 a list with "actor:<name>"."""
    if isinstance(capabilities, dict):
        return actor in (capabilities.get("cost_enforced_actors") or [])
    return isinstance(capabilities, list) and f"actor:{actor}" in capabilities


def _plain_outcome(row) -> str:
    who = {"claude-code": "Claude Code", "codex": "Codex", "grok": "Grok"}.get(row["actor"], "The agent")
    code = (row["result_detail"] or {}).get("code")
    return f"{who} did not complete this ({row['state'].replace('_', ' ')}{': ' + code if code else ''})."


class RoutingRelay:
    """MC's own jobs go to MC's runtime; jobs naming a delegate go to the dispatcher."""

    def __init__(self, mc_relay, delegation_relay: DelegationRelay):
        self.mc, self.delegation = mc_relay, delegation_relay

    @property
    def connected(self) -> bool:
        return bool(getattr(self.mc, "connected", False)) or self.delegation.connected

    def start(self, spec):
        return (self.delegation if spec.get("agent") in DELEGATE_AGENTS else self.mc).start(spec)

    # An unreachable dispatcher must not stall MC's own jobs: ask MC's runtime, and report unreachable only when it
    # does not know the job either (it may then be a delegation we cannot see right now).
    def status(self, job_id):
        outcome, st = self.delegation.status(job_id)
        if outcome not in ("not_found", "unreachable"):
            return outcome, st
        mc_outcome, mc_st = self.mc.status(job_id)
        return ("unreachable", None) if outcome == "unreachable" and mc_outcome == "not_found" else (mc_outcome, mc_st)

    def stop(self, job_id):
        outcome = self.delegation.stop(job_id)
        if outcome not in ("not_found", "unreachable"):
            return outcome
        mc_outcome = self.mc.stop(job_id)
        return "unreachable" if outcome == "unreachable" and mc_outcome == "not_found" else mc_outcome
