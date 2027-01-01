"""Restartable checker: admit due observations, freeze, cutoff, recover."""

import copy
import uuid
from datetime import datetime, timezone

from . import case as case_mod
from .clock import SimulatedClock, WallBudget, format_utc
from .constants import (
    MAX_SIMULATED_S,
    PINNED_DIGESTS,
    RUN_SCHEMA,
    SERVICE_VERSION,
)
from .errors import RejectedInput, ResumeError
from .evaluate import (
    derive_consequence,
    evaluate_chat,
    evaluate_outcome,
    evaluate_thread,
    freeze_advice,
    lock_grade,
    open_events,
    partner_assertions,
    unknown_stages,
)
from . import wave2
from . import wave3
from . import wave4
from . import state as store


def _replay(case):
    if wave4.is_wave4(case):
        return wave4
    if wave3.is_wave3(case):
        return wave3
    if wave2.is_wave2(case):
        return wave2
    return None


def _utc_now():
    return format_utc(datetime.now(timezone.utc))


def _copy_obs(obs):
    return copy.deepcopy(obs)


class Run:
    def __init__(self, loaded, raw, run_id=None, state_dir=None):
        self.raw = raw
        self.case = loaded["case"]
        self.input_digest = loaded["input_digest"]
        self.object_digest = loaded["object_digest"]
        self.run_id = run_id or str(uuid.uuid4())
        self.state_dir = state_dir
        self.clock = SimulatedClock(self.case["stored_at"], 0, case_mod.cutoff_s(self.case))
        self.wall = WallBudget()
        self.admitted = []
        self.admitted_fingerprints = []
        self.frozen = None
        self.cutoff_record = None
        self.current = None
        self.transitions = []
        self.status = "paused"
        self.error = None
        self.pre_open = None
        self.post_open = None
        self.open_recorded = False
        self.follow_up_count = 0
        self.selection_reason = "operator_supplied_case"
        self.prior_comparable_run = "none"
        self.created_at = _utc_now()

    @classmethod
    def start(cls, case_path, state_dir):
        with open(case_path, "rb") as handle:
            raw = handle.read()
        loaded = case_mod.load_case_bytes(raw)
        run = cls(loaded, raw, state_dir=state_dir)
        directory = store.run_dir(state_dir, run.run_id)
        lock = store.acquire_lock(directory)
        try:
            store.save_case_copy(directory, raw)
            run._bootstrap()
            run._persist(directory)
        finally:
            store.release_lock(lock)
        return run

    @classmethod
    def load(cls, state_dir, run_id, case_path=None):
        directory = store.run_dir(state_dir, run_id)
        lock = store.acquire_lock(directory)
        try:
            saved = store.load_state(directory)
            raw = store.load_case_copy(directory)
            if case_path is not None:
                with open(case_path, "rb") as handle:
                    supplied = handle.read()
                if case_mod.digest_bytes(supplied) != saved.get("input_digest"):
                    raise ResumeError(
                        "resume_digest_mismatch",
                        "supplied case does not match the stored run",
                    )
            if saved.get("run_id") != run_id:
                raise ResumeError("run_id_mismatch", "stored run_id does not match")
            if saved.get("scenario_sha256") not in PINNED_DIGESTS:
                raise ResumeError("scenario_digest_mismatch", "stored scenario digest is not pinned")
            loaded = case_mod.load_case_bytes(raw)
            run = cls(loaded, raw, run_id=run_id, state_dir=state_dir)
            run._restore(saved)
            run.wall = WallBudget()
            return run
        finally:
            store.release_lock(lock)

    def save(self):
        directory = store.run_dir(self.state_dir, self.run_id)
        lock = store.acquire_lock(directory)
        try:
            self._persist(directory)
        finally:
            store.release_lock(lock)

    def _bootstrap(self):
        self._admit_due()
        self._freeze()
        self._refresh_current()
        self.status = "paused"
        self._transition("start", "case accepted at time zero")

    def _restore(self, saved):
        self.clock.now_s = int(saved["time"]["now_s"])
        self.admitted = saved.get("admitted_observations") or []
        self.admitted_fingerprints = list(saved.get("admitted_fingerprints") or [])
        self.frozen = saved.get("frozen_assessment")
        self.cutoff_record = saved.get("cutoff")
        self.current = saved.get("current")
        self.transitions = saved.get("transitions") or []
        self.status = saved.get("status") or "paused"
        self.error = saved.get("error")
        self.pre_open = saved.get("pre_open")
        self.post_open = saved.get("post_open")
        self.open_recorded = bool(saved.get("open_recorded"))
        self.follow_up_count = int(saved.get("follow_up_count") or 0)
        self.selection_reason = saved.get("selection_reason") or self.selection_reason
        self.prior_comparable_run = saved.get("prior_comparable_run") or "none"
        self.created_at = saved.get("created_at") or self.created_at

    def _persist(self, directory):
        store.save_state(directory, self.snapshot(persist=True))

    def _freeze(self):
        if self.frozen is not None:
            return
        replay = _replay(self.case)
        if replay is not None:
            self.frozen = replay.freeze(self.case)
            self._transition("freeze", "original request frozen before later events")
            return
        self.frozen = freeze_advice(self.case["functional"])
        self._transition("freeze", "original advice frozen before later events")

    def _admit_due(self):
        self.wall.check()
        for obs in self.case["observations"]:
            if obs.get("available_after_s", 0) > self.clock.now_s:
                continue
            fp = case_mod.fingerprint(obs)
            if fp in self.admitted_fingerprints:
                # Replay protection: the same snapshot is one note, one admission.
                continue
            incoming = _copy_obs(obs)
            if incoming.get("source") == "open" and not self.open_recorded:
                self.pre_open = evaluate_chat(self.admitted, self.case["request"])
                self.open_recorded = True
            self.admitted.append(incoming)
            self.admitted_fingerprints.append(fp)
            self._transition(
                "admit",
                "observation admitted",
                evidence=[{"source": incoming.get("source"), "available_after_s": incoming.get("available_after_s")}],
            )
            if incoming.get("source") == "open":
                self.post_open = evaluate_chat(self.admitted, self.case["request"])
            elif self.open_recorded:
                self.post_open = evaluate_chat(self.admitted, self.case["request"])

    def _maybe_cutoff(self):
        if self.clock.now_s < self.clock.cutoff_s:
            return
        if self.cutoff_record is not None:
            return
        replay = _replay(self.case)
        if replay is not None:
            self.cutoff_record = replay.cutoff_record(
                self.admitted, self.case, self.frozen, self.clock.cutoff_s
            )
            self.follow_up_count = 1
            self._transition("cutoff", "cutoff result recorded permanently")
            return
        stages = unknown_stages()
        chat = evaluate_chat(self.admitted, self.case["request"])
        thread = evaluate_thread(self.admitted, self.case["request"], self.case["expect"])
        outcome = evaluate_outcome(self.admitted, self.frozen)
        partners = partner_assertions(self.admitted)
        self.cutoff_record = {
            "at_s": self.clock.cutoff_s,
            "recorded": True,
            "thread_storage": thread,
            "chat_persistence": chat,
            "serving": stages["serving"],
            "display": stages["display"],
            "acknowledgment": stages["acknowledgment"],
            "confirmation_rule": self.frozen["confirmation_rule"],
            "content": self.frozen["content"],
            "realized_outcome": outcome,
            "partner_assertions": partners,
            "open_events": len(open_events(self.admitted)),
            "grades_locked": True,
        }
        self.cutoff_record["consequence"] = derive_consequence(self.cutoff_record)
        self.follow_up_count = 1
        self._transition("cutoff", "cutoff result recorded permanently")

    def _refresh_current(self):
        replay = _replay(self.case)
        if replay is not None:
            self.current = replay.current_record(
                self.admitted,
                self.case,
                self.frozen,
                self.cutoff_record,
                self.clock.now_s,
                self.clock.iso(),
                self.clock.cutoff_s,
            )
            self.current["paused"] = self.status == "paused"
            self.current["failed"] = self.status == "failed"
            return
        stages = unknown_stages()
        chat = evaluate_chat(self.admitted, self.case["request"])
        thread = evaluate_thread(self.admitted, self.case["request"], self.case["expect"])
        outcome = evaluate_outcome(self.admitted, self.frozen)
        partners = partner_assertions(self.admitted)
        delayed = False
        if self.cutoff_record is not None:
            thread = lock_grade(self.cutoff_record["thread_storage"], thread)
            locked_chat = lock_grade(self.cutoff_record["chat_persistence"], chat)
            delayed = (
                self.cutoff_record["chat_persistence"]["grade"] == "fail"
                and chat["grade"] == "pass"
            )
            chat_for_current = chat
            confirmation = self.cutoff_record["confirmation_rule"]
            content = self.cutoff_record["content"]
            outcome = lock_grade(self.cutoff_record["realized_outcome"], outcome)
        else:
            locked_chat = chat
            chat_for_current = chat
            confirmation = self.frozen["confirmation_rule"] if self.frozen else None
            content = self.frozen["content"] if self.frozen else None
        incomplete = (
            (chat_for_current or {}).get("grade") == "insufficient_evidence"
            or self.cutoff_record is None
        )
        overdue = self.clock.now_s > self.clock.cutoff_s and self.cutoff_record is None
        self.current = {
            "now_s": self.clock.now_s,
            "now": self.clock.iso(),
            "thread_storage": thread,
            "chat_persistence": chat_for_current,
            "cutoff_locked_chat_persistence": locked_chat if self.cutoff_record else None,
            "serving": stages["serving"],
            "display": stages["display"],
            "acknowledgment": stages["acknowledgment"],
            "confirmation_rule": confirmation,
            "content": content,
            "realized_outcome": outcome,
            "partner_assertions": partners,
            "delayed_recovery": delayed,
            "pre_open": self.pre_open,
            "post_open": self.post_open,
            "observer_effect_open": self.open_recorded,
            "incomplete": incomplete,
            "overdue": overdue,
            "paused": self.status == "paused",
            "failed": self.status == "failed",
        }

    def _transition(self, kind, note, evidence=None):
        self.transitions.append(
            {
                "seq": len(self.transitions) + 1,
                "kind": kind,
                "at_s": self.clock.now_s,
                "note": note,
                "evidence": evidence or [],
            }
        )

    def advance_to(self, target_s):
        self.wall.check()
        target_s = int(target_s)
        # Reject rewind before any admission, status, or transition mutation, including after reload.
        if target_s < self.clock.now_s:
            raise RejectedInput("clock_rewound", "simulated clock cannot run backwards")
        if self.status == "failed":
            return self
        times = {target_s, self.clock.cutoff_s}
        for obs in self.case["observations"]:
            t = int(obs.get("available_after_s", 0))
            if self.clock.now_s < t <= int(target_s):
                times.add(t)
        for t in sorted(times):
            if t < self.clock.now_s:
                continue
            if t > int(target_s):
                break
            self.clock.advance_to(t)
            self._admit_due()
            self._freeze()
            self._maybe_cutoff()
            self.wall.check()
        if self.clock.now_s < int(target_s):
            self.clock.advance_to(target_s)
            self._admit_due()
            self._maybe_cutoff()
        if self.cutoff_record is not None:
            self.status = "completed"
        else:
            self.status = "paused"
        self._refresh_current()
        self._transition("advance", "clock advanced")
        return self

    def stop(self):
        if self.status not in ("completed", "failed"):
            self.status = "paused"
        self._refresh_current()
        self._transition("stop", "writer released")
        return self

    def unattended(self, until_s=None):
        last = self.clock.cutoff_s
        for obs in self.case["observations"]:
            last = max(last, int(obs.get("available_after_s", 0)))
        last = min(last, MAX_SIMULATED_S)
        if until_s is not None:
            last = min(int(until_s), MAX_SIMULATED_S)
        self.advance_to(last)
        return self

    def flags(self):
        current = self.current or {}
        return {
            "paused": self.status == "paused",
            "failed": self.status == "failed",
            "overdue": bool(current.get("overdue")),
            "incomplete": bool(current.get("incomplete")),
            "cutoff_recorded": self.cutoff_record is not None,
        }

    def snapshot(self, persist=False):
        request = self.case["request"]
        coverage = {
            "thread_complete": any(
                o.get("source") == "thread" and o.get("complete") for o in self.admitted
            ),
            "intended_chat_complete": any(
                o.get("source") == "chat"
                and o.get("conversation_id") == request.get("conversation_id")
                and o.get("complete")
                for o in self.admitted
            ),
        }
        obligation_count = 0 if self.cutoff_record else 1
        next_action = "owner_review" if self.cutoff_record else "resume_by_run_id"
        record = {
            "schema": RUN_SCHEMA,
            "run_id": self.run_id,
            "scenario": self.case.get("scenario"),
            "edition": self.case.get("edition"),
            "scenario_sha256": self.case.get("scenario_sha256"),
            "case_id": self.case.get("case_id"),
            "input_digest": self.input_digest,
            "object_digest": self.object_digest,
            "selection_reason": self.selection_reason,
            "environment": self.case.get("environment"),
            "service_version": SERVICE_VERSION,
            "created_at": self.created_at,
            "prior_comparable_run": self.prior_comparable_run,
            "time": {
                "stored_at": self.case.get("stored_at"),
                "now_s": self.clock.now_s,
                "now": self.clock.iso(),
                "cutoff_s": self.clock.cutoff_s,
            },
            "obligation_count": obligation_count,
            "follow_up_count": self.follow_up_count,
            "coverage": coverage,
            "evidence": [
                {
                    "source": o.get("source"),
                    "available_after_s": o.get("available_after_s"),
                    "observer": o.get("observer"),
                    "conversation_id": o.get("conversation_id"),
                    "complete": o.get("complete"),
                }
                for o in self.admitted
            ],
            "frozen_assessment": self.frozen,
            "cutoff": self.cutoff_record,
            "current": self.current,
            "transitions": self.transitions,
            "status": self.status,
            "flags": self.flags(),
            "uncertainties": [
                "serving_not_observed",
                "display_not_observed",
                "acknowledgment_not_observed",
                "content_judgment_uncalibrated",
            ],
            "consequence": (self.cutoff_record or {}).get("consequence")
            or (
                _replay(self.case).consequence(self.case, self.current or {})
                if _replay(self.case) is not None
                else derive_consequence({
                    "chat_persistence": (self.current or {}).get("chat_persistence") or {"grade": "insufficient_evidence"},
                    "confirmation_rule": (self.frozen or {}).get("confirmation_rule") or {"grade": "pending_review"},
                })
            ),
            "next_action": next_action,
            "error": self.error,
            "pre_open": self.pre_open,
            "post_open": self.post_open,
            "open_recorded": self.open_recorded,
            "technical_delivery": (
                {
                    "technical_scan": (self.cutoff_record or self.current or {}).get("technical_scan"),
                    "technical_citation": (self.cutoff_record or self.current or {}).get("technical_citation"),
                    "technical_commitment": (self.cutoff_record or self.current or {}).get("technical_commitment"),
                    "technical_delivery": (self.cutoff_record or self.current or {}).get("technical_delivery"),
                    "technical_single_request": (self.cutoff_record or self.current or {}).get("technical_single_request"),
                    "serving": (self.current or {}).get("serving"),
                    "display": (self.current or {}).get("display"),
                    "acknowledgment": (self.current or {}).get("acknowledgment"),
                }
                if _replay(self.case) is not None
                else {
                    "thread_storage": (self.cutoff_record or self.current or {}).get("thread_storage"),
                    "chat_persistence": (self.cutoff_record or self.current or {}).get("chat_persistence"),
                    "serving": (self.current or {}).get("serving"),
                    "display": (self.current or {}).get("display"),
                    "acknowledgment": (self.current or {}).get("acknowledgment"),
                }
            ),
            "decision_quality": {
                "confirmation_rule": (self.frozen or {}).get("confirmation_rule"),
                "judgment": (self.cutoff_record or self.current or {}).get("judgment")
                or {"grade": "pending_review", "reason": "uncalibrated_independent_review"},
            },
            "realized_outcome": (self.cutoff_record or self.current or {}).get("realized_outcome"),
            "content": (self.cutoff_record or self.current or self.frozen or {}).get("content"),
        }
        if persist:
            # Restart copy only. The operator export keeps pointers, not raw bodies.
            record["admitted_observations"] = self.admitted
            record["admitted_fingerprints"] = self.admitted_fingerprints
        return record


def default_until(case_obj):
    last = case_mod.cutoff_s(case_obj)
    for obs in case_obj.get("observations") or []:
        last = max(last, int(obs.get("available_after_s", 0)))
    return min(last, MAX_SIMULATED_S)
