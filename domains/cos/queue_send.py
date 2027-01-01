"""A message that waits for Chief of Staff goes when its turn comes, also when no page is open (issue 1064).

Serves specs/in-flight-notes.md, section 18; the twin of Master Craftsman's (minimoi_portal/guild_ui/mc_queue_send.py,
section 17). A message the owner types while she answers is held on the server (History.queue_add), but only her open page
ever sent it (drainQueue in templates/cos_ui.html). With the page closed it waited until he came back. This worker sends
the first held line of a chat in that case, as the owner's own turn: the same function the page's request reaches, with
the same context, tools and record. What keeps it safe:

* the history decides alone who sends: History.begin and History.command_begin check a line and take it under the store's
  file lock. Pages, this worker and other processes may all try; one goes, the others are refused or get that same turn.
  What is read here first (History.waiting_heads) is only a hint;
* an open page goes first, because it shows the answer as it is written. A line goes from here only after this process has
  seen it able to go, at every look, for ``GRACE_S``. That is counted on this process's own steady clock and starts again
  when the first line changes, had to wait, or the process restarted: never shorter than the true time;
* it is never more permissive than the page. What a page's request would carry is established first by the caller's
  ``why_not``, or the line stays held, with one log line of ids and a reason.

A restart loses nothing: the queue is a file, and the first look finds what waits. A turn that was running then is
recorded interrupted, which pauses its chat, as before.

Cost: one small file per look, and a chat's turns only when they changed. No look while nothing is held: the thread sleeps
until the history says that something began to wait in this process.

Behind ``COS_QUEUE_SEND`` ("1" turns it on, anything else is off: no thread, nothing read). It imports neither the app nor
Flask: chief_of_staff.py hands in the two functions that do the work.
"""
from __future__ import annotations

import logging
import threading
import time

FLAG = "COS_QUEUE_SEND"
OWNER = "COS_OWNER_PRINCIPAL"     # whose lines these are: the id the portal signs for the owner of this installation
GRACE_S = 8.0                     # an open page looks again within 5 s of a line that had to wait (cos-history-ui.js)
INTERVAL_S = 4.0                  # between looks while something waits
SLOW_INTERVAL_S = 30.0            # when all that waits needs the owner, or the store did not answer
RETRY_FIRST_S, RETRY_MAX_S = 15.0, 300.0      # after a try that did not send it: doubled each time
_log = logging.getLogger("cos.queue_send")


def enabled(environ) -> bool:
    return environ.get(FLAG) == "1"


def together_with(item: dict, rest: list) -> list:
    """The held lines offered to be answered with the first one: the page's own rule (drainQueue in cos_ui.html). The
    server path takes only what it may (held_lines.followers, History.begin)."""
    out = []
    for line in rest if item.get("plain") is True else []:
        if line.get("plain") is not True:
            break
        out.append(line)
    return out


class Sender:
    """One look: find a line that has been able to go for the grace, and start sending it.

    ``why_not(item)`` gives the reason the server may not send this line, or None; ``send(principal, item, together)``
    sends it as the owner's turn and returns (payload, status). Tests call ``run_once`` directly with a fake clock and a
    ``spawn`` that runs at once."""

    def __init__(self, history, principal: str, *, why_not, send, clock=time.monotonic, spawn=None):
        self.history, self.principal, self.why_not, self.send, self.clock = history, principal, why_not, send, clock
        self.spawn = spawn or (lambda fn: threading.Thread(target=fn, name="cos-queue-send-turn", daemon=True).start())
        self.poked = threading.Event()
        self._ready = {}          # request id -> when this process first saw it able to go
        self._tries = {}          # request id -> (tries so far, not again before)
        self._sending = set()     # chats this process is sending in
        self._said = set()
        self._lock = threading.Lock()

    def waits(self, owner) -> None:
        """History.on_waiting: wake up. Only this owner's lines are ever read or sent."""
        if str(owner) == self.principal:
            self.poked.set()
        elif "owner" not in self._said:
            self._said.add("owner")
            _log.warning("cos queue: a line is held for another owner than %s names; the server never sends it", OWNER)

    def run_once(self) -> str:
        """'unavailable' | 'idle' (nothing is held) | 'paused' (all of it needs the owner) | 'waiting' | 'sending' (one was
        started). Starts at most one turn. It writes nothing itself."""
        try:
            heads = self.history.waiting_heads(self.principal)
        except (OSError, ValueError):
            self._ready.clear()                        # not seen able to go at this look: the grace starts again
            return "unavailable"
        now = self.clock()
        ready = [head for head in heads if head["can"] == "ready"]
        self._ready = {h["item"]["request_id"]: self._ready.get(h["item"]["request_id"], now) for h in ready}
        first = {h["item"]["request_id"] for h in heads}
        self._tries = {rid: tried for rid, tried in self._tries.items() if rid in first}
        if not heads:
            return "idle"
        for head in ready:
            item = head["item"]
            rid, cid = item["request_id"], item["conversation_id"]
            count, not_before = self._tries.get(rid, (0, now))
            if now - self._ready[rid] < GRACE_S or now < not_before:
                continue
            with self._lock:
                if cid in self._sending:
                    continue
                self._sending.add(cid)
            self._tries[rid] = (count + 1, now + min(RETRY_MAX_S, RETRY_FIRST_S * 2 ** min(count, 10)))
            try:
                self.spawn(lambda: self._send(item, together_with(item, head["rest"])))
            except Exception:                          # no thread to be had: another look tries again
                with self._lock:
                    self._sending.discard(cid)
                raise
            return "sending"
        return "paused" if all(h["can"] in ("paused", "started") for h in heads) else "waiting"

    def _send(self, item: dict, together: list) -> None:
        """One line, from its facts to the end of its answer. Never raises: this is a thread of its own."""
        rid, cid = item["request_id"], item["conversation_id"]
        try:
            why = self.why_not(item)
            if why:
                self._hold(rid, why)
                return
            _log.info("cos queue %s: no page sent it; the server does, chat %s", rid, cid)
            payload, status = self.send(self.principal, item, together)
            refused = (payload.get("history") or {}).get("refused") if isinstance(payload, dict) else None
            _log.info("cos queue %s: the server's send ended with status %s%s", rid, status,
                      f", refused {refused}" if refused else "")
        except Exception as exc:                       # the type alone: an error's words may quote the message
            _log.error("cos queue %s: the server's send failed (%s)", rid, type(exc).__name__)
        finally:
            with self._lock:
                self._sending.discard(cid)
            self.poked.set()

    def _hold(self, rid: str, why: str) -> None:
        if len(self._said) > 500:
            self._said.clear()
        if (rid, why) not in self._said:
            self._said.add((rid, why))
            _log.warning("cos queue %s: not sent by the server (%s); it stays held for the page", rid, why)


class SenderThread(threading.Thread):
    def __init__(self, sender: Sender):
        super().__init__(name="cos-queue-send", daemon=True)
        self.sender = sender
        self._stop_flag = threading.Event()

    def run(self):
        while not self._stop_flag.is_set():
            self.sender.poked.clear()                  # before the look, so a word given during it is not lost
            try:
                found = self.sender.run_once()
            except Exception as exc:
                _log.error("cos queue send: a look failed (%s)", type(exc).__name__)
                found = "unavailable"
            self.sender.poked.wait({"idle": None, "paused": SLOW_INTERVAL_S, "unavailable": SLOW_INTERVAL_S}.get(found, INTERVAL_S))

    def stop(self):
        self._stop_flag.set()
        self.sender.poked.set()


def start(environ, history, *, why_not, send):
    """Called once when Chief of Staff starts. None, with no thread and nothing read, unless COS_QUEUE_SEND is on, the
    history is on and COS_OWNER_PRINCIPAL names the owner. Else the running SenderThread."""
    if not enabled(environ):
        return None
    principal = str(environ.get(OWNER) or "").strip()
    if history is None or not principal:
        _log.warning("cos queue send: switched on, but the history is off or %s is not set; nothing runs", OWNER)
        return None
    sender = Sender(history, principal, why_not=why_not, send=send)
    history.on_waiting = sender.waits
    thread = SenderThread(sender)
    thread.start()
    _log.info("cos queue send: switched on; a held message goes with no page open")
    return thread
