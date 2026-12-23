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
from uuid import UUID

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

    def begin(self, send: dict, *, before_admit=None, lines: list | None = None, owner: object = None) -> tuple[dict, bool]:
        """Save Robert's turn durably before anything else happens. Returns (turn, replayed).

        ``lines`` makes this one turn answer several held lines (the first is the turn's own request, the rest wait
        in ``owner``'s queue). Guarantees: every later line is checked against the queue under this lock, the turn
        keeps all of them, and they leave the queue with it. Refuses ``queue_item_missing`` when a later line is no
        longer waiting as given and ``already_sent`` when it was answered before; nothing is written then. A caller
        must not assume a line was taken unless the returned turn lists it."""
        if contracts.errors("conversation", "send", send):
            raise HistoryRefused("payload_invalid")
        cid, tid = send["conversation_id"], send["turn_id"]
        with self._locked():
            conversation = fsio.read_doc(self._conversation_path(cid))
            if conversation is None:
                raise HistoryRefused("conversation_not_found")
            if conversation["read_only"]:
                raise HistoryRefused("read_only")
            existing = self._find_locked(tid)
            if existing is not None:
                if existing["conversation_id"] != cid or existing["user_text"] != send["text"] or existing.get("context_ref") != send.get("context_ref"):
                    raise HistoryRefused("turn_id_reused")
                if lines and [l["request_id"] for l in existing.get("lines") or []] != [l["request_id"] for l in lines]:
                    raise HistoryRefused("turn_id_reused")
                return existing, True
            turns = _fold(fsio.read_stream(self._turns_path(cid)))
            # A line already answered inside another turn is that turn, replayed: the queue cleanup below may not
            # have reached disk before a crash, and the line must not get a second answer.
            holder = _line_holder(turns, tid)
            if holder is not None:
                if holder[1]["text"] != send["text"]:
                    raise HistoryRefused("turn_id_reused")
                return holder[0], True
            if not turns and conversation.get("title") in ("New conversation", "New chat") and send["text"].strip():
                conversation["title"] = " ".join(send["text"].split())[:120]
                fsio.write_doc(self._conversation_path(cid), conversation)
            now = self._clock()
            turn = {"schema": "minimoi.cos.turn/1", "conversation_id": cid, "turn_id": tid, "seq": len(turns) + 1,
                    "status": "pending", "user_text": send["text"], "reply_text": None, "created_at": now,
                    "durable_ack_at": now, "answered_at": None, "picture_revision": None,
                    "commitment_receipts": [], "failure_code": None}
            turn.update({k: send[k] for k in ("channel", "context_ref") if k in send})
            if before_admit:
                before_admit(self, cid, turns, tid)
            taken = []
            if lines:
                if turn_id_for(lines[0]["request_id"]) != tid:
                    raise HistoryRefused("request_mismatch")
                waiting = {i["request_id"]: i for i in (fsio.read_doc(self._queue_path(owner)) or {}).get("items", [])}
                for line in lines[1:]:
                    line_turn = turn_id_for(line["request_id"])
                    if line_turn in turns or _line_holder(turns, line_turn) is not None:
                        raise HistoryRefused("already_sent")
                    item = waiting.get(line["request_id"])
                    if (item is None or item["conversation_id"] != cid or item["text"] != line["text"]
                            or [f["file_id"] for f in item["attachments"]] != list(line.get("file_ids") or [])):
                        raise HistoryRefused("queue_item_missing")
                    taken.append(line["request_id"])
                turn["lines"] = [{"request_id": l["request_id"], "text": l["words"], "attachments": list(l.get("names") or [])}
                                 for l in lines]
            kept = self._append_turn_locked(turn)
            if taken:
                # After the turn is on disk, never before: a crash between the two leaves a line in both places, and
                # the holder check above settles that; the other order could lose his words.
                try:
                    path = self._queue_path(owner)
                    items = (fsio.read_doc(path) or {}).get("items", [])
                    fsio.write_doc(path, {"items": [i for i in items if i["request_id"] not in taken]})
                except OSError:
                    pass
            return kept, False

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
            return self._append_turn_locked(update)

    def turn(self, conversation_id: str, turn_id: str) -> dict | None:
        if not _CONVERSATION_ID.match(conversation_id or ""):
            return None
        return _fold(fsio.read_stream(self._turns_path(conversation_id))).get(turn_id)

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
                        self._append_turn_locked(dict(turn, status="failed", failure_code="interrupted"))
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
    # Robert may keep typing while CoS works. A message sent then waits here, saved, until his open page sends it
    # through the ordinary send path (with its own signed owner request) once the current turn is done. Nothing here
    # ever starts a turn: closing the page leaves the messages waiting, never sends them without him.

    def queue(self, owner: object, conversation_id: str | None = None) -> list[dict]:
        items = (fsio.read_doc(self._queue_path(owner)) or {}).get("items", [])
        return [i for i in items if conversation_id is None or i["conversation_id"] == conversation_id]

    def queue_add(self, owner: object, *, conversation_id: str, request_id: str, text: str,
                  attachments: list | None = None, plain: bool = False) -> tuple[str, list[dict]]:
        """("queued" | "replayed", this chat's waiting messages). Refuses with HistoryRefused, writing nothing.

        ``plain`` is the caller's ruling that this line is ordinary conversation, with no command of the platform's
        in it. Only plain lines may be answered together with others (``begin(lines=...)``); the page reads the flag
        to show which lines will go together. It grants nothing: the send path rules again when the line is sent."""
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
            path = self._queue_path(owner)
            items = (fsio.read_doc(path) or {}).get("items", [])
            same = next((i for i in items if i["request_id"] == request_id), None)
            if same is not None:
                if (same["conversation_id"], same["text"], same["attachments"]) != (conversation_id, text, files):
                    raise HistoryRefused("request_mismatch")
                return "replayed", [i for i in items if i["conversation_id"] == conversation_id]
            turns = _fold(fsio.read_stream(self._turns_path(conversation_id)))
            sent = turn_id_for(request_id)
            if sent in turns or _line_holder(turns, sent) is not None:
                raise HistoryRefused("already_sent")
            if len(items) >= QUEUE_MAX:
                raise HistoryRefused("queue_full")
            items.append({"request_id": request_id, "conversation_id": conversation_id, "text": text,
                          "attachments": files, "queued_at": _now(), "plain": plain is True})
            fsio.write_doc(path, {"items": items})
            return "queued", [i for i in items if i["conversation_id"] == conversation_id]

    def queue_remove(self, owner: object, request_id: str) -> bool:
        """Drop one waiting message: cancelled by Robert, or handed to the send path. True when it was waiting."""
        with self._locked():
            path = self._queue_path(owner)
            items = (fsio.read_doc(path) or {}).get("items", [])
            kept = [i for i in items if i["request_id"] != request_id]
            if len(kept) == len(items):
                return False
            fsio.write_doc(path, {"items": kept})
            return True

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
