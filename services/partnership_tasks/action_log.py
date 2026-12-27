"""The Action Log: one list of actions and notes between the owner and any agent (specs/action-log.md).

It lives in the task service because no partner's container owns that service: the list must stay available when
Chief of Staff's or Master Craftsman's runtime is off. Its files sit in a folder of their own (``root``), which only
this service may mount. Nothing else reads them; every reader and writer comes through ``execute``.

Storage, files first:

    <root>/journal.jsonl          the record. One line per committed operation, appended and fsynced. A line holds
                                  the operation's receipt, its history entry, and any comment or reminder change, so
                                  an edit, its receipt and its reminder are committed together or not at all.
    <root>/actions/<id>.json      one flat record per action or note: the journal folded. Written after the line.
    <root>/reminders/<id>.json    one flat record per reminder. It holds ids and a date, never a title.
    <root>/moved/<list>/<id>.json the original of a row moved in from an older list, kept whole. Never served.

A due date is a calendar day, not an instant. ``due_timezone`` says in which place's calendar it falls.

The journal is the truth. The per-record files are rebuilt from it whenever they are behind (a crash between the
line and the file), so they are safe to load into a database later: one record per file, flat named fields, other
things by id, lists of agent ids, times in UTC ISO form, ``schema_version`` on every record.

Guarantees:
- Who is calling comes from the caller's seat binding, never from the request. The owner is ``owner``.
- Every id is made here, at random, once. The ids an operation made are stored with it in the same journal line, so
  a retry of that operation returns the first result and writes nothing. The same operation id with different
  content is refused. An id holds nothing of a title or of who made it.
- An agent sees an action only if it is in ``visible_to``. For everything else it gets the answer it would get for
  an action that does not exist: on read, list, search, counts, comments, history and reminders.
- Only the owner changes who can see, who is accountable, who can work and who can close.
- Naming an agent on an action sends no work and grants nothing outside this list.

Refuses: a caller without the ``action_log`` permission on its binding; another environment; a stale revision; a
change by an agent that is not a worker; a close by an agent that is not a closer.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import uuid
from datetime import date, datetime, time, timezone
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from core import durable_files as files

SCHEMA_VERSION = 1
OWNER = "owner"
PLATFORM = "platform"                                         # the deliverer of reminders: sees ids and dates only
REMINDER_HOUR = time(9, 0)                                    # a reminder comes back at this hour of its day
AGENT_ID = re.compile(r"^[a-z][a-z0-9-]{1,40}$")              # the seat registry's own form (contracts/partnership/v1)
ACTION_ID = re.compile(r"^(act-[0-9a-f]{32}|IF-[A-Za-z0-9_-]{1,64})$")   # IF-: a row moved from CoS's list keeps its id
OPERATION_ID = re.compile(r"^[A-Za-z0-9_.:-]{8,128}$")
THREAD_REF = re.compile(r"^[Tt]-[0-9a-fA-F]{8}$")
SOURCE_REF = re.compile(r"^[A-Za-z0-9_.:@/-]{1,200}$")
KINDS = ("action", "follow-up", "decision", "research", "briefing", "risk")
OPEN_STATUSES = ("open", "doing", "waiting")
OUTCOMES = ("done", "cancelled")
LISTS = ("visible_to", "accountable", "workers", "closers")
TITLE_MAX, TEXT_MAX, PAGE = 200, 4000, 100
_NAMESPACE = uuid.UUID("6f0a4c1e-5b0e-4d55-9a53-2f8f6f1d7c10")     # for the private operation key only

READS = {"list": {"view", "agent", "type", "open_only", "query", "offset"}, "get": {"id"},
         "reminders_due": {"on"}, "reminders_waiting": set()}
WRITES = {
    "open": {"type", "kind", "title", "detail", "priority", "status", "due", "next_move", "party", "accountable",
             "thread_ref", "source_ref", "about_id"},
    "update": {"id", "revision", "title", "kind", "priority", "status", "due", "next_move"},
    "comment": {"id", "revision", "text"},
    "close": {"id", "revision", "outcome", "note"},
    "reopen": {"id", "revision"},
    "share": {"id", "revision", *LISTS},
    "pick": {"id", "revision", "picked"},
    "reminder_sending": {"reminder_id", "due"},
    "reminder_sent": {"reminder_id", "due"},
    "reminder_cleared": {"reminder_id", "notice"},
}
# What a seat with ``deliver`` may call, and nobody else: a party cannot mark a reminder sent.
DELIVERY = ("reminders_waiting", "reminder_sending", "reminder_sent", "reminder_cleared")
REQUIRED = {"open": {"title"}, "update": {"id", "revision"}, "comment": {"id", "revision", "text"},
            "close": {"id", "revision"}, "reopen": {"id", "revision"}, "share": {"id", "revision"},
            "pick": {"id", "revision", "picked"}, "reminder_sending": {"reminder_id", "due"},
            "reminder_sent": {"reminder_id", "due"}, "reminder_cleared": {"reminder_id", "notice"}, "get": {"id"}}


class Refused(Exception):
    """A definite refusal: ``code`` is the answer, ``status`` its HTTP status. Nothing was written."""

    def __init__(self, code: str, status: int = 400):
        super().__init__(code)
        self.code, self.status = code, status


class Damaged(Exception):
    """The journal could not be read as written. The list is unavailable until someone looks; never a guess."""


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _operation_key(actor: str, operation_id: str) -> str:
    """The private key a retry is recognised by. Never an id of a record, never shown to a caller."""
    return "op-" + uuid.uuid5(_NAMESPACE, actor + "\x1f" + operation_id).hex


def _new(prefix: str) -> str:
    """A record's id: a type prefix and randomness. Made once, stored with the operation that made it.

    Form unchanged: the prefix plus 32 lowercase hex from core.platform_ids.make.
    The maker remembers nothing; a retry that must return the same id is this
    room's job, via the operation key.
    """
    from core.platform_ids import make
    return make(prefix)


def _text(value, limit, code):
    if not isinstance(value, str) or not value.strip() or len(value) > limit or "\x00" in value:
        raise Refused(code)
    return value.strip()


def _agents(value, code):
    if (not isinstance(value, list) or not value or len(value) > 20 or len(set(value)) != len(value)
            or not all(isinstance(a, str) and AGENT_ID.fullmatch(a) for a in value)):
        raise Refused(code)
    return list(value)


class ActionLog:
    """The store. One instance per process; safe with other processes on the same folder (one lock, one journal)."""

    def __init__(self, root: Path | str, *, environment: str, installation: str, clock, due_timezone: str = "UTC"):
        self.root, self.environment, self.installation, self._clock = Path(root), environment, installation, clock
        try:
            ZoneInfo(due_timezone)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("due_timezone must be an IANA timezone name") from exc
        self.due_timezone = due_timezone
        if not AGENT_ID.fullmatch(installation):
            raise ValueError("installation id must be a short lowercase name")
        if not self.root.is_dir():
            raise ValueError("the Action Log folder does not exist; provision it first")
        self._offset = 0
        self._actions: dict[str, dict] = {}
        self._comments: dict[str, list] = {}
        self._history: dict[str, list] = {}
        self._reminders: dict[str, dict] = {}
        self._reminder_by_action: dict[str, dict] = {}
        self._operations: dict[str, dict] = {}

    # ── the journal ───────────────────────────────────────────────────────────────────────────────────────────
    @property
    def _journal(self) -> Path:
        return self.root / "journal.jsonl"

    def _locked(self, exclusive: bool):
        log = self

        class _Lock:
            def __enter__(self):
                self.fd = os.open(log.root / ".lock", os.O_RDWR | os.O_CREAT, 0o600)
                fcntl.flock(self.fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
                log._catch_up(repair=exclusive)

            def __exit__(self, *exc):
                fcntl.flock(self.fd, fcntl.LOCK_UN)
                os.close(self.fd)
        return _Lock()

    def _catch_up(self, *, repair: bool) -> None:
        """Fold every journal line this process has not seen. Called under the lock."""
        try:
            size = self._journal.stat().st_size
        except FileNotFoundError:
            size = 0
        if size < self._offset:                      # replaced or cut short: start again from the top
            self._offset = 0
            for store in (self._actions, self._comments, self._history, self._reminders, self._reminder_by_action,
                          self._operations):
                store.clear()
        if size == self._offset:
            return
        with open(self._journal, "rb") as handle:
            handle.seek(self._offset)
            data = handle.read()
        end = data.rfind(b"\n") + 1                  # a torn last line is not a record
        for raw in data[:end].splitlines():
            try:
                line = json.loads(raw)
                self._fold(line)
            except (ValueError, KeyError, TypeError) as exc:
                raise Damaged("action log journal line unreadable") from exc
            if repair:
                self._write_files(line)
        self._offset += end

    def _fold(self, line: dict) -> None:
        if line["schema_version"] != SCHEMA_VERSION:
            raise ValueError("unknown journal version")
        action = line.get("action")
        if action is not None:
            self._actions[action["id"]] = action
        for entry in line["entries"]:
            kind = entry["record"]
            if kind == "history":
                self._history.setdefault(entry["action_id"], []).append(entry)
            elif kind == "comment":
                self._comments.setdefault(entry["action_id"], []).append(entry)
            elif kind == "reminder":
                self._reminders[entry["id"]] = entry
                self._reminder_by_action[entry["action_id"]] = entry
            elif kind == "receipt":
                self._operations[entry["operation_key"]] = entry
            else:
                raise ValueError("unknown record kind")

    def _write_files(self, line: dict) -> None:
        """The per-record files, from a committed line. Idempotent: writing the same record twice changes nothing."""
        action = line.get("action")
        if action is not None:
            path = self.root / "actions" / (action["id"] + ".json")
            if files.read_doc(path) != action:
                files.write_doc(path, action)
        for entry in line["entries"]:
            if entry["record"] == "reminder":
                path = self.root / "reminders" / (entry["id"] + ".json")
                if files.read_doc(path) != entry:
                    files.write_doc(path, entry)

    def _commit(self, action: dict | None, entries: list) -> None:
        line = {"schema_version": SCHEMA_VERSION, "action": action, "entries": entries}
        files.append_line(self._journal, line)                       # the commit point
        self._fold(line)
        self._offset = self._journal.stat().st_size
        self._write_files(line)

    # ── rows moved in from an older list ──────────────────────────────────────────────────────────────────────
    def move_in(self, bundle: dict) -> dict:
        """One row from an older list, with its comments, history, receipts and reminders, in one journal line.

        Not reachable through the door: only the move tool calls it (``action_log_move``). The row keeps the ids it
        has. What the new record has no field for is kept whole in ``moved/<list>/<id>.json`` inside this folder, and
        the line records that file's digest. Running the move again changes nothing: a row already moved from the
        same source is skipped, and one whose source changed since is reported and left as it is.
        """
        action, entries, source = bundle["action"], bundle["entries"], bundle["source"]
        digest, origin = _digest(source), action.get("moved_from")
        if not isinstance(origin, str) or not AGENT_ID.fullmatch(origin.replace(".", "-").replace("_", "-")):
            raise ValueError("a moved row names the list it came from")
        key = "op-" + uuid.uuid5(_NAMESPACE, "moved\x1f" + origin + "\x1f" + action["id"]).hex
        archive = self.root / "moved" / origin / (action["id"] + ".json")
        with self._locked(exclusive=True):
            first = self._operations.get(key)
            if first is not None:
                if first["request_digest"] != digest:
                    return {"id": action["id"], "result": "changed_since_move"}
                if files.read_doc(archive) != source:                # a crash between the line and nothing else
                    files.write_doc(archive, source)
                return {"id": action["id"], "result": "already_moved", "receipt_id": first["id"]}
            if not ACTION_ID.fullmatch(action["id"]) or action["id"] in self._actions:
                raise ValueError("a moved row needs an id of its own")
            if action["environment"] != self.environment or action["installation"] != self.installation:
                raise ValueError("a moved row belongs to this installation and environment")
            if OWNER not in action["visible_to"] or OWNER not in action["closers"] \
                    or action["next_move"] not in action["visible_to"] \
                    or any(not set(action[name]) <= set(action["visible_to"]) for name in LISTS):
                raise ValueError("a moved row keeps the rule: whoever acts on it can see it")
            seen = set()
            for entry in entries:
                known = {"reminder": self._reminders, "receipt": {r["id"] for r in self._operations.values()},
                         "history": {h["id"] for hs in self._history.values() for h in hs},
                         "comment": {c["id"] for cs in self._comments.values() for c in cs}}[entry["record"]]
                if entry["action_id"] != action["id"] or entry["id"] in known:
                    raise ValueError("a moved entry belongs to its row and has an id nothing else has")
                if entry["record"] != "reminder":                    # one reminder id may appear once per state
                    if entry["id"] in seen:
                        raise ValueError("a moved entry has an id nothing else has")
                    seen.add(entry["id"])
                if entry["record"] == "receipt" and entry["operation_key"] in self._operations:
                    raise ValueError("a moved receipt is already known")
            files.write_doc(archive, source)                         # before the line: harmless if the line never lands
            now = self._clock()
            receipt = {"record": "receipt", "schema_version": SCHEMA_VERSION, "id": _new("rcp-"),
                       "operation_key": key, "request_digest": digest, "action_id": action["id"],
                       "revision": action["revision"], "operation": "move", "actor": "platform", "at": now}
            history = {"record": "history", "schema_version": SCHEMA_VERSION, "id": _new("his-"),
                       "action_id": action["id"], "revision": action["revision"], "operation": "move",
                       "actor": "platform", "at": now, "receipt_id": receipt["id"],
                       "changes": {"moved": {"from": origin, "to": digest}}}
            self._commit(action, [*entries, history, receipt])
            return {"id": action["id"], "result": "moved", "receipt_id": receipt["id"]}

    # ── who may do what ───────────────────────────────────────────────────────────────────────────────────────
    @staticmethod
    def _sees(actor: str, action: dict) -> bool:
        return actor == OWNER or actor in action["visible_to"]

    def _visible(self, actor: str, action_id) -> dict:
        action = self._actions.get(action_id) if isinstance(action_id, str) else None
        if action is None or not self._sees(actor, action):
            raise Refused("not_found", 404)          # "not yours" and "not there" are one answer
        return action

    # ── reads ─────────────────────────────────────────────────────────────────────────────────────────────────
    def read(self, actor: str, operation: str, args: dict) -> dict:
        with self._locked(exclusive=False):
            if operation == "get":
                action = self._visible(actor, args["id"])
                return {"action": action, "comments": self._comments.get(action["id"], []),
                        "history": self._history.get(action["id"], []),
                        "reminder": self._reminder_of(action["id"])}
            if operation == "reminders_due":
                return self._reminders_due(actor, args)
            if operation == "reminders_waiting":
                return self._reminders_waiting(actor)
            return self._list(actor, args)

    def _reminder_of(self, action_id: str):
        reminder = self._reminder_by_action.get(action_id)
        return reminder if reminder and reminder["state"] != "cancelled" else None

    def _list(self, actor: str, args: dict) -> dict:
        view = args.get("view", "all")
        agent, kind, query = args.get("agent"), args.get("type"), args.get("query")
        offset, open_only = args.get("offset", 0), args.get("open_only", True)
        if (view not in ("all", "daily") or (agent is not None and not (agent == OWNER or AGENT_ID.fullmatch(str(agent))))
                or kind not in (None, "action", "note") or not isinstance(open_only, bool)
                or isinstance(offset, bool) or not isinstance(offset, int) or offset < 0
                or (query is not None and (not isinstance(query, str) or len(query) > 200))):
            raise Refused("arguments_invalid")
        rows = [a for a in self._actions.values() if self._sees(actor, a)]     # nothing below sees a hidden row
        agents = sorted({a["party"] for a in rows})        # for a "by agent" filter: only from rows the caller sees
        if open_only:
            rows = [a for a in rows if a["status"] in OPEN_STATUSES]
        if kind:
            rows = [a for a in rows if a["type"] == kind]
        if agent:
            rows = [a for a in rows if agent in a["visible_to"] and (agent in a["accountable"] or agent in a["workers"]
                                                                     or agent in (a["made_by"], a["party"]))]
        if view == "daily":                          # what needs this caller, and what the owner picked for his day
            rows = [a for a in rows if a["next_move"] == actor or actor in a["accountable"]
                    or (actor == OWNER and a["owner_picked"])]
        if query and query.strip():
            words = query.lower().split()
            rows = [a for a in rows if all(w in a["title"].lower() for w in words)]
        rows.sort(key=lambda a: (a["status"] not in OPEN_STATUSES, a["priority"], a["due"] or "9999", a["created_at"]))
        counts = {}
        for a in rows:
            counts[a["status"]] = counts.get(a["status"], 0) + 1
        page = rows[offset:offset + PAGE]
        return {"items": page, "total": len(rows), "counts": counts, "agents": agents,
                "next_offset": offset + PAGE if offset + PAGE < len(rows) else None}

    def _reminders_due(self, actor: str, args: dict) -> dict:
        """Pending reminders due on or before a day, for the caller's own visible actions. Ids and dates only: the
        deliverer looks the title up with ``get``, as a party allowed to see it."""
        on = args.get("on")
        try:
            date.fromisoformat(on)
        except (TypeError, ValueError):
            raise Refused("arguments_invalid") from None
        due = [r for r in self._reminders.values() if r["state"] == "pending" and r["due"] <= on
               and r["action_id"] in self._actions and self._sees(actor, self._actions[r["action_id"]])]
        return {"reminders": sorted(due, key=lambda r: (r["due"], r["id"]))}

    def _holds(self, r: dict) -> bool:
        """Whether the notice recorded on this reminder is still the right one: its action is open, this is the
        action's reminder, and the notice is for the day the reminder is now for."""
        action = self._actions.get(r["action_id"])
        return (action is not None and action["status"] in OPEN_STATUSES and r["state"] in ("pending", "sent")
                and self._reminder_by_action.get(r["action_id"]) is r and r["notice"] == r["due"])

    def _hour_come(self, r: dict) -> bool:
        return datetime.combine(date.fromisoformat(r["due"]), REMINDER_HOUR,
                                ZoneInfo(r["due_timezone"])) <= datetime.fromisoformat(self._clock())

    def _sendable(self, r: dict) -> bool:
        action = self._actions.get(r["action_id"])
        return (r["state"] == "pending" and action is not None and action["status"] in OPEN_STATUSES
                and self._reminder_by_action.get(r["action_id"]) is r and self._hour_come(r))

    def _reminders_waiting(self, actor: str) -> dict:
        """For the deliverer only. ``clear``: reminders that carry a notice that no longer holds (the action closed
        or its date moved), with the day that notice was for. ``send``: pending reminders whose hour has come, on
        actions still open, that carry no such notice. Ids and dates only: a notice never carries a title."""
        if actor != PLATFORM:
            raise Refused("not_found", 404)
        send, clear = [], []
        for r in sorted(self._reminders.values(), key=lambda r: (r["due"], r["id"])):
            if r["notice"] is not None and not self._holds(r):
                clear.append({"id": r["id"], "notice": r["notice"], "updated_at": r["updated_at"]})
            elif self._sendable(r):
                send.append({"id": r["id"], "due": r["due"], "updated_at": r["updated_at"]})
        return {"send": send, "clear": clear}

    # ── writes ────────────────────────────────────────────────────────────────────────────────────────────────
    def write(self, actor: str, operation: str, args: dict, operation_id: str) -> dict:
        if not isinstance(operation_id, str) or not OPERATION_ID.fullmatch(operation_id):
            raise Refused("operation_id_invalid")
        key = _operation_key(actor, operation_id)
        # ``thread_ref`` is where the request came from, set by the portal, not part of what was asked: a retry made
        # after the conversation got its thread is still the same request.
        request_digest = _digest({"operation": operation, "arguments": {k: v for k, v in args.items() if k != "thread_ref"}})
        with self._locked(exclusive=True):
            first = self._operations.get(key)
            if first is not None:
                if first["request_digest"] != request_digest:
                    raise Refused("operation_id_reused", 409)
                action = self._actions.get(first["action_id"])
                if action is None or not (actor == PLATFORM or self._sees(actor, action)):
                    raise Refused("not_found", 404)
                return {"action": action, "receipt_id": first["id"], "replayed": True}
            now = self._clock()
            action, entries, changes = getattr(self, "_" + operation)(actor, args, key, now)
            revision = action["revision"]
            receipt = {"record": "receipt", "schema_version": SCHEMA_VERSION, "id": _new("rcp-"),
                       "operation_key": key, "request_digest": request_digest, "action_id": action["id"],
                       "revision": revision, "operation": operation, "actor": actor, "at": now}
            history = {"record": "history", "schema_version": SCHEMA_VERSION, "id": _new("his-"),
                       "action_id": action["id"], "revision": revision, "operation": operation, "actor": actor,
                       "at": now, "changes": changes, "receipt_id": receipt["id"]}
            entries = [history, *entries, *self._reminder_change(action, key, now), receipt]
            self._commit(action, entries)
            return {"action": action, "receipt_id": receipt["id"], "replayed": False}

    def _reminder_change(self, action: dict, key: str, now: str) -> list:
        """One reminder per action, with a stable id. Pending while the action is open and dated; cancelled when
        it closes or loses its date. A changed date is the same reminder, pending again."""
        current = self._reminder_by_action.get(action["id"])
        wanted = action["due"] if action["status"] in OPEN_STATUSES else None
        if wanted is None:
            if current is None or current["state"] == "cancelled":
                return []
            return [dict(current, state="cancelled", updated_at=now)]
        if current is not None and current["due"] == wanted and current["state"] != "cancelled":
            return []
        return [{"record": "reminder", "schema_version": SCHEMA_VERSION,
                 "id": current["id"] if current else _new("rem-"), "action_id": action["id"],
                 "due": wanted, "due_timezone": action["due_timezone"], "state": "pending",
                 "notice": (current or {}).get("notice"),
                 "created_at": (current or {}).get("created_at", now), "updated_at": now}]

    def _current(self, actor: str, args: dict) -> dict:
        action = self._visible(actor, args["id"])
        revision = args["revision"]
        if isinstance(revision, bool) or not isinstance(revision, int):
            raise Refused("arguments_invalid")
        if revision != action["revision"]:
            raise Refused("revision_conflict", 409)
        return action

    def _next(self, action: dict, now: str, **changed) -> tuple:
        after = dict(action, **changed, revision=action["revision"] + 1, updated_at=now)
        changes = {k: {"from": action[k], "to": after[k]} for k in changed if action[k] != after[k]}
        return after, changes

    def _fields(self, args: dict, *, visible: list, base: dict | None = None) -> dict:
        """The plain fields a worker may set, checked. ``visible`` bounds who can have the next move."""
        out = {}
        if "title" in args:
            out["title"] = _text(args["title"], TITLE_MAX, "title_invalid")
        if "kind" in args:
            if args["kind"] not in KINDS:
                raise Refused("kind_invalid")
            out["kind"] = args["kind"]
        if "priority" in args:
            if args["priority"] not in (1, 2, 3) or isinstance(args["priority"], bool):
                raise Refused("priority_invalid")
            out["priority"] = args["priority"]
        if "status" in args:
            if args["status"] not in OPEN_STATUSES:
                raise Refused("use_close_to_finish")
            out["status"] = args["status"]
        if "due" in args:
            if args["due"] is not None:
                try:
                    date.fromisoformat(args["due"])
                except (TypeError, ValueError):
                    raise Refused("due_invalid") from None
                if len(args["due"]) != 10:
                    raise Refused("due_invalid")
            out["due"] = args["due"]
            out["due_timezone"] = self.due_timezone if args["due"] is not None else None
        if "next_move" in args:
            if args["next_move"] not in visible:
                raise Refused("next_move_cannot_see_it")
            out["next_move"] = args["next_move"]
        return out

    def _open(self, actor, args, key, now):
        kind_of = args.get("type", "action")
        if kind_of not in ("action", "note"):
            raise Refused("type_invalid")
        if actor == OWNER:
            party = args.get("party")
            if not isinstance(party, str) or not AGENT_ID.fullmatch(party) or party == OWNER:
                raise Refused("party_required")        # the owner says which agent it is with
        else:
            if "party" in args or "accountable" in args:
                raise Refused("only_the_owner_shares", 403)
            party = actor
        by_owner = args.get("accountable") == OWNER
        if "accountable" in args and not by_owner:
            raise Refused("arguments_invalid")
        visible = [OWNER, party]
        accountable = [OWNER] if by_owner else [party]
        for name in ("thread_ref", "source_ref"):
            pattern = THREAD_REF if name == "thread_ref" else SOURCE_REF
            if args.get(name) is not None and not (isinstance(args[name], str) and pattern.fullmatch(args[name])):
                raise Refused(name + "_invalid")
        about = args.get("about_id")
        if about is not None:                          # a note about an action the caller can see; the link grants nothing
            if kind_of != "note":
                raise Refused("about_is_for_notes")
            self._visible(actor, about)
        fields = self._fields(args, visible=visible)
        action = {
            "schema_version": SCHEMA_VERSION, "id": _new("act-"), "installation": self.installation,
            "environment": self.environment, "type": kind_of,
            "kind": None if kind_of == "note" else fields.get("kind", "action"),
            "title": fields["title"], "status": fields.get("status", "open"), "priority": fields.get("priority", 2),
            "due": fields.get("due"), "due_timezone": fields.get("due_timezone"),
            "next_move": fields.get("next_move", accountable[0]), "about_id": about,
            "made_by": actor, "party": party, "visible_to": visible, "accountable": accountable,
            "workers": list(accountable), "closers": list(dict.fromkeys([OWNER, *accountable])),
            "owner_picked": False, "thread_ref": args.get("thread_ref"), "source_ref": args.get("source_ref"),
            "revision": 1, "created_at": now, "updated_at": now, "closed_at": None, "outcome": None,
            "moved_from": None,
        }
        entries = []
        if "detail" in args:
            entries.append(self._comment_entry(action["id"], key, actor, _text(args["detail"], TEXT_MAX, "detail_invalid"), now))
        return action, entries, {"opened": {"from": None, "to": action["title"]}}

    @staticmethod
    def _comment_entry(action_id, key, actor, text, now):
        return {"record": "comment", "schema_version": SCHEMA_VERSION, "id": _new("cmt-"),
                "action_id": action_id, "author": actor, "at": now, "text": text}

    def _update(self, actor, args, key, now):
        action = self._current(actor, args)
        if actor != OWNER and actor not in action["workers"]:
            raise Refused("not_a_worker", 403)
        if action["status"] not in OPEN_STATUSES:
            raise Refused("closed")
        fields = self._fields(args, visible=action["visible_to"])
        if action["type"] == "note" and "kind" in fields:
            raise Refused("kind_invalid")
        if not fields:
            raise Refused("nothing_to_change")
        after, changes = self._next(action, now, **fields)
        return after, [], changes

    def _comment(self, actor, args, key, now):
        action = self._current(actor, args)
        text = _text(args["text"], TEXT_MAX, "text_invalid")
        after, _ = self._next(action, now)
        return after, [self._comment_entry(action["id"], key, actor, text, now)], {"commented": {"from": None, "to": True}}

    def _close(self, actor, args, key, now):
        action = self._current(actor, args)
        if actor != OWNER and actor not in action["closers"]:
            raise Refused("not_a_closer", 403)
        if action["status"] not in OPEN_STATUSES:
            raise Refused("closed")
        outcome = args.get("outcome", "done")
        if outcome not in OUTCOMES:
            raise Refused("outcome_invalid")
        after, changes = self._next(action, now, status=outcome, outcome=outcome, closed_at=now)
        entries = []
        if "note" in args:
            entries.append(self._comment_entry(action["id"], key, actor, _text(args["note"], TEXT_MAX, "note_invalid"), now))
        return after, entries, changes

    def _reopen(self, actor, args, key, now):
        action = self._current(actor, args)
        if actor != OWNER:
            raise Refused("only_the_owner_reopens", 403)
        if action["status"] in OPEN_STATUSES:
            raise Refused("already_open")
        after, changes = self._next(action, now, status="open", outcome=None, closed_at=None)
        return after, [], changes

    def _share(self, actor, args, key, now):
        action = self._current(actor, args)
        if actor != OWNER:
            raise Refused("only_the_owner_shares", 403)
        new = {name: _agents(args[name], name + "_invalid") for name in LISTS if name in args}
        if not new:
            raise Refused("nothing_to_change")
        merged = {name: new.get(name, action[name]) for name in LISTS}
        if OWNER not in merged["visible_to"] or OWNER not in merged["closers"]:
            raise Refused("the_owner_stays")
        for name in ("accountable", "workers", "closers"):
            if not set(merged[name]) <= set(merged["visible_to"]):
                raise Refused("must_be_able_to_see_it")
        extra = {}
        if action["next_move"] not in merged["visible_to"]:
            extra["next_move"] = merged["accountable"][0]
        after, changes = self._next(action, now, **new, **extra)
        return after, [], changes

    def _pick(self, actor, args, key, now):
        action = self._current(actor, args)
        if actor != OWNER:
            raise Refused("only_the_owner_picks", 403)
        if not isinstance(args["picked"], bool):
            raise Refused("arguments_invalid")
        after, changes = self._next(action, now, owner_picked=args["picked"])
        return after, [], changes

    def _delivery(self, actor, args):
        """The reminder and its action for a deliverer's mark, or not_found. Only the deliverer marks."""
        reminder = self._reminders.get(args["reminder_id"]) if isinstance(args["reminder_id"], str) else None
        action = self._actions.get(reminder["action_id"]) if reminder else None
        if actor != PLATFORM or action is None:
            raise Refused("not_found", 404)
        return reminder, action

    def _reminder_sending(self, actor, args, key, now):
        """Written before the notice is raised, so a notice is never out without a record that says for which day.
        Refused unless the reminder is, at this moment, pending for exactly the day the deliverer was told."""
        reminder, action = self._delivery(actor, args)
        if not self._sendable(reminder) or reminder["due"] != args["due"]:
            raise Refused("reminder_changed", 409)
        if reminder["notice"] not in (None, reminder["due"]):
            raise Refused("notice_outstanding", 409)         # an older notice is still to be withdrawn first
        return action, [dict(reminder, notice=reminder["due"], updated_at=now)], {"notice": {"from": reminder["notice"], "to": reminder["due"]}}

    def _reminder_sent(self, actor, args, key, now):
        """After the notice was raised. Checked again under the lock: still pending, still open, still that day."""
        reminder, action = self._delivery(actor, args)
        if not self._sendable(reminder) or reminder["due"] != args["due"] or reminder["notice"] != args["due"]:
            raise Refused("reminder_changed", 409)
        sent = dict(reminder, state="sent", updated_at=now)
        return action, [sent], {"reminded": {"from": None, "to": reminder["due"]}}   # the action is not edited: no new revision

    def _reminder_cleared(self, actor, args, key, now):
        """The deliverer withdrew the notice for that day, which no longer held."""
        reminder, action = self._delivery(actor, args)
        if reminder["notice"] is None or reminder["notice"] != args["notice"] or self._holds(reminder):
            raise Refused("notice_still_holds", 409)
        return action, [dict(reminder, notice=None, updated_at=now)], {"notice": {"from": reminder["notice"], "to": None}}

def execute(svc, token, log: ActionLog, payload, *, vouched: bool = False):
    """One request from the HTTP door. Raises PermissionError (no permission), ValueError (malformed request),
    Refused (a coded refusal) or Damaged."""
    if not isinstance(payload, dict) or not {"operation", "arguments"} <= set(payload) \
            or set(payload) - {"operation", "arguments", "operation_id"}:
        raise ValueError("invalid action log request")
    operation, args = payload["operation"], payload["arguments"]
    if not isinstance(args, dict) or operation not in (*READS, *WRITES):
        raise ValueError("invalid action log operation")
    binding = svc.bindings.resolve(token, svc._clock())
    need = "read" if operation in READS else "write"
    if binding is not None and binding.origin == "platform":
        # The deliverer of reminders: a platform seat with ``deliver``. It may ask what is waiting and mark it; it
        # can read no action, no title and no list.
        if binding.environment != svc.environment or "deliver" not in binding.action_log or operation not in DELIVERY:
            raise PermissionError("action log unavailable to this caller")
        need = "deliver"
    if binding is None or binding.environment != svc.environment \
            or binding.origin not in ("owner_session", "agent", "platform") \
            or (not binding.is_owner and need not in binding.action_log):
        raise PermissionError("action log unavailable to this caller")
    actor = OWNER if binding.is_owner else PLATFORM if binding.origin == "platform" else binding.seat
    if actor == PLATFORM and binding.origin != "platform":
        raise PermissionError("the platform's name is not a seat")
    if actor == OWNER and not binding.is_owner:
        raise PermissionError("the owner's name is not a seat")
    allowed = READS[operation] if operation in READS else WRITES[operation]
    if "thread_ref" in args and not vouched:
        # ``vouched``: the portal signed this exact request (http_api). Only the portal knows which work thread a
        # conversation has, so nobody else can attach one, and nobody can attach a thread of their choosing.
        raise Refused("thread_ref_is_set_by_the_platform", 403)
    if set(args) - allowed or REQUIRED.get(operation, set()) - set(args):
        raise ValueError("invalid action log arguments")
    if operation in READS:
        if "operation_id" in payload:
            raise ValueError("a read has no operation id")
        return log.read(actor, operation, args)
    result = log.write(actor, operation, args, payload.get("operation_id"))
    if actor == PLATFORM:                              # the deliverer learns that it was recorded, nothing of the action
        return {"receipt_id": result["receipt_id"], "replayed": result["replayed"]}
    return result
