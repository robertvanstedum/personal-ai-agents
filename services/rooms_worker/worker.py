"""Rooms worker (ROOMS_R1.md §3.8): a sibling container beside Records.

Claims Master Craftsman's meeting turns from Records with its work-scoped
credential, answers each through the MC relay, and posts the reply as MC with
MC's own membership-scoped credential. It has no portal code, import or URL,
so Rooms keeps answering while the portal is down.

Rules it keeps:
- journal before inference; the generated content is saved once and delivered
  under a fresh envelope at every delivery (same idempotency key);
- no relay request without a fresh dispatch-admission answer from Records;
- a stop request from Records stops the relay turn; late output is journaled,
  never posted;
- receipt first on recovery; a lookup or journal failure never means "nothing
  happened", so it never triggers inference.

Logs carry ids and outcomes only: no message text, no credential.
"""
from __future__ import annotations

from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import threading
import time
from uuid import uuid4

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from services.rooms_worker import adapter
from services.rooms_worker.clients import Records, Relay, Unavailable, read_secret
from services.rooms_worker.journal import RoomBridgeError, TurnJournal, peek

DISPATCH_FRESH_S = 5
BUSY_RETRY_S = 5
HEARTBEAT_S = 1
HOSTED_EVERY_S = 10
# After a reply: the meeting's newest messages go to the partner's host, for the owner's next chat (core/recent_talk.py).
TELL_ROWS, TELL_TRIES, TELL_AGAIN_S = 10, 12, 5          # twelve tries take about five and a half minutes
TELL_LOOK_S, TELL_LOOK_FOR_S = 5, 3600                    # then: is there anything new in that meeting?
TEAM_IDS = ("robert", "mc", "cos")                    # core/room_scope owner_private: only such a meeting goes on to his chats
TELL_KINDS = ("message", "proposal", "decision", "task", "task_update", "checkpoint", "document")       # as in Records' snapshot


def log(**fields):
    fields.setdefault("at", datetime.now(timezone.utc).isoformat())
    print(json.dumps(fields, sort_keys=True), flush=True)


# A connector that cannot reach Records used to write a line every second. Three of those
# files reached 251MB and then stopped. One line a minute is enough, and the open log
# stays within this cap (launchd appends, so the process truncates its own stdout).
UNAVAILABLE_LOG_S = 60
LOG_CAP_BYTES = 1_048_576


def cap_stream(fd=1, limit=LOG_CAP_BYTES):
    try:
        if os.fstat(fd).st_size <= limit:
            return
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
    except OSError:
        return


def note_unavailable(last_at, error, now, stream=1):
    """Records did not answer. Keep the loop, and do not fill the log."""
    cap_stream(stream)
    if last_at is not None and now - last_at < UNAVAILABLE_LOG_S:
        return last_at
    log(event="records_unavailable", detail=str(error) or type(error).__name__)
    return now


def told_row(event):
    """One message for the owner's chats. A platform post in his name is the platform's (as in Records' snapshot), and what he shared
    from elsewhere may be someone else's words."""
    who, text, mode = event["actor"], event["body"], (event.get("origin") or {}).get("mode")
    if who == "robert" and mode == "platform_acknowledgement":
        who = "platform"
    elif mode == "relay":
        text = "(shared from elsewhere, not necessarily the speaker's own words) " + text
    return {"created": event["created"], "speaker_id": who, "text": f"(shared a file: {text})" if event["kind"] == "document" else text}


def journal_key(turn_id):
    return "rooms:" + turn_id


# Durable cancel-ack refusals live beside the journal, not in TurnJournal.
# Lines hold turn_id, claim_id, and HTTP status only: no credentials, no payloads.
ACK_REFUSAL_FILE = "cancel_ack_refusal.jsonl"


def _ack_refusal_path(journal):
    return Path(journal.root) / ACK_REFUSAL_FILE


def read_ack_refusals(journal):
    """Set of (turn_id, claim_id) that Records refused with 401 or 403."""
    path = _ack_refusal_path(journal)
    refused = set()
    try:
        info = path.lstat()
    except FileNotFoundError:
        return refused
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
        raise RoomBridgeError("cancel-ack refusal file must be a private regular file.")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        raw = os.read(fd, info.st_size).decode("utf-8")
    finally:
        os.close(fd)
    for line in raw.splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        turn_id, claim_id, status = row.get("turn_id"), row.get("claim_id"), row.get("status")
        if not turn_id or not claim_id or status not in (401, 403):
            raise RoomBridgeError("cancel-ack refusal line is incomplete.")
        refused.add((turn_id, claim_id))
    return refused


def record_ack_refusal(journal, turn_id, claim_id, status):
    """Append a 401/403 refusal for this claim. Never stores credentials or bodies."""
    if status not in (401, 403) or not turn_id or not claim_id:
        raise RoomBridgeError("cancel-ack refusal must name a claim and 401 or 403.")
    path = _ack_refusal_path(journal)
    line = json.dumps({"turn_id": turn_id, "claim_id": claim_id, "status": int(status)},
                      sort_keys=True, separators=(",", ":")) + "\n"
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW
    fd = os.open(path, flags, 0o600)
    try:
        info = os.fstat(fd)
        if info.st_nlink != 1 or info.st_mode & 0o077:
            raise RoomBridgeError("cancel-ack refusal file must be a private regular file.")
        fcntl.flock(fd, fcntl.LOCK_EX)
        os.write(fd, line.encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)


def fingerprint(turn):
    return hashlib.sha256(f"{turn['room']}:{turn['id']}:{turn['trigger_seq']}:{turn['attempt']}".encode()).hexdigest()


class Worker:
    def __init__(self, records_work, records_mc, relay, journal, teammate="mc", alive_path=None, clock=time,
                 agent_id="mc-agent", runtime="OpenClaw", discussion=None):
        self.work = records_work
        self.mc = records_mc
        self.relay = relay
        self.discussion = discussion
        self.journal = journal
        self.teammate = teammate
        self.alive_path = Path(alive_path) if alive_path else None
        self.clock = clock
        self._last_hosted = 0.0
        # Rooms R2 (ROOMS_R2.md §3.2): runtime identity per teammate; the
        # turns this worker is delivering right now, so threaded housekeeping
        # never reconciles or delivers the same turn concurrently.
        self.agent_id, self.runtime = agent_id, runtime
        self._inflight = set()
        self._lock = threading.Lock()
        self._housekeeper = None
        self._untold = {}                 # room -> the last posted reply there, and what the host was told since
        # (turn_id, claim_id) refused 401/403. Loaded from journal.root so a restart
        # does not retry the same claim. Unreadable store fail-closes ack (no POST).
        if journal is None:
            self._ack_revoked = set()
            self._ack_refusals_unreadable = False
        else:
            try:
                self._ack_revoked = read_ack_refusals(journal)
                self._ack_refusals_unreadable = False
            except (OSError, ValueError, RoomBridgeError):
                self._ack_revoked = set()
                self._ack_refusals_unreadable = True
        self.on_committed = None          # optional callback(turn) after Records accepted a reply

    def start_housekeeping(self, every=None):
        """Housekeeping on its own thread (invites, reconciliation, reach), so a
        long turn does not stale the teammate's reach. Idempotent."""
        if self._housekeeper:
            return
        stop = threading.Event()

        def loop():
            while not stop.wait(every or HOSTED_EVERY_S):
                try:
                    self.housekeeping()
                except Exception as error:           # never print payloads or secrets
                    log(event="housekeeping_error", kind=type(error).__name__)
        thread = threading.Thread(target=loop, daemon=True)
        thread.start()
        self._housekeeper = (thread, stop)

    def stop_housekeeping(self):
        if self._housekeeper:
            self._housekeeper[1].set()
            self._housekeeper[0].join(timeout=5)
            self._housekeeper = None

    # ── one pass of the loop ────────────────────────────────────────────────
    def run_once(self):
        self.touch()
        if not self._housekeeper and self.clock.time() - self._last_hosted >= HOSTED_EVERY_S:
            self._last_hosted = self.clock.time()
            self.housekeeping()
        status, data = self.work.call("POST", "/turns/claim", {"addressees": [self.teammate], "discussion_protocol": 1}, key=str(uuid4()))
        if status != 200 or not data.get("turn"):
            self.tell_host()                 # only when nobody waits for an answer
            return False
        turn = data["turn"]
        with self._lock:
            self._inflight.add(turn["id"])
        try:
            self.answer(turn)
        finally:
            with self._lock:
                self._inflight.discard(turn["id"])
        return True

    def housekeeping(self):
        status, hosted = self.work.call("GET", "/hosted-teammates")
        if status != 200:
            log(event="hosted_unavailable", status=status)
            return
        for invite in hosted.get("pending_invites", []):
            if invite["principal"] == self.teammate and invite.get("proven"):
                code, _ = self.mc.call("POST", f"/rooms/{invite['room']}/rsvp", {"state": "accepted"},
                                       key=f"rsvp-accept:{invite['room']}:{self.teammate}")
                log(event="rsvp_accept", room=invite["room"], status=code)
        if hasattr(self.relay, "reconcile_proofs"):
            self.relay.reconcile_proofs(self.mc)       # proofs Records accepted before a crash (B2-02)
        for item in hosted.get("uncertain_turns", []):
            # Only this worker's own teammate (R2-03), and never a turn it is delivering now.
            if item.get("principal", self.teammate) != self.teammate:
                continue
            with self._lock:
                if item["turn_id"] in self._inflight:
                    continue
                self._inflight.add(item["turn_id"])
            try:
                self.recover(item)
            finally:
                with self._lock:
                    self._inflight.discard(item["turn_id"])
        if self.relay.ready():
            report = {"readyz_at": datetime.now(timezone.utc).isoformat()}
            held = getattr(self.relay, "held_reason", None)
            if held:                         # connected, and holding for the owner (a paused MC): not a failure
                report["held"] = held
            self.work.call("POST", f"/hosted-teammates/{self.teammate}/reachable", report, key=str(uuid4()))
        elif getattr(self.relay, "unready_reason", None):
            self.work.call("POST", f"/hosted-teammates/{self.teammate}/reachable",
                           {"readyz_at": datetime.now(timezone.utc).isoformat(), "unready": self.relay.unready_reason},
                           key=str(uuid4()))

    def touch(self):
        if self.alive_path:
            self.alive_path.parent.mkdir(parents=True, exist_ok=True)
            self.alive_path.write_text(datetime.now(timezone.utc).isoformat())

    # ── a claimed turn ──────────────────────────────────────────────────────
    def answer(self, turn):
        key = journal_key(turn["id"])
        try:
            saved = self.journal.reserve(key, fingerprint(turn), {"room": turn["room"], "turn_id": turn["id"]})
        except RoomBridgeError:
            # Started before and unresolved: never infer again for this turn.
            self.fail(turn, turn["claim_id"], "uncertain", "journal_started")
            return
        if saved is None:
            saved = self.infer(turn)
            if saved is None:
                return
        self.deliver(turn, turn["claim_id"], saved)

    def admitted(self, turn, first):
        """(ok, state, asked_at). asked_at is a monotonic time taken BEFORE the
        request, so the freshness window is measured conservatively (review F4)."""
        path = f"/turns/{turn['id']}/start" if first else f"/turns/{turn['id']}/heartbeat"
        body = {"claim_id": turn["claim_id"]} if first else {"claim_id": turn["claim_id"], "intent": "dispatch"}
        asked_at = time.monotonic()
        try:
            status, data = self.work.call("POST", path, body, key=str(uuid4()))
        except Unavailable:
            return False, "records_unavailable", asked_at
        if status == 200 and data.get("dispatch") is True:
            return True, None, asked_at
        return False, data.get("state") or f"http_{status}", asked_at

    def infer(self, turn):
        """Run the relay turn; on success journal the generated content and return it."""
        transport = self.discussion if turn.get("discussion_reply") else self.relay
        if transport is None:
            self.fail(turn, turn["claim_id"], "failed", "discussion_not_configured")
            return None
        first = True
        while True:
            ok, state, asked_at = self.admitted(turn, first)
            if not ok:
                if state == "cancel_requested":
                    self.ack(turn, turn["claim_id"], late_output=False)
                log(event="dispatch_refused", turn=turn["id"], state=state)
                return None
            first = False
            if time.monotonic() - asked_at >= DISPATCH_FRESH_S:
                continue                     # the answer is too old to send on: ask again
            if getattr(transport, "delivers_files", False):
                turn["attachment_delivery"] = "verified_copies_in_request"      # a managed agent is handed verified copies of the room's files with this turn's request
            messages = [] if turn.get("discussion_reply") else adapter.messages(turn)
            if time.monotonic() - asked_at >= DISPATCH_FRESH_S:
                continue
            correlation = uuid4().hex
            watcher = Watcher(self, turn, correlation, transport)
            watcher.start()
            if time.monotonic() - asked_at >= DISPATCH_FRESH_S:
                watcher.stop()               # the send boundary: still fresh, or ask again (review F4)
                continue
            try:
                result = transport.stream(messages, adapter.user_key(turn["room"], turn["id"]), correlation, turn=turn,
                                           admit=lambda: self.spawn_admission(turn))
            finally:
                watcher.stop()
            log(event="relay_turn", turn=turn["id"], correlation=correlation, outcome=result["outcome"],
                detail=result["detail"], chars=len(result["text"]))
            if result["outcome"] == "not_admitted":
                # A runner asked for a fresh admission at its spawn boundary and did
                # not get one; no process started (ROOMS_R2 B2-01).
                if result.get("state") == "cancel_requested":
                    self.ack(turn, turn["claim_id"], late_output=False)
                    return None
                if result.get("state") == "stale":
                    continue
                log(event="dispatch_refused", turn=turn["id"], state=result.get("state"))
                return None
            if watcher.cancelled:
                # A stop cannot be confirmed for a transport that may already have acted, unless the transport says
                # nothing was ever sent for this turn (a definite pre-dispatch refusal): then it is a plain stop.
                if getattr(transport, 'stop_guaranteed', True) is False and result.get('nothing_sent') is not True:
                    self.fail(turn, turn['claim_id'], 'uncertain', 'stop_unconfirmed')
                    return None
                if result["text"]:
                    self.journal.generated(journal_key(turn["id"]),
                                           {"late_output_discarded": True, "chars": len(result["text"])})
                self.ack(turn, turn["claim_id"], late_output=bool(result["text"]))
                return None
            if result["outcome"] == "busy":
                if self.clock.time() > self._deadline(turn):
                    self.fail(turn, turn["claim_id"], "failed", "relay_busy")
                    return None
                self.clock.sleep(BUSY_RETRY_S)
                continue
            if result["outcome"] == "done" and result["text"].strip():
                payload = adapter.reply_payload(turn, result["text"], correlation, result["usage"],
                                                agent_id=self.agent_id, runtime=getattr(transport, "runtime", self.runtime))
                # The outcome of an owner's answer to a card, journaled with the reply, so a recovery delivery sends the same.
                if not turn.get("discussion_reply") and isinstance(result.get("room_decision"), dict):
                    payload["room_decision"] = result["room_decision"]
                self.journal.generated(journal_key(turn["id"]), payload)
                return payload
            if result["outcome"] == "done":
                self.fail(turn, turn["claim_id"], "failed", "empty_reply")      # MC answered nothing
            elif result["outcome"] == "refused":
                # A pre-spawn refusal, or a completed tool-free discussion
                # response that failed validation. Neither is automatically retried.
                self.fail(turn, turn["claim_id"], "failed", result.get("reason") or "relay_refused")
            else:
                # A transport or stream failure after sending: MC may have
                # worked on it. Never claim it failed (review F7).
                reason = (result.get("reason") or "relay_error") if result["outcome"] == "error" else "relay_stopped"
                self.fail(turn, turn["claim_id"], "uncertain", reason)
            return None

    def spawn_admission(self, turn):
        """(granted, state): a fresh dispatch admission at a runner's spawn
        boundary, inside the turn's absolute deadline."""
        if time.time() >= self._deadline(turn):
            return False, "turn_expired"
        ok, state, asked_at = self.admitted(turn, first=False)
        if not ok:
            return False, state
        if time.monotonic() - asked_at >= DISPATCH_FRESH_S:
            return False, "stale"
        return True, None

    @staticmethod
    def _deadline(turn):
        try:
            return datetime.fromisoformat(turn["expires"]).timestamp()
        except (KeyError, ValueError):
            return time.time()

    def deliver(self, turn, claim_id, saved):
        if saved.get("late_output_discarded"):
            self.fail(turn, claim_id, "failed", "late_output_discarded")
            return
        body = {**saved, **adapter.envelope(turn, claim_id)}
        try:
            status, data = self.mc.call("POST", f"/rooms/{turn['room']}/events", body, key=turn["response_key"])
        except Unavailable:
            log(event="post_unconfirmed", turn=turn["id"])      # the lease will expire; recovery is receipt-first
            return
        if status in (200, 201):
            log(event="committed", turn=turn["id"], record=data.get("result", {}).get("id"))
            if hasattr(self.relay, "said") and (turn.get("brief") or {}).get("kind") != "proof":
                with self._lock:
                    seen = [r["seq"] for r in turn.get("transcript") or []][-TELL_ROWS:]
                    self._untold[turn["room"]] = {"turn": turn, "claim_id": claim_id, "tries": 0, "at": 0, "last": None, "until": 0,
                                                  "after": seen[0] - 1 if len(seen) == TELL_ROWS else 0}
            if self.on_committed:
                try:
                    self.on_committed(turn)
                except Exception as error:
                    log(event="on_committed_error", kind=type(error).__name__)
            return
        log(event="post_refused", turn=turn["id"], status=status)
        if status == 409:
            # Fenced: the meeting moved on (pause, stop, removal). Acknowledge a stop request.
            _, hb = self.work.call("POST", f"/turns/{turn['id']}/heartbeat", {"claim_id": claim_id}, key=str(uuid4()))
            if (hb or {}).get("state") == "cancel_requested":
                self.ack(turn, claim_id, late_output=True)

    def tell_host(self):
        """One meeting this partner replied in: read its members and newest messages with the partner's own credential and hand them
        to the host, after the reply and again when something new was said there, until the meeting was quiet for an hour. Whoever
        answers first in a round learns the other's answer this way. A read after the fact: it cannot change, stop or repeat a reply.
        The host decides what it keeps, and keeps nothing while a guest is in the room. CoS's service answers one request at a time
        and a release restarts both, so whatever went wrong is tried again, a few times; then it is let go until the next reply there."""
        with self._lock:
            room = next((r for r, w in self._untold.items() if w["at"] <= self.clock.time()), None)
            if room is None:
                return
            waiting = self._untold.pop(room)
        turn, status = waiting["turn"], 0
        try:
            status, data = self.mc.call("GET", f"/rooms/{room}?after={waiting['after']}")
            fetched = data["events"] if status == 200 else []
            # A guest who was here and has left: nothing said before their last change of membership goes on to his chats.
            # An invitation nobody accepted, to someone who never spoke here, changes nothing.
            waiting_for = {m["id"] for m in data["members"] if m.get("joined") is False and not m.get("last_contribution")}
            floor = max((e["seq"] for e in fetched if e["kind"] == "membership" and e.get("target") not in {*TEAM_IDS, *waiting_for}), default=0)
            events = [e for e in fetched if e["kind"] in TELL_KINDS and e["seq"] > floor][-TELL_ROWS:]
            if events and events[-1]["seq"] != waiting["last"]:
                status = self.relay.said({"room": room, "turn_id": turn["id"], "claim_id": waiting["claim_id"], "title": data["title"],
                                          "members": [{"id": m["id"]} for m in data["members"] if m["id"] not in waiting_for], "rows": [told_row(e) for e in events]})
                if status == 200:
                    waiting.update(last=events[-1]["seq"], until=self.clock.time() + TELL_LOOK_FOR_S)
                    if len(events) == TELL_ROWS:
                        waiting["after"] = events[0]["seq"] - 1
        except Unavailable:
            status = 0
        except Exception as error:           # never print payloads or secrets
            log(event="tell_host_error", turn=turn["id"], kind=type(error).__name__)
            status = 0
        now = self.clock.time()              # after the calls: a slow one must not use up the wait before the next
        if status == 200:
            waiting.update(tries=0, at=now + TELL_LOOK_S)
            again = now < waiting["until"]
        else:
            waiting["tries"] += 1
            waiting["at"] = now + TELL_AGAIN_S * waiting["tries"]
            again = waiting["tries"] < TELL_TRIES
            log(event="host_not_told", turn=turn["id"], status=status, again=again)
        if again:
            with self._lock:
                self._untold.setdefault(room, waiting)                  # a newer reply there goes first

    def recover(self, item):
        """Receipt-first recovery of an uncertain turn (ROOMS_R1.md §3.7)."""
        try:
            state, saved = peek(self.journal, journal_key(item["turn_id"]))
        except Exception:
            log(event="journal_unreadable", turn=item["turn_id"])   # uncertainty, never "nothing"
            return
        if state != "generated" or not saved:
            if item.get("disposition") in ("unresolved_started", "confirmed_absent"):
                return                       # already reported
            # Tell Records what the journal shows, so Robert's choices are honest:
            # started = MC may have answered; nothing = no inference happened.
            self.work.call("POST", f"/turns/{item['turn_id']}/reconciled",
                           {"prior_claim_id": item["prior_claim_id"], "finding": "started" if state == "started" else "nothing"},
                           key=str(uuid4()))
            log(event="reconciled", turn=item["turn_id"], finding=state or "nothing")
            return
        status, data = self.work.call("POST", f"/turns/{item['turn_id']}/recover",
                                      {"prior_claim_id": item["prior_claim_id"]}, key=str(uuid4()))
        if status != 200 or data.get("state") != "recovering":
            log(event="recover", turn=item["turn_id"], state=(data or {}).get("state"), wait=(data or {}).get("wait"))
            return
        turn = data["turn"]
        self.deliver(turn, turn["claim_id"], saved)

    def fail(self, turn, claim_id, outcome, reason):
        self.work.call("POST", f"/turns/{turn['id']}/fail", {"claim_id": claim_id, "outcome": outcome, "reason": reason},
                       key=str(uuid4()))
        log(event="turn_failed", turn=turn["id"], outcome=outcome, reason=reason)

    def ack(self, turn, claim_id, late_output):
        turn_id = turn["id"]
        key = (turn_id, claim_id)
        if self.journal is None or self._ack_refusals_unreadable:
            log(event="stop_ack_unconfirmed", turn=turn_id, late_output=late_output, detail="refusal_store")
            return False
        # Hold the refusal file across re-read and POST so a sibling worker
        # already running sees this claim's 401/403 before it posts again.
        path = _ack_refusal_path(self.journal)
        try:
            fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        except OSError:
            log(event="stop_ack_unconfirmed", turn=turn_id, late_output=late_output, detail="refusal_store")
            return False
        try:
            info = os.fstat(fd)
            if info.st_nlink != 1 or stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
                log(event="stop_ack_unconfirmed", turn=turn_id, late_output=late_output, detail="refusal_store")
                return False
            fcntl.flock(fd, fcntl.LOCK_EX)
            info = os.fstat(fd)
            if info.st_nlink != 1 or info.st_mode & 0o077:
                log(event="stop_ack_unconfirmed", turn=turn_id, late_output=late_output, detail="refusal_store")
                return False
            os.lseek(fd, 0, os.SEEK_SET)
            raw = os.read(fd, info.st_size).decode("utf-8")
            refused = set()
            for line in raw.splitlines():
                if not line.strip():
                    continue
                row = json.loads(line)
                stored_turn, stored_claim, status = row.get("turn_id"), row.get("claim_id"), row.get("status")
                if not stored_turn or not stored_claim or status not in (401, 403):
                    raise RoomBridgeError("cancel-ack refusal line is incomplete.")
                refused.add((stored_turn, stored_claim))
            self._ack_revoked = refused
            if key in refused:
                log(event="stop_ack_revoked", turn=turn_id, late_output=late_output)
                return False
            try:
                status, _data = self.work.call("POST", f"/turns/{turn_id}/cancel-ack",
                                               {"claim_id": claim_id, "late_output": late_output},
                                               key=str(uuid4()))
            except Unavailable:
                log(event="stop_ack_unconfirmed", turn=turn_id, late_output=late_output)
                return False
            if status in (401, 403):
                line = json.dumps({"turn_id": turn_id, "claim_id": claim_id, "status": int(status)},
                                  sort_keys=True, separators=(",", ":")) + "\n"
                os.write(fd, line.encode("utf-8"))
                os.fsync(fd)
                self._ack_revoked.add(key)
                log(event="stop_ack_revoked", turn=turn_id, late_output=late_output)
                return False
            if status in (200, 201, 204):
                log(event="stop_acknowledged", turn=turn_id, late_output=late_output)
                return True
            log(event="stop_ack_unconfirmed", turn=turn_id, late_output=late_output, status=status)
            return False
        except (OSError, ValueError, RoomBridgeError):
            log(event="stop_ack_unconfirmed", turn=turn_id, late_output=late_output, detail="refusal_store")
            return False
        finally:
            os.close(fd)


class Watcher(threading.Thread):
    """Keeps the lease alive while a relay request is open and serves stop
    requests at once (ROOMS_R1.md §3.8). A plain heartbeat never authorizes."""

    def __init__(self, worker, turn, correlation, transport=None):
        super().__init__(daemon=True)
        self.worker, self.turn, self.correlation = worker, turn, correlation
        self.transport = transport or worker.relay
        self._halt = threading.Event()      # not "_stop": Thread.join() calls Thread._stop() (review F1)
        self.cancelled = False

    def run(self):
        while not self._halt.wait(HEARTBEAT_S):
            try:
                status, data = self.worker.work.call("POST", f"/turns/{self.turn['id']}/heartbeat",
                                                     {"claim_id": self.turn["claim_id"]}, key=str(uuid4()))
            except Unavailable:
                continue
            if status in (401,403):
                self.cancelled = True
                self._stop_transport()
                return
            state = (data or {}).get("state")
            if state == "cancel_requested" or state in ("cancelled", "uncertain", "abandoned", "expired"):
                self.cancelled = True
                self._stop_transport()
                return

    def _stop_transport(self):
        self.transport.stop(self.correlation)
        stop_turn = getattr(self.transport, "stop_turn", None)
        if stop_turn is not None:               # CoS: also revoke the turn's tool binding (F2 D9)
            stop_turn(self.turn["id"])

    def stop(self):
        self._halt.set()
        self.join(timeout=5)


def main():
    env = os.environ
    from .transport_profile import PRODUCTION_INTERNAL, admit_runtime
    from .discussion import Discussion
    records_url, profile = admit_runtime(env, kind="worker")
    journal_dir = Path(env.get("ROOMS_JOURNAL_DIR", "/journal"))
    journal_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = open(journal_dir / "worker.lock", "a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)        # one worker per journal
    relay_url = env.get("MC_RELAY_URL", "http://mc-relay:8790")
    secrets = Path(env.get("ROOMS_SECRETS_DIR", "/run/secrets/rooms"))
    transport = Relay(relay_url, read_secret(Path(env.get("MC_RELAY_TOKEN_FILE", str(secrets / "mc-relay.token")))))
    agent_id = "mc-agent"
    if env.get("ROOMS_MC_PORTAL") == "1":
        if profile not in ("dev", PRODUCTION_INTERNAL):
            raise ValueError("mc_portal_host_profile_required")
        from .portal_mc import PortalMC
        transport = PortalMC(secrets / "mc-service.token")
        agent_id = "mc-chat"
    worker = Worker(Records(records_url, lambda: read_secret(secrets / "rooms-worker.token"), profile=profile),
                    Records(records_url, lambda: read_secret(secrets / "mc.token"), profile=profile),
                    transport,
                    TurnJournal(journal_dir / "turns"), teammate=env.get("ROOMS_TEAMMATE", "mc"),
                    alive_path="/tmp/rooms-worker/alive", agent_id=agent_id,
                    discussion=Discussion("mc", secrets / "discussion-gateway.token"))
    log(event="started", records=records_url, relay=relay_url, teammate=worker.teammate, profile=profile)
    worker.start_housekeeping()
    last_down = None
    while True:
        try:
            busy = worker.run_once()
        except Unavailable as error:
            last_down = note_unavailable(last_down, error, time.time())
            busy = False
        except Exception as error:      # keep serving; never print payloads or secrets
            log(event="loop_error", kind=type(error).__name__)
            busy = False
        else:
            last_down = None
        if not busy:
            time.sleep(1)


if __name__ == "__main__":
    main()
