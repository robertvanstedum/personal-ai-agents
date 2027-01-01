"""A streamed Master Craftsman turn on the Shop floor (streaming spec v0.2 §3,
§5, §6; v0.3 §2, §5, §6): the worker, the browser events, Stop, and the
dispatched-set.

**One dispatch per turn.** The route's guards run first; every refusal is a
normal JSON answer. Then the browser gets ``ack``, and only after ``ack`` does
the worker dispatch (the backend's iterator sends on its first ``next()``).
The dispatched-set refuses a second dispatch of the same ``request_id`` on
either endpoint for 10 minutes (``already_dispatched``, with the result when
there is one). Nothing here ever retries.

**The worker** gets everything it needs at request time (``StreamContext``):
it never reads ``request``, ``current_app``, ``cfg()`` or the session. It owns
the in-flight lock, handed over by the route, and releases it only when the
runtime's stream has settled or been stopped. A browser that leaves does not
stop it: the worker reads to the end within the deadline and keeps a real
answer, so a reload shows it. Only the limits and the owner's Stop end a run
early.

**Keeping.** The reply is kept at the finish reason (``stop`` or ``length``),
with non-blank text that is not OpenClaw's placeholder; a missing finish
reason is a truncated stream. A partial or failed stream is never kept and
never called an answer. The text that persists is ``done``'s.

**Browser events** (NDJSON, one object per line, all built here, so no token,
URL or runtime id can pass): ``ack`` (the portal's own turn id, for Stop),
``delta`` (text only), ``render`` (the server-rendered, sanitised HTML of the
text so far: at most every 500 ms, only when it changed, none past 32 KB),
``ping`` (every 10 s of silence), then one ``done`` or ``error``.

**Traces.** Every streamed turn writes its ``mc_turns.jsonl`` line (interrupted
and stopped ones too) and, for a real backend, a ``runtime-stream`` usage
record (stream_usage.py); a paid partial is then explainable.
"""
from __future__ import annotations

import json
import logging
import queue
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

from ..adapters.contract import now_iso
from .backend import REAL_KINDS, NotAnAnswer, TurnResult, keep_reply
from .openclaw import OPENCLAW_NO_RESPONSE
from .stream import STREAM_ANSWER_FINISH_REASONS, Answer, Delta, Failure, Finish, RunStarted, Step, Usage, Progress
from .turn_steps import StepTally

PING_S = 10.0
RENDER_EVERY_S = 0.5
RENDER_MAX_BYTES = 32 * 1024
DISPATCHED_TTL_S = 600.0
QUEUE_MAX = 4096
_log = logging.getLogger("guild_ui.mc")

# What the owner reads when a streamed turn does not end in an answer. Stop's
# spend limits are stated plainly (spec v0.3 §2). The no-spend probe P2
# (stage_b.py, 2026-09-29, OpenClaw 2026.9.6) showed OpenClaw closes its own
# call to the model endpoint when the relay aborts, so the line does not say
# the run may have finished; what was already generated may still be billed.
MESSAGES = {
    "answered": "Master Craftsman answered · kept on the record",
    # Your message is always kept; what is not kept is an ANSWER. A stopped run is not undone: whatever its tools had
    # already done on this Mac stays done, so these lines say "may have", never "nothing happened".
    # Stop has three outcomes and each is worded as what is actually known. "stopped" is what the page knows the
    # moment Stop is pressed (requested); "stopped_confirmed" only when the relay acknowledged it. A run that was
    # cancelled can still leave work behind: a shell command it started may keep running.
    "stopped": "Stop requested: this page stopped listening and the relay was asked to cancel the run, but it has not confirmed that. Your message is kept and no answer was saved. The run may still be working, anything it had already done is not undone, and you may still be billed.",
    "stopped_confirmed": "Stopped: the relay confirmed it cancelled the run. Your message is kept and no answer was saved. Anything it had already done is not undone, a shell command it started may still be running, and you may still be billed for what it generated.",
    "local_timeout": "No answer received: this page stopped waiting, and the outcome is unknown. Master Craftsman may still be working or may have finished; nothing was cancelled or sent again. Your message is kept. Check before asking again.",
    "deadline": "No answer: the relay cancelled the run when the time limit ran out. Your message is kept. It may already have changed things in its workspace, a shell command it started may still be running, and it may have been billed; check before asking again.",
    "idle": "No answer: the relay cancelled the run because Master Craftsman sent nothing for too long while it worked. Your message is kept. It may already have run commands or changed files in its workspace, a shell command it started may still be running, and it may have been billed; check before asking again.",
    "too_large": "No answer was saved: the reply passed the size limit and was cut. Your message is kept. It may have been billed.",
    "truncated": "No answer was saved: the reply ended before it was complete. Your message is kept. It may have been billed.",
    "upstream": "No answer was saved: Master Craftsman's run failed part way. Your message is kept. It may already have done some of the work and may have been billed.",
    "no_run_status": "Master Craftsman's answer carried no reply, so it was not kept.",
    "plan_switch_uncertain": "No answer was saved: the model became unavailable and a tool may already have started, so this turn did not move to another model and nothing was sent again. Your message is kept. Check what happened before you ask again.",
    "plan_and_api_unavailable": "No answer: this model is unavailable, and so is every model behind it (a limit or a spending cap reached, or the turn refused). Your message is kept. You can choose another model in the ••• menu.",
    "signin_expired": "No answer: this model's sign-in has expired, and no other model is set to take over. Nothing was done and your message is kept. Choose another model in the ••• menu, or have the sign-in renewed.",
    "not_kept": "Master Craftsman answered, but the answer could not be kept, so it is not shown. Treat it as unknown.",
}
PARTIAL_CLASSES = ("stopped", "deadline", "idle", "too_large", "truncated", "upstream", "local_timeout", "plan_switch_uncertain")
RELAY_AFTER_DISPATCH = (409, 502, 504)       # relay answers that come after it called MC


# ── the dispatched-set and the running turns ──────────────────────────────────

class DispatchedSet:
    """``request_id``s dispatched in the last 10 minutes (per process)."""

    def __init__(self, ttl_s: float = DISPATCHED_TTL_S, clock=time.monotonic):
        self.ttl_s, self.clock = ttl_s, clock
        self._items: dict[str, dict] = {}
        self._lock = threading.Lock()

    def _purge(self):
        cutoff = self.clock() - self.ttl_s
        for rid in [r for r, e in self._items.items() if e["at"] < cutoff]:
            del self._items[rid]

    def claim(self, request_id: str, principal: str, turn_id: str) -> dict | None:
        """None when claimed now; otherwise a copy of the earlier dispatch."""
        with self._lock:
            self._purge()
            earlier = self._items.get(request_id)
            if earlier is not None:
                return dict(earlier)
            self._items[request_id] = {"principal": principal, "turn_id": turn_id, "state": "running",
                                       "result": None, "at": self.clock()}
            return None

    def finish(self, request_id: str | None, result: dict) -> None:
        with self._lock:
            if request_id in self._items:
                self._items[request_id].update(state="done", result=result)

    def forget(self, request_id: str | None) -> None:
        with self._lock:
            self._items.pop(request_id, None)

    def refusal(self, earlier: dict, principal: str) -> dict:
        """The already_dispatched answer (with the finished result for its owner)."""
        mine = earlier.get("principal") == principal
        return {"error": "already_dispatched", "state": earlier.get("state"),
                "result": earlier.get("result") if mine else None,
                "message": ("This note was already sent to Master Craftsman; nothing was sent again."
                            + (" It is still running." if earlier.get("state") == "running" else ""))}


class Runs:
    """The streamed turns running now, by turn id (for Stop)."""

    def __init__(self):
        self._runs: dict[str, "StreamRun"] = {}
        self._lock = threading.Lock()

    def add(self, run: "StreamRun"):
        with self._lock:
            self._runs[run.ctx.turn_id] = run

    def for_claim(self, principal, ledger_id):
        with self._lock:
            return next((r for r in self._runs.values() if r.ctx.principal == principal
                         and getattr(r.ctx, "typed_claim", None) == ledger_id), None)

    def remove(self, turn_id: str):
        with self._lock:
            self._runs.pop(turn_id, None)

    def get(self, turn_id: str) -> "StreamRun | None":
        with self._lock:
            return self._runs.get(turn_id)


DISPATCHED = DispatchedSet()
RUNS = Runs()


# ── the worker ────────────────────────────────────────────────────────────────

@dataclass
class StreamContext:
    """Everything the worker needs, captured by the route at request time."""
    turn_id: str
    principal: str
    backend: object
    events: object                      # the backend's iterator (dispatches on its first next())
    floor: object
    reply_key: str
    context: dict                        # {area, item_ref, page} of the note
    release: Callable[[], None]          # releases the in-flight lock
    request_id: str | None = None
    turn_log: object = None
    mc_health: object = None
    header: Callable[[], dict] = lambda: {}       # the header state after the turn (no request context)
    touch: Callable[[], None] = lambda: None      # the conversation's "last used"
    annotate: Callable[[dict], None] = lambda note: None   # the reply's footer and html
    capture: Callable[[dict], bool | None] | None = None   # the turn capture (turn_capture.py): (kept reply) -> history_saved
    usage_folder: str | None = None
    cancel: threading.Event = field(default_factory=threading.Event)
    files: list | None = None            # the per-turn report of files that went with the message (turn_files.summary)
    on_dispatch: Callable[[], None] = lambda: None   # called once, right before the request is sent
    # Called once with the runtime's run id when the relay reports it (before any text): binds this turn's tool
    # calls to that exact run (MC spec v1.2 §7.1). A failure leaves tools refused for the turn, never the chat.
    on_run: Callable[[str], None] = lambda run_id: None
    # The owner's Stop, before the runtime is asked to abort: revoke this turn's tool admission (spec §7.4).
    typed_claim: int | None = None
    preserve_partial: Callable | None = None
    on_stop: Callable[[], None] = lambda: None
    on_answered: Callable[[], None] = lambda: None   # called once, only when the turn ended answered and its reply was kept (never for a failure, timeout or cancel)
    job_hook: object = None              # jobs.JobHook: lets the reply PROPOSE a job (None: a reply is kept exactly as written)
    guard: Callable[[str], str] = lambda text: text      # platform truth lines added to the reply before it is kept
    # Names of the files this turn saved and verified, read only when it ends without an answer: the owner is told of
    # them. A failure to read says nothing about files.
    saved_files: Callable[[], list] = lambda: []
    # The turn ledger's end (mc/ledger_gate.Turn.finish_stream): called exactly once, when the
    # backend work has ended (or never started), never when the browser merely goes away.
    on_end: Callable | None = None
    paired_stream: bool = False
    mirror_warning: str | None = None
    closing_note: Callable[[], str] | None = None
    on_start: Callable[[], None] = lambda: None      # called once at stream start, for the turn's timing line only


class StreamRun:
    def __init__(self, ctx: StreamContext, *, clock=time.monotonic, record_usage=None):
        self.ctx = ctx
        self.clock = clock
        self.queue: queue.Queue = queue.Queue(QUEUE_MAX)
        self.consumer_gone = threading.Event()
        self.done = threading.Event()
        self.started = False
        self.outcome: dict | None = None
        self._stop_lock = threading.Lock()
        self._interrupt = False
        self._settling = False
        self._visible = []
        self.stop_acknowledged: bool | None = None      # None: Stop was never pressed
        self.job: dict | None = None                    # the job this reply started (a view), when the lane proposed one and the server agreed
        self.steps = StepTally()                        # the run's tool steps, names only (issue #545)
        if record_usage is None:
            from .stream_usage import record_run as record_usage
        self._record_usage = record_usage
        self._thread: threading.Thread | None = None

    # The route hands the lock to the run; the worker releases it. If the
    # browser left before the worker started, the response's close does.
    def start(self):
        if self.started:
            return
        self.started = True
        RUNS.add(self)
        self._thread = threading.Thread(target=self._run, name=f"mc-stream-{self.ctx.turn_id[:8]}", daemon=True)
        self._thread.start()

    def abandon_if_not_started(self):
        """The browser left before ack was sent: nothing was dispatched."""
        if not self.started:
            self.started = True
            DISPATCHED.forget(self.ctx.request_id)
            self._notify_end("not_started", None, False)
            self.ctx.release()
            self.done.set()

    def _notify_end(self, status, failure_class, dispatched):
        on_end, self.ctx.on_end = self.ctx.on_end, None       # once
        if on_end is None:
            return
        try:
            acknowledged = self.stop_acknowledged
            if getattr(self, "tool_admission", "none") == "unconfirmed" or getattr(self, "_partial_failed", False):
                acknowledged = False
            args = (status, failure_class, getattr(self.ctx.backend, "kind", None), dispatched, acknowledged)
            if status == "answered":
                on_end(*args, reply_note_id=getattr(self, "_kept_reply_id", None))
            else:
                on_end(*args)
        except Exception:
            _log.exception("mc turn %s: the ledger end could not be recorded", self.ctx.turn_id)

    def stop(self, *, interrupt=False) -> bool:
        """The owner's Stop: end MiniMoi's side now, and ask the runtime to abort. True only when the relay
        acknowledged it; the answer is remembered so the final message says requested or confirmed truthfully."""
        # The worker can see cancel before the relay answers. Serialize terminal
        # classification with this bounded backend call, so it cannot report an
        # acknowledged Stop as unknown solely because of that race.
        with self._stop_lock:
            if self.stop_acknowledged is not None:
                return self.stop_acknowledged
            if interrupt and self._settling:
                return False
            self._interrupt = interrupt
            self.ctx.cancel.set()
            try:
                # First: no new tool call for this turn, acknowledged or not ("revoked", "fenced" or "none").
                self.tool_admission = self.ctx.on_stop() or "revoked"
            except Exception:
                self.tool_admission = "unconfirmed"
                _log.error("mc turn %s: tool admission could not be revoked at Stop", self.ctx.turn_id, exc_info=True)
            try:
                self.stop_acknowledged = bool(self.ctx.backend.stop(self.ctx.turn_id))
            except Exception:
                self.stop_acknowledged = False
            return self.stop_acknowledged

    def join(self, timeout: float | None = None) -> bool:
        return self.done.wait(timeout)

    def _put(self, item, essential: bool = False):
        if item[0] == "delta" and self.ctx.preserve_partial:
            self._visible.append(item[1])
        if self.consumer_gone.is_set():
            return
        try:
            self.queue.put_nowait(item)
        except queue.Full:
            if essential:                       # the terminal event always finds room
                try:
                    self.queue.get_nowait()
                except queue.Empty:
                    pass
                try:
                    self.queue.put_nowait(item)
                except queue.Full:
                    pass

    def _keep(self, text: str):
        ctx = self.ctx
        result = TurnResult("answered", ctx.backend.kind, text=text)
        try:
            kept = keep_reply(ctx.floor, result, request_id=ctx.reply_key, area=ctx.context.get("area"),
                              item_ref=ctx.context.get("item_ref"), page=ctx.context.get("page"))
        except Exception as exc:                # a store failure, or not an answer
            _log.warning("mc turn %s answered but not kept (%s)", ctx.turn_id, type(exc).__name__)
            return result, None
        if getattr(kept, "outcome", None) != "kept" or not getattr(kept, "value", None):
            _log.warning("mc turn %s answered but not kept (%s)", ctx.turn_id, getattr(kept, "outcome", None))
            return result, None
        try:
            ctx.touch()
        except Exception:
            pass
        return result, kept.value

    def _run(self):
        ctx = self.ctx
        started = self.clock()
        parts: list[str] = []
        usage: Usage | None = None
        failure: Failure | None = None
        final_at = None
        answered: TurnResult | None = None
        reply_note = None
        decided = False
        run_seen = False
        emitted = 0
        answer_only, answer_whole = None, False
        _log.info("mc turn %s stream start backend=%s", ctx.turn_id, ctx.backend.kind)
        try:
            ctx.on_start()
        except Exception:                       # timing never touches the turn
            pass
        try:
            ctx.on_dispatch()
        except Exception:
            _log.warning("mc turn %s files report not saved", ctx.turn_id)
        try:
            for event in ctx.events:
                if isinstance(event, Progress):
                    self._put(("progress", {"t": "progress", "text": event.text}))
                    continue
                if isinstance(event, Answer):
                    answer_only, answer_whole = event.text, event.whole
                    continue
                if isinstance(event, Step):
                    shown = self.steps.add(event)
                    if shown is not None:
                        self._put(("step", shown))
                    continue
                if isinstance(event, RunStarted):
                    if event.replaces:
                        self.steps.new_run()
                    if not run_seen or event.replaces:
                        run_seen = True
                        try:
                            attached = ctx.on_run(event.run_id)
                            if event.required and attached is not True:
                                raise RuntimeError("depth run binding refused")
                        except Exception:
                            if event.required:
                                try:
                                    ctx.backend.stop(ctx.turn_id)
                                finally:
                                    raise
                            _log.warning("mc turn %s: run binding not recorded; tools refused for this turn", ctx.turn_id)
                    continue
                if isinstance(event, Delta):
                    parts.append(event.text)
                    hook = ctx.job_hook
                    if hook is not None and getattr(hook, "buffers_whole_reply", lambda: False)():
                        continue                                            # a turn that may carry a request is shown whole at the finish (or replaced by the platform's outcome)
                    if hook is not None and not decided:
                        # A reply may begin with a "JOB: " proposal line. Until the first line is known, show the browser nothing,
                        # and never show the marker line itself (what is kept, and shown at the end, is decided at the finish).
                        so_far = "".join(parts)
                        if (hook.holds if hasattr(hook, "holds") else hook.holding)(so_far):
                            continue
                        decided = True
                        consumed = so_far.partition("\n")[0].__len__() + 1 if hook.first_line_candidate(so_far) else 0
                        emitted = consumed
                        shown = so_far[consumed:]
                        if hasattr(hook, "visible_prefix"):
                            shown = hook.visible_prefix(so_far)[consumed:]
                        if shown:
                            self._put(("delta", shown))
                        emitted = max(consumed, consumed + len(shown))
                    elif hook is not None and hasattr(hook, "visible_prefix"):
                        # An ASK line can also come LATER in the reply: nothing from such a line on is shown (the platform's outcome replaces the reply at the finish).
                        full = "".join(parts)
                        vis = hook.visible_prefix(full)
                        if len(vis) > emitted:
                            self._put(("delta", vis[emitted:]))
                            emitted = len(vis)
                    else:
                        self._put(("delta", event.text))
                elif isinstance(event, Finish):
                    with self._stop_lock:
                        self._settling = True
                        if self._interrupt:
                            failure = Failure("stopped", "cancelled")
                            break
                    if final_at is None:
                        final_at = self.clock()
                        self._clean_finish = event.reason == "stop"       # a reply cut short (e.g. "length") is kept, but is not a complete answer
                        text = answer_text("".join(parts), answer_only, whole=answer_whole)
                        if (event.reason in STREAM_ANSWER_FINISH_REASONS and text.strip()
                                and text.strip() != OPENCLAW_NO_RESPONSE):
                            keep_text = text
                            if ctx.job_hook is not None:
                                try:
                                    decision = ctx.job_hook.decide(text, clean=event.reason == "stop")
                                except Exception:
                                    _log.exception("mc turn %s: the job proposal could not be handled", ctx.turn_id)
                                    decision = None
                                if decision is not None:
                                    keep_text, self.job = decision.text, decision.job
                            if ctx.job_hook is not None and not decided and keep_text == text:
                                decided = True                              # a short reply was held back while it might have been a proposal
                                self._put(("delta", text))
                            try:
                                keep_text = ctx.guard(keep_text)
                            except Exception:
                                _log.exception("mc turn %s: the reply guard failed", ctx.turn_id)
                            # Preserve the final-answer suffix and never turn the no-response marker into success.
                            if ctx.closing_note and self._clean_finish and keep_text.strip() and not self.job:
                                keep_text += ctx.closing_note()
                            answered, reply_note = self._keep(keep_text)      # kept now: a disconnect cannot lose it
                        else:
                            failure = Failure("no_run_status")
                            break
                elif isinstance(event, Usage):
                    usage = event
                elif isinstance(event, Failure):
                    failure = event
                    break
            else:
                if final_at is None:
                    failure = Failure("stopped", "cancelled") if ctx.cancel.is_set() else Failure("truncated")
        except Exception:
            _log.exception("mc turn %s: the stream failed", ctx.turn_id)
            failure = failure or Failure("upstream")
        finally:
            try:
                self._finish(started, final_at, parts, usage, failure, answered, reply_note)
            finally:
                # The ledger's claim ends only here, when the backend work has ended.
                end = getattr(self, "_end_info", None) or ("error", "upstream", True)
                self._notify_end(*end)
                RUNS.remove(ctx.turn_id)
                ctx.release()
                self.done.set()
                # A fast follow-up must not race a still-held ledger claim.
                if ctx.paired_stream and self.outcome is not None:
                    self._put(("end", self.outcome), essential=True)

    def _saved_files(self) -> list:
        try:
            return [str(name) for name in self.ctx.saved_files()]
        except Exception as exc:
            _log.warning("mc turn %s: this turn's saved files could not be read (%s)", self.ctx.turn_id, type(exc).__name__)
            return []

    def _finish(self, started, final_at, parts, usage, failure, answered, reply_note):
        ctx = self.ctx
        with self._stop_lock:
            self._settling = True
            stop_acknowledged = self.stop_acknowledged is True
        partial_note = None
        if self._interrupt and stop_acknowledged and answered is None:
            failure = Failure("stopped", "cancelled")
            try:
                partial_note = ctx.preserve_partial("".join(self._visible))
            except Exception:
                _log.exception("mc turn %s: could not keep interrupted text", ctx.turn_id)
                self._partial_failed = True
        ended = self.clock()
        duration_ms = int(((final_at if final_at is not None else ended) - started) * 1000)
        kind = ctx.backend.kind
        if answered is not None and reply_note is not None:
            status, cls = "answered", None
            self._kept_reply_id = reply_note.get("id")
        elif answered is not None:
            status, cls = "error", "not_kept"
        else:
            failure = failure or Failure("truncated")
            cls = failure.cls
            status = ("stopped" if cls == "stopped"
                      else "interrupted" if cls in PARTIAL_CLASSES and parts else failure.turn_status)
        # The header, as turn() does (a cancelled turn does not change it).
        settle = answered if answered is not None else TurnResult(
            failure.turn_status if failure.turn_status in ("error", "unavailable", "timeout_uncertain", "cancelled")
            else "error", kind, failure_class=cls)
        try:
            ctx.backend.settle(settle)
        except Exception:
            pass
        if ctx.mc_health is not None:
            ctx.mc_health.invalidate()
        # The turn capture: an answered, kept reply only, once (this runs once per run),
        # and never able to change the turn's outcome (R6): a failure is "not saved".
        history_saved = None
        if status == "answered" and ctx.capture is not None:
            try:
                history_saved = ctx.capture(reply_note)
            except Exception:
                history_saved = False
        if status == "answered" and getattr(self, "_clean_finish", False):
            try:
                ctx.on_answered()
            except Exception:
                _log.warning("mc turn %s: the answered hook failed", ctx.turn_id)
        if ctx.turn_log is not None:
            ctx.turn_log.record(turn_id=ctx.turn_id, status=status, backend_kind=kind, duration_ms=duration_ms,
                                failure_class=cls, reply_request_id=ctx.reply_key if status == "answered" else None,
                                mode="stream", history_saved=history_saved, steps=self.steps.record(),
                                output_tokens=(usage.completion_tokens if status == "answered" and usage is not None
                                               and usage.source != "stub" else None))
        # Not dispatched: the relay was never reached (not_ready), or it refused
        # before calling MC (a caller, body or busy refusal). A 409 (stopped
        # before MC's headers), 502 or 504 comes after the relay called MC, so
        # the run may have been paid and gets its trace (#275 review, finding 6).
        dispatched = failure is None or (failure.cls != "not_ready" and (
            failure.http_status is None or failure.http_status in RELAY_AFTER_DISPATCH))
        self._end_info = (status, cls, dispatched)
        if kind in REAL_KINDS and dispatched:
            ok = status == "answered"
            self._record_usage(turn_id=ctx.turn_id, status="ok" if ok else "error",
                               prompt_tokens=usage.prompt_tokens if usage and ok else None,
                               completion_tokens=usage.completion_tokens if usage and ok else None,
                               latency_ms=duration_ms, error_class=None if ok else (cls or status),
                               folder=ctx.usage_folder)
        header = {}
        try:
            header = ctx.header() or {}
        except Exception:
            pass
        base = {"turn_id": ctx.turn_id, "backend_kind": kind, "observed_at": now_iso(),
                "mc_state": header.get("state"), "mc_header": header.get("header")}
        if status == "answered":
            try:
                ctx.annotate(reply_note)
            except Exception:
                pass
            output = usage.completion_tokens if usage is not None else None
            turn = reply_note.get("turn") if isinstance(reply_note.get("turn"), dict) else None
            if turn is not None and isinstance(output, int):
                from .usage_join import tokens_text
                turn["output_tokens"], turn["tokens_text"] = output, tokens_text(output)
                if usage.source == "stub":
                    turn["tokens_text"] += " (stub)"
            if turn is not None and "steps" not in turn:
                from .turn_steps import view
                shown = view(self.steps.record())
                if shown is not None:
                    turn["steps"] = shown
            outcome = {**base, "t": "done", "status": "answered", "reply_note": reply_note,
                       "elapsed_s": round(duration_ms / 1000, 1), "output_tokens": output,
                       "message": MESSAGES["answered"]}
            if self.job is not None:
                outcome["job"] = self.job
            if history_saved is not None:
                outcome["history_saved"] = history_saved
        else:
            key = "stopped_confirmed" if cls == "stopped" and stop_acknowledged else cls
            message = MESSAGES.get(key or "") or (
                f"{header.get('header') or 'Master Craftsman did not answer'}. Your note is kept; "
                "Master Craftsman did not answer.")
            if cls == "stopped" and getattr(self, "tool_admission", "none") == "unconfirmed":
                message += " Tool access could not be confirmed revoked; further messages remain paused."
            saved = self._saved_files() if dispatched else []
            if saved:
                message += (f" {'This file was' if len(saved) == 1 else 'These files were'} saved and checked: "
                            f"{', '.join(saved)}. Use the Files button in this chat to download.")
            outcome = {**base, "t": "error", "status": status, "failure_class": cls, "partial": bool(parts),
                       "reply_note": None, "message": message,
                       "stop_acknowledged": stop_acknowledged,
                       "tool_admission": getattr(self, "tool_admission", "none")}
        if partial_note:
            outcome["stopped_note"] = partial_note
        if getattr(self, "_partial_failed", False):
            outcome["message"] += " The incomplete text could not be kept. Further messages remain paused."
        if ctx.mirror_warning:
            outcome["mirror_warning"] = ctx.mirror_warning
        self.outcome = outcome
        _log.info("mc turn %s stream end status=%s class=%s caller_gone=%s", ctx.turn_id, status, cls,
                  self.consumer_gone.is_set())
        DISPATCHED.finish(ctx.request_id, {k: v for k, v in outcome.items() if k != "t"})
        if not ctx.paired_stream:
            self._put(("end", outcome), essential=True)


def answer_text(streamed: str, answer: str | None, *, whole: bool = False) -> str:
    """What is kept: the run's final step when the stream ends with it exactly, so narration between tool steps ("I'll
    read X.") is shown live but not saved as the answer. ``whole``: the stream broke after the answer was finished, and this
    is the finished answer of record. Otherwise the streamed text, as before."""
    if whole and answer and answer.strip():
        return answer.strip()
    if answer and answer.strip() and streamed.rstrip().endswith(answer.strip()) and len(answer.strip()) < len(streamed.strip()):
        return answer.strip()
    return streamed


# ── what the browser reads ────────────────────────────────────────────────────

def _line(obj: dict) -> str:
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n"


def browser_events(run: StreamRun, *, render: Callable[[str], str], clock=time.monotonic, ping_s: float = PING_S):
    """The NDJSON the browser reads. ``ack`` first; the worker starts (and so
    dispatches) only after it. A browser that leaves ends this generator, not
    the run."""
    try:
        yield _line({"t": "ack", "turn_id": run.ctx.turn_id, "observed_at": now_iso(),
                     **({"files": run.ctx.files} if run.ctx.files else {})})
        run.start()
        text = ""
        deltas = 0
        last_render = None
        rendered = -1
        while True:
            try:
                kind, payload = run.queue.get(timeout=ping_s)
            except queue.Empty:
                yield _line({"t": "ping"})
                continue
            if kind == "progress":
                yield _line(payload)
                continue
            if kind == "step":
                # A step begins. The page may lift the first sentence into the status line. The words already
                # shown stay in the next render: clearing them redrew the whole answer on every tool call (#459).
                yield _line(payload)
                continue
            if kind == "delta":
                text += payload
                deltas += 1
                yield _line({"t": "delta", "text": payload})
                now = clock()
                if ((last_render is None or now - last_render >= RENDER_EVERY_S) and deltas != rendered
                        and len(text.encode("utf-8")) <= RENDER_MAX_BYTES):
                    last_render, rendered = now, deltas
                    yield _line({"t": "render", "html": render(text), "deltas": deltas})
                continue
            yield _line(payload)
            return
    finally:
        run.consumer_gone.set()


__all__ = ["DISPATCHED", "RUNS", "DispatchedSet", "Runs", "StreamContext", "StreamRun", "browser_events",
           "MESSAGES", "RENDER_EVERY_S", "RENDER_MAX_BYTES", "PING_S"]
