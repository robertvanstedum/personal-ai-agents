"""The canonical CoS history: every Confer conversation, kept and reloadable (spec v0.3 section 4.19, C5 and U6).

Robert, 30 Oct: "when I tab off to MC, all of the text on CoS dissappears when I come back. Plus, there's no history of
chats like in MC." This is the record that fixes both. The CoS backend (minimoi-cos-scheduler) is its only writer;
the agent reads the folder read-only. The records are contracts/cos/v1/conversation.schema.json, validated on every
write.

Layout, under <COS_CONVERSATIONS_DIR>/history/ (production: /opt/minimoi/cos/conversations/history/):

    conversations/<conversation_id>.json   the conversation's metadata, written once
    turns/<conversation_id>.jsonl          every state of every turn, appended; a turn is its last line
    notes/<conversation_id>.jsonl          proactive stream notes, one per note_id
    selection/<owner>.<device>.json        the conversation selected per owner and device, held server-side
    .lock, quarantine-*.bin                writer-private

The rules:
- **A send is idempotent by the client's turn_id.** The same turn_id with the same text returns the turn as it stands;
  with different text, or in another conversation, it is refused.
- **"Saved" is true only after the durable acknowledgment:** the pending turn is fsynced and read back before begin()
  returns, and durable_ack_at says when.
- **A reply lands on its own turn,** found by conversation and turn id, never on whatever conversation is selected
  now. A reply to a turn that had already failed makes it ``recovered``.
- **On start,** a torn last line is quarantined, and a turn still pending from an earlier process is marked failed
  with ``interrupted``: the process that would have answered it is gone (the scheduler is a single process).
- **The monthly recall log** (domains/cos/conversation_log.py) becomes a projection of this history, written after
  each answer and marked ``projection``. The import of the old monthly logs skips those lines.
- **The "Before 1.2" conversation** (cos-before-1-2) is the read-only import of the monthly logs written before the
  history existed.
- **Private** conversations are kept, receive no proactive notes, and are never shelf-ingested.
- **Held lines** (specs/in-flight-notes.md, section 3): lines the owner sent while a reply was running wait in his
  queue, each under its own request id. When the reply ends, the plain ones may be answered by one turn. That turn
  keeps every line in ``lines`` and each leaves the queue in the same locked step, so a line is never answered twice.

The ``robert_source`` verifier (section 4.2) lives here too: a span is Robert's own only when it is a verbatim part of
one of his turns in this history. Turn refs are ``{"type": "cos.turn", "id": "<conversation_id>:<turn_id>"}``.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import secrets
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Mapping
from uuid import UUID, uuid4

from core import durable_files as fsio
from domains.cos import push_raise
from domains.cos.store import contracts
from core.canonical_json import digest

BEFORE_1_2 = "cos-before-1-2"
# The conversation Confer has always used ("owner") becomes the first canonical conversation, titled "CoS". Its id is
# fixed so every process derives the same one, and it keeps the backend session key "owner", so nothing restarts.
DEFAULT_CONVERSATION_ID = "cosc-" + hashlib.sha256(b"minimoi.cos.owner").hexdigest()[:24]
DEFAULT_TITLE = "CoS"
LEGACY_BACKEND_SESSION = "owner"
MAX_REPLY_CHARS = 40_000
PAGE_LIMIT = 100
QUEUE_MAX = 5                 # messages waiting per owner while CoS is busy, as MC's queue (issue #346 P2)
MAX_QUEUED_CHARS = 20_000

_CONVERSATION_ID = re.compile(r"^cosc-[0-9a-f]{12,32}$|^cos-before-1-2$")
_TURN_ID = re.compile(r"^t-[0-9a-f]{12,32}$")
_LINE_ID = re.compile(r"^[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$")
_DEVICE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_MONTHLY_LOG = re.compile(r"^[0-9]{4}-[0-9]{2}\.jsonl$")
_TERMINAL = ("answered", "recovered")


class HistoryRefused(Exception):
    """Nothing was written; ``code`` is fixed vocabulary for the caller and the UI."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _now() -> str:
    # Milliseconds, so turns and conversations started within one second still order correctly.
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def turn_id_for(client_id: str | None) -> str:
    """The canonical turn id for a client's id: ``t-<hex>`` as sent, a UUID's hex, or a fresh one when none is sent."""
    value = (client_id or "").strip()
    if _TURN_ID.match(value):
        return value
    if value:
        try:
            return "t-" + UUID(value).hex
        except ValueError:
            pass
    return "t-" + secrets.token_hex(16)


def backend_session(conversation_id: str) -> str:
    """The id the CoS backend keys its session by: "owner" for the first conversation, the conversation's id after."""
    return LEGACY_BACKEND_SESSION if conversation_id == DEFAULT_CONVERSATION_ID else conversation_id


def turn_ref(conversation_id: str, turn_id: str) -> dict:
    return {"type": "cos.turn", "id": f"{conversation_id}:{turn_id}"}


def _fold(rows: list[dict]) -> dict[str, dict]:
    """turn_id -> the turn as it stands (its last line), in the order turns were first written."""
    turns: dict[str, dict] = {}
    for row in rows:
        turns[row["turn_id"]] = row
    return turns


def _bounded_reply(reply: str) -> str:
    if len(reply) <= MAX_REPLY_CHARS:
        return reply
    marker = f"\n\n[Cut here: the full reply was {len(reply):,} characters.]"
    return reply[: MAX_REPLY_CHARS - len(marker)] + marker


class History:
    """One per conversations folder, in the CoS backend process only."""

    def __init__(self, conversations_dir: Path | str, environment: str, *, clock: Callable[[], str] = _now):
        if environment not in ("dev", "staging", "prod"):
            raise ValueError("environment must be dev, staging or prod")
        self.base = Path(conversations_dir)
        self.root = self.base / "history"
        self.environment = environment
        self._clock = clock
        self._thread_lock = threading.Lock()
        self._needs_recovery = True
        self._interruption_pass_done = False
        # Called with the owner, outside the lock, when a line of his begins to wait or may go again. It must not block
        # or raise (queue_send.py sets an event here). None: nobody listens.
        self.on_waiting: Callable[[object], None] | None = None
        self._standing: dict[str, tuple] = {}     # waiting_heads: chat -> (its turns file as last read, what it said)

    # ---- conversations -----------------------------------------------------------------------------------------

    def ensure_default(self) -> dict:
        with self._locked():
            return self._ensure_conversation(DEFAULT_CONVERSATION_ID, DEFAULT_TITLE, private=False)

    def create(self, title: str, *, private: bool = False, uat: bool = False) -> dict:
        """``uat``: created by the staging UAT session (history_api decides, from the portal's signed claim). The
        conversation works like any other and is never taken into the Vault (core/memory_shelf/cos.py check_meta)."""
        title = " ".join(str(title or "").split())[:120] or "New conversation"
        with self._locked():
            return self._ensure_conversation("cosc-" + secrets.token_hex(12), title, private=bool(private),
                                             uat=uat is True)

    def name_voice_call(self, conversation_id: str, title: str) -> dict | None:
        """A voice call that began on a new chat names that chat (#620).

        A chat that already has a turn, or a title Robert chose, keeps its name.
        The call itself stays in that chat's voice records.
        """
        title = " ".join(str(title or "").split())[:120]
        if not title or not _CONVERSATION_ID.match(conversation_id or ""):
            return None
        with self._locked():
            path = self._conversation_path(conversation_id)
            doc = fsio.read_doc(path)
            if not isinstance(doc, dict) or doc.get("private") or doc.get("read_only"):
                return None
            if _fold(fsio.read_stream(self._turns_path(conversation_id))):
                return doc
            if doc.get("title") not in ("New conversation", "New chat"):
                return doc
            named = dict(doc, title=title)
            if contracts.errors("conversation", "conversation", named):
                return doc
            fsio.write_doc(path, named)
            return named

    def conversation(self, conversation_id: str) -> dict | None:
        if not _CONVERSATION_ID.match(conversation_id or ""):
            return None
        return fsio.read_doc(self._conversation_path(conversation_id))

    def conversations(self, *, limit: int = 50, cursor: str | None = None, activity_owner=None) -> dict:
        """Newest activity first. ``cursor`` is the opaque ``next`` of the page before."""
        limit = max(1, min(int(limit), PAGE_LIMIT))
        offset = int(cursor) if cursor and cursor.isdigit() else 0
        # Read only this owner's queue once. Reuse the history fold below so
        # promoted items still present in the queue file are never counted twice.
        waiting = {}
        if activity_owner is not None:
            for item in self.queue(activity_owner):
                waiting.setdefault(item["conversation_id"], set()).add(turn_id_for(item["request_id"]))
        rows = []
        for path in sorted((self.root / "conversations").glob("*.json")):
            doc = fsio.read_doc(path)
            if doc is None:
                continue
            turns = _fold(fsio.read_stream(self._turns_path(doc["conversation_id"])))
            last = max((t.get("answered_at") or t["created_at"] for t in turns.values()), default=doc["created_at"])
            row = {**doc, "turn_count": len(turns), "last_activity_at": last}
            if activity_owner is not None:
                row["pending_count"] = sum(t["status"] == "pending" for t in turns.values())
                row["queued_count"] = len(waiting.get(doc["conversation_id"], set()).difference(turns))
            rows.append(row)
        rows.sort(key=lambda r: (_instant(r["last_activity_at"]), r["conversation_id"]), reverse=True)
        page = rows[offset: offset + limit]
        more = offset + limit < len(rows)
        return {"items": page, "next": str(offset + limit) if more else None}

    def lately_used(self, since: datetime, limit: int, *, besides: str | None = None) -> tuple[list[str], bool]:
        """The ordinary chats written to since then, newest first, and whether one of them could not be read. Never Private,
        test or read-only chats, nor ``besides``. It opens only those: ``conversations`` reads every chat there is."""
        seen: dict[str, float] = {}
        for folder in ("turns", "notes"):
            for path in (self.root / folder).glob("*.jsonl"):
                at = path.stat().st_mtime
                if at >= since.timestamp() and path.stem != besides:
                    seen[path.stem] = max(at, seen.get(path.stem, 0))
        found, unread = [], False
        for cid in sorted(seen, key=seen.get, reverse=True):
            try:
                doc = self.conversation(cid)
            except OSError:
                doc = None
            if doc is None:
                unread = True
            elif not (doc.get("private") or doc.get("uat") or doc.get("read_only")):
                found.append(cid)
                if len(found) == limit:
                    break
        return found, unread

    # ---- turns -------------------------------------------------------------------------------------------------

    def begin(self, send: dict, *, before_admit=None, lines: list | None = None, owner: object = None,
              from_queue: bool = False, priority: bool = False) -> tuple[dict, bool]:
        """Save Robert's turn durably before anything else happens. Returns (turn, replayed).

        ``lines`` are the lines this turn takes, in order; the first is the turn's own request. The turn keeps each
        with its permanent request id, words and file ids.

        ``from_queue`` says the lines are held lines of ``owner`` (SPEC_CONFER_INFLIGHT_NOTES v0.8 section 4).
        Guarantees, all checked under this lock against the queue as it stands now:
        - the lines are the consecutive front of this conversation's held lines, in order, with the same words and
          files (``queue_item_missing`` when the first is no longer held, ``not_next`` when the order differs);
        - several lines are taken only when each was ruled conversation when it was held (``not_joinable``);
        - nothing is taken while the conversation is paused after a failure (``held_paused``) or a turn in it has
          no outcome yet (``held_waiting``);
        - the turn is written first, then every line it took leaves the queue in one write.
        ``priority`` (Send now on a held line) skips the order check only: it takes no other line with it, and it
        does not pass a pause, which only the owner's own choice (``resume``) lifts.
        A line the owner took back or dropped is refused ``withdrawn`` whoever sends it.
        Nothing is written when a check refuses. A line already recorded on a turn is that turn, replayed, alone
        or with others: it is never answered twice. A caller must not assume a line was taken unless the returned
        turn lists it."""
        if contracts.errors("conversation", "send", send):
            raise HistoryRefused("payload_invalid")
        cid, tid = send["conversation_id"], send["turn_id"]
        with self._locked():
            conversation = fsio.read_doc(self._conversation_path(cid))
            if conversation is None:
                raise HistoryRefused("conversation_not_found")
            if conversation["read_only"]:
                raise HistoryRefused("read_only")
            asked = [l["request_id"] for l in lines or []]
            if owner is not None and asked:
                gone = self._queue_doc_locked(owner)
                if any(r in gone["withdrawn"] for r in asked):
                    raise HistoryRefused("withdrawn")          # he took it back: no page may send it after that
                if any(r in gone["done"] for r in asked):
                    raise HistoryRefused("already_sent")       # a command the platform already carried out
            existing = self._find_locked(tid)
            if existing is not None:
                kept_lines = existing.get("lines") or []
                same_words = (existing["user_text"] == send["text"]
                              or bool(kept_lines and lines and kept_lines[0]["text"] == lines[0]["words"]))
                if existing["conversation_id"] != cid or not same_words or existing.get("context_ref") != send.get("context_ref"):
                    raise HistoryRefused("turn_id_reused")
                if len(asked) > 1 and [l["request_id"] for l in kept_lines] != asked:
                    raise HistoryRefused("turn_id_reused")
                self._forget_held_locked(owner, existing)
                return existing, True
            turns = _fold(fsio.read_stream(self._turns_path(cid)))
            # A line already answered inside another turn is that turn, replayed: the queue cleanup below may not
            # have reached disk before a crash, and the line must not get a second answer.
            holder = _line_holder(turns, tid)
            if holder is not None:
                if holder[1]["text"] != (lines[0]["words"] if lines else send["text"]):
                    raise HistoryRefused("turn_id_reused")
                self._forget_held_locked(owner, holder[0])
                return holder[0], True
            now = self._clock()
            turn = {"schema": "minimoi.cos.turn/1", "conversation_id": cid, "turn_id": tid, "seq": len(turns) + 1,
                    "status": "pending", "user_text": send["text"], "reply_text": None, "created_at": now,
                    "durable_ack_at": now, "answered_at": None, "picture_revision": None,
                    "commitment_receipts": [], "failure_code": None}
            turn.update({k: send[k] for k in ("channel", "context_ref") if k in send})
            taken = []
            if lines:
                if turn_id_for(lines[0]["request_id"]) != tid:
                    raise HistoryRefused("request_mismatch")
                for line in lines[1:]:
                    line_turn = turn_id_for(line["request_id"])
                    if line_turn in turns or _line_holder(turns, line_turn) is not None:
                        raise HistoryRefused("already_sent")
                if from_queue:
                    taken = self._claim_held_locked(owner, cid, lines, turns, priority=priority)
                # A single line whose id is not in the canonical form the record takes keeps no list: its id is still
                # the turn's own (line_ids). Several lines always keep theirs, or the turn is refused as invalid.
                if len(lines) > 1 or _LINE_ID.match(lines[0]["request_id"]):
                    turn["lines"] = [{"request_id": l["request_id"], "text": l["words"], "attachments": list(l.get("names") or []),
                                      "file_ids": list(l.get("file_ids") or [])} for l in lines]
            if before_admit:
                # Last, after every check that can refuse: Send now's admission stops the running reply, and a
                # refused line (withdrawn, paused, no longer held) must never have stopped anything.
                before_admit(self, cid, turns, tid)
            if not turns and conversation.get("title") in ("New conversation", "New chat") and send["text"].strip():
                conversation["title"] = " ".join(send["text"].split())[:120]
                fsio.write_doc(self._conversation_path(cid), conversation)
            kept = self._append_turn_locked(turn)
            if taken:
                # After the turn is on disk, never before, and in one write for every line: a crash between the two
                # leaves the lines in both places, and the replay checks above and held() settle that; the other
                # order could lose his words.
                try:
                    self._drop_held_locked(owner, taken)
                except OSError:
                    pass
            return kept, False

    # ---- a held line the platform carries out itself (a note, a reminder, /new) --------------------------------------
    # It has no turn, so its execution is recorded with the line: marked started before the platform acts, and settled
    # after. A line found started and not settled was interrupted: nobody knows whether it ran, so it is never run
    # again by the platform. One that was carried out is remembered and never run again under the same id.

    def command_begin(self, owner: object, conversation_id: str, request_id: str) -> str:
        """"go": the caller may carry the command out now, once, and must then call ``command_end``.
        "done": it was carried out before; carry out nothing.
        Refuses as ``begin`` does, and ``held_unknown`` (pausing the chat) when an earlier attempt never settled."""
        with self._locked():
            doc = self._queue_doc_locked(owner)
            if request_id in doc["done"]:
                return "done"
            if request_id in doc["withdrawn"]:
                raise HistoryRefused("withdrawn")
            item = next((i for i in doc["items"] if i["request_id"] == request_id), None)
            if item is None or item["conversation_id"] != conversation_id:
                raise HistoryRefused("queue_item_missing")
            if item.get("started"):
                doc["paused"].setdefault(conversation_id, {"reason": "unknown", "held": True, "lines": [request_id],
                                                           "turn_id": None, "at": self._clock()})
                self._write_queue_locked(owner, doc)
                raise HistoryRefused("held_unknown")
            turns = _fold(fsio.read_stream(self._turns_path(conversation_id)))
            self._claim_held_locked(owner, conversation_id, [{"request_id": request_id, "text": item["text"],
                                    "file_ids": [f["file_id"] for f in item["attachments"]]}], turns, priority=False)
            item["started"] = self._clock()
            self._write_queue_locked(owner, doc)       # on disk before the platform acts; a failure here refuses
            return "go"

    def command_end(self, owner: object, conversation_id: str, request_id: str, outcome: str) -> dict | None:
        """Settle a command ``command_begin`` let go. ``outcome``:
        - "done": it was carried out. It leaves the queue and is remembered, in one write.
        - "failed": the platform refused it before doing anything. It stays held, first, and may be retried.
        - "unknown": nobody knows. It stays held and marked started, and is never run again by the platform.
        Returns the pause set for "failed" and "unknown". If this write cannot be made the line stays marked
        started, which is the safe reading: unknown."""
        with self._locked():
            doc = self._queue_doc_locked(owner)
            item = next((i for i in doc["items"] if i["request_id"] == request_id), None)
            pause = None
            if outcome == "done":
                doc["items"] = [i for i in doc["items"] if i["request_id"] != request_id]
                doc["done"].append(request_id)
                # A second sender that found it started while it was still running paused the chat on it as unknown
                # (command_begin). Now it is known: that pause goes, and only that one.
                if doc["paused"].get(conversation_id, {}).get("held") and doc["paused"][conversation_id]["lines"] == [request_id]:
                    del doc["paused"][conversation_id]
            elif item is not None:
                if outcome == "failed":
                    item.pop("started", None)
                pause = doc["paused"][conversation_id] = {
                    "reason": "failed" if outcome == "failed" else "unknown", "held": True,
                    "lines": [request_id], "turn_id": None, "at": self._clock()}
            self._write_queue_locked(owner, doc)
            return dict(pause) if pause else None

    def _claim_held_locked(self, owner: object, cid: str, lines: list, turns: dict, *, priority: bool) -> list:
        """The request ids ``lines`` may take from the queue, or a refusal. Reads only; the caller writes."""
        doc = self._queue_doc_locked(owner)
        here = [i for i in doc["items"] if i["conversation_id"] == cid]
        ids = [l["request_id"] for l in lines]
        by_id = {i["request_id"]: i for i in here}
        if ids[0] not in by_id:
            raise HistoryRefused("queue_item_missing")
        if self._pause_locked(owner, doc, cid, turns) is not None:
            raise HistoryRefused("held_paused")
        if any(by_id[r].get("started") for r in ids if r in by_id):
            raise HistoryRefused("held_unknown")
        if not priority:
            if any(t["status"] == "pending" for t in turns.values()):
                raise HistoryRefused("held_waiting")
            if [i["request_id"] for i in here[:len(ids)]] != ids:
                raise HistoryRefused("queue_item_missing" if any(r not in by_id for r in ids) else "not_next")
        elif len(ids) != 1:
            raise HistoryRefused("not_joinable")
        for line in lines:
            item = by_id[line["request_id"]]
            if item["text"] != line["text"] or [f["file_id"] for f in item["attachments"]] != list(line.get("file_ids") or []):
                raise HistoryRefused("request_mismatch")
            if len(ids) > 1 and item.get("plain") is not True:
                raise HistoryRefused("not_joinable")
        return ids

    def answer(self, conversation_id: str, turn_id: str, reply: str, *, picture_revision: str | None = None,
               commitment_receipts: list[str] | tuple = ()) -> dict:
        """Put the reply on its own turn. A failed turn that is answered after all becomes ``recovered``."""
        reply = _bounded_reply(str(reply or ""))
        with self._locked():
            current = self._turn_locked(conversation_id, turn_id)
            if current.get("failure_code") == "owner_stop":
                raise HistoryRefused("owner_stopped")
            if current["status"] in _TERMINAL:
                if current["reply_text"] == reply:
                    return current
                raise HistoryRefused("transition_not_allowed")
            status = "answered" if current["status"] == "pending" else "recovered"
            turn = dict(current, status=status, reply_text=reply, answered_at=self._clock(),
                        picture_revision=picture_revision if picture_revision is not None else current["picture_revision"],
                        commitment_receipts=list(commitment_receipts) or current["commitment_receipts"])
            if status == "answered":
                turn["failure_code"] = None
            kept = self._append_turn_locked(turn)
        # Phone push (#787): her reply is now saved for the owner. Non-blocking; nothing without its env; never fails here.
        push_raise.reply_saved(conversation_id, turn_id)
        return kept

    def stop(self, conversation_id: str, turn_id: str, fence) -> dict:
        """Fence tools and suppress a late reply under the same lock as answer.

        This records owner intent, not proof that provider work has terminated.
        Existing work may finish; the execution lane remains held by its caller.
        """
        with self._locked():
            current = self._turn_locked(conversation_id, turn_id)
            if current["status"] in _TERMINAL:
                return current
            marked = fence()
            if current.get("failure_code") == "owner_stop":
                return current
            update = dict(current, status="failed", failure_code="owner_stop")
            if isinstance(marked, str) and marked:
                update["reply_text"] = _bounded_reply(marked)
            return self._append_turn_locked(update)

    def fail(self, conversation_id: str, turn_id: str, code: str, reply_text: str | None = None) -> dict:
        with self._locked():
            current = self._turn_locked(conversation_id, turn_id)
            if current["status"] == "failed":
                return current
            if current["status"] != "pending":
                raise HistoryRefused("transition_not_allowed")
            update = dict(current, status="failed", failure_code=code)
            if isinstance(reply_text, str) and reply_text.strip():
                update["reply_text"] = _bounded_reply(reply_text.strip())
            kept = self._append_turn_locked(update)
            self._pause_behind_locked(kept)
            return kept

    def turn(self, conversation_id: str, turn_id: str) -> dict | None:
        if not _CONVERSATION_ID.match(conversation_id or ""):
            return None
        return _fold(fsio.read_stream(self._turns_path(conversation_id))).get(turn_id)

    def all_turns(self, conversation_id: str) -> dict[str, dict]:
        """turn_id -> turn for one conversation, from one read of its file. Many ``turn`` calls would read it each time."""
        if not _CONVERSATION_ID.match(conversation_id or ""):
            return {}
        return _fold(fsio.read_stream(self._turns_path(conversation_id)))

    def turns(self, conversation_id: str, *, before_seq: int | None = None, limit: int = 50) -> dict:
        """One page of a conversation, oldest first; ``next_before_seq`` fetches the page before it."""
        if self.conversation(conversation_id) is None:
            raise HistoryRefused("conversation_not_found")
        limit = max(1, min(int(limit), PAGE_LIMIT))
        rows = sorted(_fold(fsio.read_stream(self._turns_path(conversation_id))).values(), key=lambda t: t["seq"])
        if before_seq is not None:
            rows = [t for t in rows if t["seq"] < before_seq]
        page = rows[-limit:]
        more = len(rows) > len(page)
        notes = [n for n in fsio.read_stream(self._notes_path(conversation_id))]
        if page:
            low = page[0]["created_at"] if more else None
            notes = [n for n in notes if low is None or _instant(n["created_at"]) >= _instant(low)]
        return {"conversation_id": conversation_id, "items": page, "notes": notes,
                "next_before_seq": page[0]["seq"] if more else None}

    # ---- proactive notes ---------------------------------------------------------------------------------------

    def add_note(self, note: dict, *, replay_payload: bool = False) -> tuple[dict, bool]:
        """A briefing, nudge, incident or consultation note. One per note_id; never into a Private conversation."""
        if contracts.errors("conversation", "stream_note", note):
            raise HistoryRefused("payload_invalid")
        cid = note["conversation_id"]
        with self._locked():
            conversation = fsio.read_doc(self._conversation_path(cid))
            if conversation is None:
                raise HistoryRefused("conversation_not_found")
            if conversation["private"]:
                raise HistoryRefused("private_conversation")
            path = self._notes_path(cid)
            for row in fsio.read_stream(path):
                if row["note_id"] == note["note_id"]:
                    # A signed delivery retry has a fresh local receipt time. Compare every
                    # other field against the immutable note, even outside the visible page.
                    if replay_payload and row == dict(note, created_at=row["created_at"]):
                        return row, True
                    if digest(row) != digest(note):
                        raise HistoryRefused("note_id_reused")
                    return row, True
            self._append_verified(path, note)
            return note, False

    # ---- selection -----------------------------------------------------------------------------------------------

    def select(self, owner: object, device: str | None, conversation_id: str) -> dict:
        owner_key = _owner_key(owner)
        if self.conversation(conversation_id) is None:
            raise HistoryRefused("conversation_not_found")
        record = {"owner": owner_key, "device": _device(device), "conversation_id": conversation_id,
                  "at": self._clock()}
        with self._locked():
            fsio.write_doc(self._selection_path(owner, device), record)
        return record

    def selected(self, owner: object, device: str | None) -> str:
        """The owner's selected conversation on this device, else the first conversation."""
        try:
            record = fsio.read_doc(self._selection_path(owner, device))
        except OSError:
            record = None
        cid = (record or {}).get("conversation_id")
        if cid and self.conversation(cid) is not None:
            return cid
        return self.ensure_default()["conversation_id"]

    # ---- the robert_source verifier (section 4.2) ----------------------------------------------------------------

    def verify_robert_source(self, ref: dict, text: str) -> bool:
        """True only when ``text`` is a verbatim span of Robert's words in the turn ``ref`` names."""
        if not isinstance(ref, dict) or ref.get("type") != "cos.turn" or not isinstance(text, str) or not text.strip():
            return False
        cid, _, tid = str(ref.get("id", "")).partition(":")
        try:
            turn = self.turn(cid, tid)
        except OSError:
            return False
        return turn is not None and text in turn["user_text"]

    # ---- recovery ------------------------------------------------------------------------------------------------

    def recover(self) -> dict:
        with self._locked():
            return dict(self._last_recovery)

    def _recover_locked(self) -> dict:
        counts = {"quarantined": 0, "interrupted": 0}
        fsio.ensure_dir(self.root)
        for folder in ("turns", "notes"):
            for path in sorted((self.root / folder).glob("*.jsonl")):
                counts["quarantined"] += fsio.quarantine_torn_tail(path, self.root)
        # Only the first recovery of this process marks pending turns interrupted: those belonged to a process that is
        # gone. A later recovery (after a read-back mismatch) must not touch turns this process is still answering.
        if not self._interruption_pass_done:
            for path in sorted((self.root / "turns").glob("*.jsonl")):
                for turn in _fold(fsio.read_stream(path)).values():
                    if turn["status"] == "pending":
                        self._pause_behind_locked(
                            self._append_turn_locked(dict(turn, status="failed", failure_code="interrupted")))
                        counts["interrupted"] += 1
            self._interruption_pass_done = True
        self._last_recovery = counts
        self._needs_recovery = False
        return counts

    # ---- the legacy import (section 4.19: "Before 1.2") ----------------------------------------------------------

    def import_monthly_logs(self, log_dir: Path | str | None = None) -> dict:
        """Import the monthly recall logs as the read-only "Before 1.2" conversation. Safe to re-run: each line maps
        to one fixed turn id, already-imported turns are skipped, and projection lines of this history are ignored."""
        folder = Path(log_dir) if log_dir else self.base
        lines = []
        for path in sorted(folder.iterdir()):
            if not _MONTHLY_LOG.match(path.name):
                continue
            for row in fsio.read_stream(path):
                if isinstance(row, dict) and not row.get("projection"):
                    lines.append(row)
        lines.sort(key=lambda r: _instant(r.get("at") or ""))
        counts = {"read": len(lines), "imported": 0, "already": 0, "skipped_empty": 0}
        with self._locked():
            created = lines[0]["at"] if lines and _is_timestamp(lines[0].get("at")) else self._clock()
            self._ensure_conversation(BEFORE_1_2, "Before 1.2", private=False, read_only=True, created_at=created)
            path = self._turns_path(BEFORE_1_2)
            turns = _fold(fsio.read_stream(path))
            for row in lines:
                tid = _legacy_turn_id(row)
                if tid in turns:
                    counts["already"] += 1
                    continue
                words, at = str(row.get("robert") or ""), row.get("at")
                if not words.strip() or not _is_timestamp(at):
                    counts["skipped_empty"] += 1
                    continue
                turn = {"schema": "minimoi.cos.turn/1", "conversation_id": BEFORE_1_2, "turn_id": tid,
                        "seq": len(turns) + 1, "status": "answered", "user_text": words[:20_000],
                        "reply_text": _bounded_reply(str(row.get("cos") or "")), "created_at": at,
                        "durable_ack_at": at, "answered_at": at, "picture_revision": None,
                        "commitment_receipts": [], "failure_code": None}
                turns[tid] = self._append_turn_locked(turn)
                counts["imported"] += 1
        return counts

    # ---- waiting messages -----------------------------------------------------------------------------------------
    # The owner may keep typing while CoS works. A message sent then waits here, saved, until it goes through the ordinary
    # send path once the current turn is done: from his open page, or from the server when no page sends it
    # (queue_send.py, off unless COS_QUEUE_SEND is on). Nothing here ever starts a turn, and ``begin`` and
    # ``command_begin`` alone decide who sends a line: they check and take it under this store's lock, which every
    # thread and process that opens the folder shares.

    def queue(self, owner: object, conversation_id: str | None = None) -> list[dict]:
        """The held lines as stored, without the lock (begin's own checks call this under it). ``held`` is the view
        for a page: settled against the turns and with the pause."""
        items = (fsio.read_doc(self._queue_path(owner)) or {}).get("items", [])
        return [i for i in items if conversation_id is None or i["conversation_id"] == conversation_id]

    def held(self, owner: object, conversation_id: str) -> dict:
        """{"items": this chat's held lines in order, "pause": the pause that holds them or None}.

        Guarantees: a line already recorded on a turn is not listed (a crash between saving a turn and clearing the
        queue leaves it in both places; the turn wins and the queue is repaired here), and a failure the store has
        seen holds the lines behind it until the owner resolves it (``resume``), whichever page or device asks."""
        with self._locked():
            doc = self._queue_doc_locked(owner)
            if not _CONVERSATION_ID.match(conversation_id or ""):
                return {"items": [], "pause": None}
            if conversation_id not in doc["paused"] and not any(i["conversation_id"] == conversation_id for i in doc["items"]):
                return {"items": [], "pause": None}
            turns = _fold(fsio.read_stream(self._turns_path(conversation_id)))
            done = [i["request_id"] for i in doc["items"] if i["conversation_id"] == conversation_id
                    and (turn_id_for(i["request_id"]) in turns or _line_holder(turns, turn_id_for(i["request_id"])) is not None)]
            if done:
                doc["items"] = [i for i in doc["items"] if i["request_id"] not in done]
                self._write_queue_locked(owner, doc)
            pause = self._pause_locked(owner, doc, conversation_id, turns)
            return {"items": [i for i in doc["items"] if i["conversation_id"] == conversation_id], "pause": pause}

    def queue_add(self, owner: object, *, conversation_id: str, request_id: str, text: str,
                  attachments: list | None = None, plain: bool = False, first: bool = False,
                  uat: bool = False) -> tuple[str, list[dict]]:
        """("queued" | "replayed", this chat's waiting messages). Refuses with HistoryRefused, writing nothing.

        ``plain`` is the caller's ruling, made now, that this line is ordinary conversation with no command of the
        platform's in it. It is final: only lines held as plain are ever answered together with others, and their
        joined words are never read for commands again. ``first`` holds the line ahead of this chat's other held
        lines (a command sent with Send now); it stays behind lines already held first, and one more than
        QUEUE_MAX may wait so that a full queue never refuses it. ``uat``: a staging test session held it (the portal's
        signed claim); it is kept with the line, because that session ends (queue_send.py)."""
        text = str(text or "").strip()
        files = [{"file_id": str(a.get("file_id")), "name": str(a.get("name") or "file")[:200]}
                 for a in (attachments or []) if isinstance(a, dict) and a.get("file_id")][:10]
        if not text and not files:
            raise HistoryRefused("empty")
        if len(text) > MAX_QUEUED_CHARS:
            raise HistoryRefused("too_long")
        try:
            UUID(str(request_id))
        except ValueError:
            raise HistoryRefused("invalid_request") from None
        with self._locked():
            conv = self.conversation(conversation_id)
            if conv is None or conv.get("read_only"):
                raise HistoryRefused("conversation_unavailable")
            doc = self._queue_doc_locked(owner)
            items = doc["items"]
            if request_id in doc["withdrawn"]:
                raise HistoryRefused("withdrawn")              # taken back: a stale page cannot hold it again
            if request_id in doc["done"]:
                raise HistoryRefused("already_sent")
            same = next((i for i in items if i["request_id"] == request_id), None)
            if same is not None:
                if (same["conversation_id"], same["text"], same["attachments"]) != (conversation_id, text, files):
                    raise HistoryRefused("request_mismatch")
                if first and not same.get("first"):
                    self._move_first(items, same)
                    self._write_queue_locked(owner, doc)
                return "replayed", [i for i in items if i["conversation_id"] == conversation_id]
            turns = _fold(fsio.read_stream(self._turns_path(conversation_id)))
            sent = turn_id_for(request_id)
            if sent in turns or _line_holder(turns, sent) is not None:
                raise HistoryRefused("already_sent")
            if len(items) >= QUEUE_MAX + int(first is True):
                raise HistoryRefused("queue_full")
            item = {"request_id": request_id, "conversation_id": conversation_id, "text": text,
                    "attachments": files, "queued_at": _now(), "plain": plain is True}
            if uat is True:
                item["uat"] = True                             # absent on every ordinary line
            items.append(item)
            if first:
                self._move_first(items, item)
            self._write_queue_locked(owner, doc)
            self._pause_locked(owner, doc, conversation_id, turns)
            here = [i for i in items if i["conversation_id"] == conversation_id]
        self._waits(owner)
        return "queued", here

    def _waits(self, owner: object) -> None:
        if self.on_waiting is not None:
            self.on_waiting(owner)

    def waiting_heads(self, owner: object) -> list[dict]:
        """The first held line of each of this owner's chats: {"item", "rest" (the lines behind it, in order), "can"}.

        ``can`` is "ready" (nothing here stands in its way), "busy" (a turn in the chat has no outcome yet), "paused"
        (after a failure, until the owner resolves it), "started" (a command somebody began and nobody settled) or
        "unreadable" (the chat's turns could not be read). A hint only, by the rules ``begin`` applies: it takes
        nothing, writes nothing and never sets a pause. Raises OSError when the queue itself cannot be read.
        With nothing held it reads one small file; a chat's turns are read again only when their file changed."""
        with self._locked():
            doc = self._queue_doc_locked(owner)
            chats: dict[str, list] = {}
            for item in doc["items"]:
                chats.setdefault(item["conversation_id"], []).append(item)
            self._standing = {cid: seen for cid, seen in self._standing.items() if cid in chats}
            heads = []
            for cid, items in chats.items():
                try:
                    busy, last = self._standing_locked(cid)
                    can = ("paused" if cid in doc["paused"] or self._unresolved(doc, cid, last)
                           else "started" if items[0].get("started") else "busy" if busy else "ready")
                except (OSError, ValueError, KeyError, TypeError):
                    can = "unreadable"
                heads.append({"item": items[0], "rest": items[1:], "can": can})
            return heads

    def _standing_locked(self, cid: str) -> tuple[bool, dict | None]:
        """(a turn in this chat has no outcome yet, its latest turn), from the turns file, read only when it changed."""
        try:
            stat = self._turns_path(cid).stat()
            mark = (stat.st_mtime_ns, stat.st_size)
        except FileNotFoundError:
            mark = None
        seen = self._standing.get(cid)
        if seen is None or seen[0] != mark:
            turns = _fold(fsio.read_stream(self._turns_path(cid)))
            last = max(turns.values(), key=lambda t: t["seq"], default=None)
            seen = self._standing[cid] = (mark, any(t["status"] == "pending" for t in turns.values()),
                                          last and {k: last.get(k) for k in ("turn_id", "status", "failure_code")})
        return seen[1], seen[2]

    def queue_first(self, owner: object, request_id: str) -> list[dict] | None:
        """Hold this line ahead of its chat's other held lines. None when it is no longer held."""
        with self._locked():
            doc = self._queue_doc_locked(owner)
            item = next((i for i in doc["items"] if i["request_id"] == request_id), None)
            if item is None:
                return None
            if not item.get("first"):
                self._move_first(doc["items"], item)
                self._write_queue_locked(owner, doc)
            return [i for i in doc["items"] if i["conversation_id"] == item["conversation_id"]]

    @staticmethod
    def _move_first(items: list, item: dict) -> None:
        """Ahead of its chat's lines, behind those already first: the earlier command still runs first."""
        items.remove(item)
        item["first"] = True
        at = next((n for n, other in enumerate(items)
                   if other["conversation_id"] == item["conversation_id"] and not other.get("first")), len(items))
        items.insert(at, item)

    def queue_remove(self, owner: object, request_id: str) -> bool:
        """The owner takes one held line back. True when it was held. The id is remembered as withdrawn, so no page
        can hold or send that line again; he sends it again as a new message. A pause that named only this line
        goes with it."""
        with self._locked():
            doc = self._queue_doc_locked(owner)
            kept = [i for i in doc["items"] if i["request_id"] != request_id]
            if len(kept) == len(doc["items"]):
                return False
            doc["items"] = kept
            doc["withdrawn"].append(request_id)
            for cid, pause in list(doc["paused"].items()):
                if pause.get("held") and request_id in pause.get("lines", []):
                    pause["lines"] = [r for r in pause["lines"] if r != request_id]
                    if not pause["lines"]:
                        del doc["paused"][cid]
            self._write_queue_locked(owner, doc)
            return True

    # ---- the pause after a failure (v0.8 section 4, item 6) -----------------------------------------------------------
    # A failed turn holds the lines behind it until the owner resolves it. The pause is kept in the owner's queue file,
    # so a reload, a restart or another device sees the same thing, and the send path refuses held lines while it stands.

    def pause_held(self, owner: object, conversation_id: str, request_ids: list, *, unknown: bool) -> dict | None:
        """Pause this chat on held lines that could not be carried out and are still held (a command the platform
        failed on, a send refused before any turn was saved). None when none of them is held any more."""
        with self._locked():
            doc = self._queue_doc_locked(owner)
            still = [i["request_id"] for i in doc["items"]
                     if i["conversation_id"] == conversation_id and i["request_id"] in request_ids]
            if not still:
                return None
            doc["paused"][conversation_id] = {"reason": "unknown" if unknown else "failed", "held": True,
                                              "lines": still, "turn_id": None, "at": self._clock()}
            self._write_queue_locked(owner, doc)
            return dict(doc["paused"][conversation_id])

    def resume(self, owner: object, conversation_id: str, action: str, *, uat: bool = False) -> dict:
        """The owner resolves a pause. ``action``:
        - "retry": the failed lines go again, first. Refused ``unknown_outcome`` unless the failure is confirmed:
          a line whose delivery is unknown is never sent again by the platform.
        - "drop": the failed lines are dropped and the rest go. For a failed turn already recorded, the record
          stays as it is.
        - "send_rest": the pause is lifted and the rest go; the failed turn stays recorded as failed.
        ``uat`` marks lines held again by "retry" as ``queue_add`` does.
        Returns {"result": "resumed" | "not_paused", ...}. Refuses with HistoryRefused, changing nothing."""
        if action not in ("retry", "drop", "send_rest"):
            raise HistoryRefused("invalid_request")
        with self._locked():
            doc = self._queue_doc_locked(owner)
            pause = doc["paused"].get(conversation_id)
            if pause is None:
                return {"result": "not_paused"}
            if action == "retry" and pause["reason"] != "failed":
                raise HistoryRefused("unknown_outcome")
            if pause.get("held"):
                if action == "send_rest":
                    raise HistoryRefused("invalid_request")       # the failed lines are still first: retry or drop
                if action == "drop":
                    doc["items"] = [i for i in doc["items"] if i["request_id"] not in pause["lines"]]
                    doc["withdrawn"].extend(pause["lines"])
            elif action == "retry":
                turn = _fold(fsio.read_stream(self._turns_path(conversation_id))).get(pause["turn_id"])
                again = [{"request_id": str(uuid4()), "conversation_id": conversation_id,
                          "text": "" if line["attachments"] and line["text"] == _files_words(line["attachments"]) else line["text"],
                          "attachments": [{"file_id": f, "name": n} for f, n in zip(line.get("file_ids") or [], line["attachments"])],
                          "queued_at": _now(), "plain": len(turn["lines"]) > 1, "first": True, "retry_of": line["request_id"]}
                         for line in (turn or {}).get("lines") or []]
                for line in again if uat is True else []:
                    line["uat"] = True
                if not again or any(len(l.get("file_ids") or []) != len(l["attachments"]) for l in turn["lines"]):
                    raise HistoryRefused("retry_unavailable")
                at = next((n for n, i in enumerate(doc["items"]) if i["conversation_id"] == conversation_id), len(doc["items"]))
                doc["items"][at:at] = again
            if pause.get("turn_id"):
                doc["released"][conversation_id] = pause["turn_id"]
            del doc["paused"][conversation_id]
            self._write_queue_locked(owner, doc)
            here = [i for i in doc["items"] if i["conversation_id"] == conversation_id]
        self._waits(owner)
        return {"result": "resumed", "action": action, "items": here}

    def _pause_locked(self, owner: object, doc: dict, cid: str, turns: dict) -> dict | None:
        """This chat's pause, setting it when its latest turn failed with lines still held and the owner has not
        resolved that failure. Owner Stop is his own act and pauses nothing."""
        pause = doc["paused"].get(cid)
        if pause is not None:
            return dict(pause)
        last = max(turns.values(), key=lambda t: t["seq"], default=None)
        if not self._unresolved(doc, cid, last) or not any(i["conversation_id"] == cid for i in doc["items"]):
            return None
        doc["paused"][cid] = _pause_for(last, self._clock())
        self._write_queue_locked(owner, doc)
        return dict(doc["paused"][cid])

    @staticmethod
    def _unresolved(doc: dict, cid: str, last: dict | None) -> bool:
        """The chat's latest turn failed, not by his own Stop, and he has not resolved it."""
        return (last is not None and last["status"] == "failed" and last.get("failure_code") != "owner_stop"
                and doc["released"].get(cid) != last["turn_id"])

    def _pause_behind_locked(self, turn: dict) -> None:
        """A turn has just failed: pause every owner's held lines in its chat. Never raises: the failure is
        recorded already, and ``held`` and ``begin`` set the same pause when they next look."""
        if turn.get("failure_code") == "owner_stop":
            return
        try:
            for path in sorted((self.root / "queue").glob("*.json")):
                doc = _queue_doc(fsio.read_doc(path))
                cid = turn["conversation_id"]
                if cid in doc["paused"] or not any(i["conversation_id"] == cid for i in doc["items"]):
                    continue
                doc["paused"][cid] = _pause_for(turn, self._clock())
                fsio.write_doc(path, doc)
        except Exception:
            pass

    def _queue_doc_locked(self, owner: object) -> dict:
        return _queue_doc(fsio.read_doc(self._queue_path(owner)))

    def _write_queue_locked(self, owner: object, doc: dict) -> None:
        fsio.write_doc(self._queue_path(owner), doc)

    def _drop_held_locked(self, owner: object, request_ids: list) -> None:
        doc = self._queue_doc_locked(owner)
        kept = [i for i in doc["items"] if i["request_id"] not in request_ids]
        if len(kept) != len(doc["items"]):
            doc["items"] = kept
            self._write_queue_locked(owner, doc)

    def _forget_held_locked(self, owner: object, turn: dict) -> None:
        """A replayed turn: its lines may still be in the queue after a crash. They are recorded; drop them."""
        if owner is None:
            return
        try:
            ids = [l["request_id"] for l in turn.get("lines") or []]
            doc = self._queue_doc_locked(owner)
            kept = [i for i in doc["items"] if i["request_id"] not in ids and turn_id_for(i["request_id"]) != turn["turn_id"]]
            if len(kept) != len(doc["items"]):
                doc["items"] = kept
                self._write_queue_locked(owner, doc)
        except (OSError, HistoryRefused):
            pass

    def _queue_path(self, owner: object) -> Path:
        return self.root / "queue" / f"{_owner_key(owner)}.json"

    # ---- internals -----------------------------------------------------------------------------------------------

    @contextmanager
    def _locked(self):
        with self._thread_lock:
            fsio.ensure_dir(self.root)
            fd = os.open(self.root / ".lock", os.O_RDWR | os.O_CREAT, fsio.FILE_MODE)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                if self._needs_recovery:
                    self._recover_locked()
                yield
            finally:
                os.close(fd)

    def _ensure_conversation(self, cid: str, title: str, *, private: bool, read_only: bool = False,
                             created_at: str | None = None, uat: bool = False) -> dict:
        path = self._conversation_path(cid)
        existing = fsio.read_doc(path)
        if existing is not None:
            return existing
        doc = {"schema": "minimoi.cos.conversation/1", "conversation_id": cid, "title": title, "private": private,
               "created_at": created_at or self._clock(), "read_only": read_only, "data_scope": "personal",
               "environment": self.environment}
        if uat:
            doc["uat"] = True                       # absent on every ordinary conversation
        if contracts.errors("conversation", "conversation", doc):
            raise HistoryRefused("payload_invalid")
        fsio.write_doc(path, doc)
        if fsio.read_doc(path) != doc:
            raise OSError("conversation read-back mismatch")
        return doc

    def _turn_locked(self, conversation_id: str, turn_id: str) -> dict:
        if not _CONVERSATION_ID.match(conversation_id or ""):
            raise HistoryRefused("conversation_not_found")
        current = _fold(fsio.read_stream(self._turns_path(conversation_id))).get(turn_id)
        if current is None:
            raise HistoryRefused("turn_not_found")
        return current

    def _find_locked(self, turn_id: str) -> dict | None:
        for path in (self.root / "turns").glob("*.jsonl"):
            found = _fold(fsio.read_stream(path)).get(turn_id)
            if found is not None:
                return found
        return None

    def _append_turn_locked(self, turn: dict) -> dict:
        if contracts.errors("conversation", "turn", turn):
            raise HistoryRefused("payload_invalid")
        self._append_verified(self._turns_path(turn["conversation_id"]), turn)
        return turn

    def _append_verified(self, path: Path, row: dict) -> None:
        fsio.append_line(path, row)
        rows = fsio.read_stream(path)
        if not rows or digest(rows[-1]) != digest(row):
            self._needs_recovery = True
            raise OSError("history read-back mismatch")

    def _conversation_path(self, cid: str) -> Path:
        return self.root / "conversations" / f"{cid}.json"

    def _turns_path(self, cid: str) -> Path:
        return self.root / "turns" / f"{cid}.jsonl"

    def _notes_path(self, cid: str) -> Path:
        return self.root / "notes" / f"{cid}.jsonl"

    def _selection_path(self, owner: object, device: str | None) -> Path:
        return self.root / "selection" / f"{_owner_key(owner)}.{_device(device)}.json"


# Failures after which nothing reached the partner's runtime: the owner may send the same lines again. After any other
# failure the runtime may have acted, so the outcome is unknown and the platform never sends those lines again itself.
CONFIRMED_NOT_DELIVERED = frozenset({"provider_unavailable", "refused", "spend_refused", "operation_failed"})


def line_ids(turn: dict) -> list[str]:
    """The permanent ids of the lines this turn took, in order. One for an ordinary turn."""
    if turn.get("lines"):
        return [line["request_id"] for line in turn["lines"]]
    try:
        return [str(UUID(turn["turn_id"][2:]))]
    except ValueError:
        return [turn["turn_id"]]


_REMEMBERED = 500


def _queue_doc(doc) -> dict:
    doc = dict(doc or {})
    return {"items": list(doc.get("items") or []), "paused": dict(doc.get("paused") or {}),
            "released": dict(doc.get("released") or {}),
            # Request ids the owner took back or dropped, and ids of commands the platform carried out. Neither may
            # ever be held or run again under the same id, whatever a stale page sends. The newest _REMEMBERED each.
            "withdrawn": list(doc.get("withdrawn") or [])[-_REMEMBERED:],
            "done": list(doc.get("done") or [])[-_REMEMBERED:]}


def _pause_for(turn: dict, at: str) -> dict:
    return {"reason": "failed" if turn.get("failure_code") in CONFIRMED_NOT_DELIVERED else "unknown", "held": False,
            "lines": line_ids(turn), "turn_id": turn["turn_id"], "failure_code": turn.get("failure_code"), "at": at}


def _files_words(names: list) -> str:
    return " ".join(f"[attached: {name}]" for name in names) or "[attachment]"


def _line_holder(turns: dict[str, dict], turn_id: str) -> tuple[dict, dict] | None:
    """(turn, line) when a held line whose own turn id would be ``turn_id`` was answered inside another turn."""
    for turn in turns.values():
        for line in (turn.get("lines") or [])[1:]:
            if turn_id_for(line["request_id"]) == turn_id:
                return turn, line
    return None


def _owner_key(owner: object) -> str:
    if owner is None or str(owner) == "":
        raise HistoryRefused("identity_required")
    return hashlib.sha256(str(owner).encode("utf-8")).hexdigest()[:16]


def _device(device: str | None) -> str:
    return device if isinstance(device, str) and _DEVICE.match(device) else "default"


def _legacy_turn_id(row: dict) -> str:
    raw = str(row.get("turn_id") or "")
    try:
        return "t-" + UUID(raw).hex
    except ValueError:
        return "t-" + hashlib.sha256(json.dumps(row, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:32]


def _is_timestamp(value: object) -> bool:
    return isinstance(value, str) and not contracts.errors("common", "timestamp", value)


def _instant(value: str) -> datetime:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        return datetime.min.replace(tzinfo=timezone.utc)


def from_environ(environ: Mapping[str, str]) -> History | None:
    """The history is on only when the conversations folder exists and COS_STORE_ENVIRONMENT names this environment,
    the same switch that turns the CoS store on. Otherwise nothing changes and the recall log is written as before."""
    folder = environ.get("COS_CONVERSATIONS_DIR") or ""
    environment = (environ.get("COS_STORE_ENVIRONMENT") or "").strip()
    if not folder or not os.path.isabs(folder) or not os.path.isdir(folder):
        return None
    if environment not in ("dev", "staging", "prod"):
        return None
    return History(folder, environment)
