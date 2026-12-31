"""A message that waits for Master Craftsman goes when its turn comes, also when no page is open (issue 1064).

Serves specs/in-flight-notes.md, section 17. A message the owner types while MC answers is kept and put in line on the
server (api._queue_turn), but only an open MC page ever sent it (static/js/mc_queue.js). With the page closed it waited
until he came back. This worker sends the head of the line in that case.

It is the owner's own turn, not a wake (mc_wake.py): the same function the page's request reaches (api._send_waiting),
with the same checks, context, tools and record. What keeps it safe:

* the turn ledger's atomic claim decides alone who sends. This worker, two pages and two portal processes may all try;
  one goes, the others are refused. What is read here first (turn_ledger.waiting_heads) is only a hint;
* an open page goes first, because it shows the answer as it is written. A head goes from here only after this process
  has seen it able to go, at every look, for ``GRACE_S``. That is measured on this process's own steady clock and starts
  again whenever the head changes, was claimed and put back, had to wait, or the portal restarted, so it can only be
  longer than the true time, never shorter. A stored "ready since" would need a new column, and every other candidate
  (the end of the turn before, a pause lifted) leaves some way of becoming ready unrecorded;
* it is never more permissive than the page. A page's request carries facts a worker does not have, so each is
  established here first (``Sender._established``) or the message stays in line, with one log line of ids and a reason.
  No sign-in, token or cookie is made up, and no route of ours is called.

A restart loses nothing: the line is in the ledger, and the first look after a start finds it. A turn that was running
at a restart is recorded unknown and pauses its chat, as before.

Cost: one SELECT on one connection per look, and no look while nothing waits. The thread then sleeps until the ledger
says that something began to wait in this process (turn_ledger.on_waiting). Each process looks after what it put in line.

Behind ``MINIMOI_MC_QUEUE_SEND`` in the mount's admitted settings (off by default: no thread, nothing read).
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone

FLAG = "MINIMOI_MC_QUEUE_SEND"
OWNER = "MINIMOI_MC_TOOLS_PRINCIPAL"    # whose line this is: the owner this deployment names for MC's tools
GRACE_S = 8.0                     # an open page looks again within 5 s of a head that had to wait (mc_queue.js)
INTERVAL_S = 4.0                  # between looks while something waits
SLOW_INTERVAL_S = 30.0            # when all that waits is paused, or the ledger did not answer
RETRY_FIRST_S, RETRY_MAX_S = 15.0, 300.0      # after a try that did not send it: doubled each time
_log = logging.getLogger("guild_ui.mc.queue_send")     # under guild_ui.mc, whose lines staging keeps


def enabled(environ) -> bool:
    return str((environ or {}).get(FLAG, "")).strip().lower() in ("1", "true", "on", "yes")


def _together(head, rest) -> list:
    """The ids of the lines behind a head that are offered to be answered with it: the page's own rule (mc_queue.js,
    pump). The server takes only what it may (api._held_followers, turn_ledger.claim_queued)."""
    out = []
    for entry in rest[:4]:
        marks = entry.get("outcome") or {}
        if entry["conversation_id"] != head["conversation_id"] or marks.get("send_now") or marks.get("first"):
            break
        out.append(entry["id"])
    return out


class Sender:
    """One look: find a head that has been able to go for the grace, and start sending it. Tests call ``run_once``
    directly with a fake clock and a ``spawn`` that runs at once."""

    def __init__(self, *, app, mount, services, principal, clock=time.monotonic, spawn=None):
        self.app, self.mount, self.services, self.principal, self.clock = app, mount, services, principal, clock
        self.spawn = spawn or (lambda fn: threading.Thread(target=fn, name="mc-queue-send-turn", daemon=True).start())
        self.poked = threading.Event()
        self._ready = {}          # (ledger id, claim generation) -> when this process first saw it able to go
        self._tries = {}          # ledger id -> (tries so far, not again before)
        self._sending = set()     # chats this process is sending in
        self._said = set()
        self._lock = threading.Lock()

    def run_once(self) -> str:
        """'off' | 'unavailable' | 'idle' (nothing waits) | 'paused' (all of it) | 'waiting' | 'sending' (one was
        started). Starts at most one turn. It reads the ledger once and writes nothing itself."""
        from .mc import ledger_gate
        from .mc.turn_ledger import LedgerUnavailable
        environ = self.mount.get("feature_environ")
        if not enabled(environ) or not ledger_gate.enabled(environ):
            return "off"
        try:
            heads = self.services.turn_ledger.waiting_heads(self.principal)
        except LedgerUnavailable:
            self._ready.clear()                        # not seen able to go at this look: the grace starts again
            return "unavailable"
        now = self.clock()
        ready = [(h, (h["entry"]["id"], h["entry"]["claim_generation"])) for h in heads if h["can"] == "ready"]
        self._ready = {key: self._ready.get(key, now) for _, key in ready}
        waiting = {h["entry"]["id"] for h in heads}
        self._tries = {lid: tried for lid, tried in self._tries.items() if lid in waiting}
        if not heads:
            return "idle"
        for head, key in ready:
            entry = head["entry"]
            count, not_before = self._tries.get(entry["id"], (0, now))
            if now - self._ready[key] < GRACE_S or now < not_before:
                continue
            with self._lock:
                if entry["conversation_id"] in self._sending:
                    continue
                self._sending.add(entry["conversation_id"])
            self._tries[entry["id"]] = (count + 1, now + min(RETRY_MAX_S, RETRY_FIRST_S * 2 ** min(count, 10)))
            self.spawn(lambda: self._send(entry, head["rest"]))
            return "sending"
        return "paused" if all(h["can"] == "paused" for h in heads) else "waiting"

    def _send(self, entry, rest):
        """One message, from its facts to the end of its answer. Never raises: this is a thread of its own."""
        from . import _worker_config, api
        lid = entry["id"]
        try:
            with self.app.app_context(), _worker_config(self.app, self.mount):
                sent, why = self._established(entry)
                if sent is None:
                    self._hold(lid, why)
                    return
                _log.info("mc queue %s: no page sent it; the server does, chat %s", lid, entry["conversation_id"])
                response = api.send_waiting_for_owner(self.services, sent, lid, _together(entry, rest))
                _log.info("mc queue %s: sent from here, ended with status %s", lid, response.status_code)
        except Exception:
            _log.exception("mc queue %s: the server's send failed", lid)
        finally:
            with self._lock:
                self._sending.discard(entry["conversation_id"])
            self.poked.set()

    def _hold(self, lid, why):
        if len(self._said) > 500:
            self._said.clear()
        if (lid, why) not in self._said:
            self._said.add((lid, why))
            _log.warning("mc queue %s: not sent by the server (%s); it stays in line for the page", lid, why)

    def _established(self, entry):
        """(ServerTurn, None), or (None, why not). What a page's request would say, from the platform's own records.

        That the owner sent it, signed in and on the record, is proven by the entry itself: only his guarded request
        puts a typed message in line, and an off-the-record one is refused there. It is checked again on what was kept.
        A chat or note that no longer exists is not judged here: the shared path refuses it for good, which pauses."""
        from . import api
        from .conversations import ConversationNotFound, conversations_of
        from .mc import held_lines
        if not self.services.mc_turns:
            return None, "mc_turns_off"
        if entry["principal"] != self.principal or entry["kind"] != "typed":
            return None, "not_the_owners_typed_message"
        if api.server_send_needs_page(self.principal):
            return None, "reply_may_need_a_page"
        name = None
        try:
            conv = conversations_of(self.services).get(entry["conversation_id"], self.principal)
        except ConversationNotFound:
            conv = None
        except Exception:
            return None, "chat_unreadable"
        if conv is not None:
            if conv.get("record_mode", "on_record") != "on_record" or conv.get("private"):
                return None, "chat_not_on_record"
            if conv.get("uat") and not self._uat_open(entry):
                return None, "uat_session_over"
            try:
                floor = self.services.floor.for_floor(conv["notes_floor"]) if conv.get("notes_floor") else self.services.floor
                notes = [floor.get_note(n) for n in held_lines.line_ids(entry)]
            except Exception:
                return None, "note_unreadable"
            if any(n is not None and n.get("record_mode") != "on_record" for n in notes):
                return None, "note_not_on_record"
            name = next((n.get("author_label") for n in notes if n is not None), None)
        return api.ServerTurn(self.principal, name, "on_record"), None

    @staticmethod
    def _uat_open(entry) -> bool:
        """A test chat's messages come from a test session, which ends (uat_signin.MAX_AGE_S). A page of an ended one
        can send nothing, so neither does the server; nor where that door is closed, production included. The chat's own
        mark reaches the turn by itself: the turn reads it from the same conversation record."""
        from .. import uat_signin
        try:
            queued = datetime.fromisoformat(str(entry.get("queued_at")))
            age = (datetime.now(timezone.utc) - queued).total_seconds()
        except (TypeError, ValueError):
            return False
        return uat_signin.expected_hash() is not None and age <= uat_signin.MAX_AGE_S


class SenderThread(threading.Thread):
    def __init__(self, sender: Sender):
        super().__init__(name="mc-queue-send", daemon=True)
        self.sender = sender
        self._stop_flag = threading.Event()

    def run(self):
        while not self._stop_flag.is_set():
            self.sender.poked.clear()                  # before the look, so a word given during it is not lost
            try:
                found = self.sender.run_once()
            except Exception:
                _log.exception("mc queue send pass failed")
                found = "unavailable"
            self.sender.poked.wait({"idle": None, "off": None, "paused": SLOW_INTERVAL_S,
                                    "unavailable": SLOW_INTERVAL_S}.get(found, INTERVAL_S))

    def stop(self):
        self._stop_flag.set()
        self.sender.poked.set()


def attach(app, blueprint_name: str, services):
    """Called once when the blueprint is mounted, last. Off unless MINIMOI_MC_QUEUE_SEND is on in this mount's admitted
    settings: then no thread and nothing read. On, it still runs nothing without the turn ledger and a named owner."""
    from .mc import ledger_gate
    mount = app.extensions[blueprint_name]
    environ = mount.get("feature_environ")
    if not enabled(environ):
        return None
    principal = str(environ.get(OWNER) or "").strip()
    if not principal or not ledger_gate.enabled(environ) or services.turn_ledger is None:
        _log.warning("mc queue send: switched on, but the turn ledger is off or %s is not set; nothing runs", OWNER)
        return None
    sender = Sender(app=app, mount=mount, services=services, principal=principal)
    services.turn_ledger.on_waiting = sender.poked.set
    thread = SenderThread(sender)
    thread.start()
    mount["mc_queue_sender"] = sender
    mount["mc_queue_send_thread"] = thread
    _log.info("mc queue send: switched on; a waiting message goes with no page open")
    return sender
