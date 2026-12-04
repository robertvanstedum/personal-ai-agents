"""The pending-action files for one partner. Not a database table.

One file per conversation. A second approval of the same id does not send again.
The text hash is the exact text that was saved.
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

LONG = 800
TITLE_CHARS = 120
OUTLINE_LINES = 6
OUTLINE_CHARS = 400
STATES = ("pending", "approved", "running", "done", "dropped", "gone")
_SAFE = re.compile(r"[^A-Za-z0-9._-]")


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _bound(addressee, text: str) -> str:
    from .classify import bound_text
    return bound_text(addressee, text)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class Store:
    def __init__(self, root, *, partner: str):
        self.root = Path(root)
        self.partner = partner
        self._thread = threading.Lock()

    def _name(self, conversation: str) -> str:
        safe = _SAFE.sub("", conversation or "")
        if not safe or safe in (".", ".."):
            raise ValueError("conversation")
        return safe + ".json"

    @contextmanager
    def _lock(self):
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        handle = open(self.root / ".lock", "a+", encoding="utf-8")
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            with self._thread:
                yield
        finally:
            handle.close()

    def _path(self, conversation: str) -> Path:
        return self.root / self._name(conversation)

    def _load(self, conversation: str) -> dict:
        path = self._path(conversation)
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {"actions": {}}
        if not isinstance(doc, dict) or not isinstance(doc.get("actions"), dict):
            return {"actions": {}}
        return doc

    def _write(self, conversation: str, doc: dict) -> None:
        path = self._path(conversation)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)

    def save(self, *, conversation: str, owner: str, kind: str, text: str,
             addressee: str | None = None, source: str = "voice", request_id: str | None = None,
             wrapped: dict | None = None, preparing: bool = False) -> dict:
        """Create one action. The same request id returns the first action and does not create a second."""
        if kind not in ("send", "draft"):
            raise ValueError("kind")
        exact = text if isinstance(text, str) else ""
        with self._lock():
            doc = self._load(conversation)
            actions = doc["actions"]
            if request_id:
                for row in actions.values():
                    if row.get("request_id") == request_id:
                        return dict(row)
            action_id = "pa-" + secrets.token_hex(8)
            while action_id in actions:
                action_id = "pa-" + secrets.token_hex(8)
            row = {
                "id": action_id,
                "conversation": conversation,
                "partner": self.partner,
                "owner": owner,
                "kind": kind,
                "addressee": addressee,
                "text": exact,
                "text_hash": text_hash(_bound(addressee, exact)),
                "state": "pending",
                "source": source,
                "created": _now(),
                "request_id": request_id,
                "wrapped": wrapped,
                "preparing": preparing is True,
                "receipt": None,
            }
            actions[action_id] = row
            self._write(conversation, doc)
            return dict(row)

    def get(self, conversation: str, action_id: str) -> dict | None:
        with self._lock():
            row = self._load(conversation)["actions"].get(action_id)
            return dict(row) if isinstance(row, dict) else None

    def pending(self, conversation: str) -> list[dict]:
        with self._lock():
            rows = [dict(row) for row in self._load(conversation)["actions"].values()
                    if isinstance(row, dict) and row.get("state") == "pending"]
        rows.sort(key=lambda row: (row.get("created") or "", row["id"]))
        return rows

    def pending_count(self, conversation: str) -> int:
        return len(self.pending(conversation))

    def list_rows(self, conversation: str) -> list[dict]:
        with self._lock():
            rows = [dict(row) for row in self._load(conversation)["actions"].values() if isinstance(row, dict)]
        rows.sort(key=lambda row: (row.get("created") or "", row["id"]))
        return rows

    def _update(self, conversation: str, action_id: str, fn) -> dict | None:
        with self._lock():
            doc = self._load(conversation)
            row = doc["actions"].get(action_id)
            if not isinstance(row, dict):
                return None
            fn(row)
            self._write(conversation, doc)
            return dict(row)

    def claim(self, conversation: str, action_id: str, *, expected_hash: str | None = None) -> tuple[dict | None, bool]:
        """Move pending to approved once. The second call returns the row and False, and must not send."""
        created = {"fresh": False, "mismatch": False}

        def change(row):
            if expected_hash is not None and expected_hash != row.get("text_hash"):
                created["mismatch"] = True
                return
            if row.get("state") != "pending":
                return
            row["state"] = "approved"
            created["fresh"] = True

        row = self._update(conversation, action_id, change)
        if row is not None and created["mismatch"]:
            row = dict(row)
            row["mismatch"] = True
        return row, created["fresh"]

    def mark(self, conversation: str, action_id: str, state: str, *, receipt=None) -> dict | None:
        if state not in STATES:
            raise ValueError("state")

        def change(row):
            row["state"] = state
            if receipt is not None:
                row["receipt"] = receipt

        return self._update(conversation, action_id, change)

    def release(self, conversation: str, action_id: str) -> dict | None:
        """An approval that did not send. Pending again, so it can be approved later."""

        def change(row):
            if row.get("state") == "approved" and not row.get("receipt"):
                row["state"] = "pending"

        return self._update(conversation, action_id, change)

    def mark_owner_line(self, conversation: str) -> None:
        """The owner posted an ordinary line in this chat. A bare yes after this is not the action."""
        self._mark_line(conversation, "owner_at")

    def mark_partner_line(self, conversation: str) -> None:
        """The partner posted a line after the action. A bare yes is answering that line, not approving."""
        self._mark_line(conversation, "partner_at")

    def _mark_line(self, conversation: str, key: str) -> None:
        with self._lock():
            doc = self._load(conversation)
            doc[key] = _now()
            self._write(conversation, doc)

    def is_latest(self, conversation: str, action: dict) -> bool:
        """True when no later owner line and no later partner line was posted."""
        with self._lock():
            doc = self._load(conversation)
            stamps = [doc.get("owner_at"), doc.get("partner_at")]
        latest = max((stamp for stamp in stamps if stamp), default="")
        if not latest:
            return True
        return (action.get("created") or "") > latest

    def drop(self, conversation: str, action_id: str) -> dict | None:
        def change(row):
            if row.get("state") == "pending":
                row["state"] = "dropped"

        return self._update(conversation, action_id, change)

    def replace_text(self, conversation: str, action_id: str, text: str, *, preparing: bool = False) -> dict | None:
        """The proposal's real title and body. The id stays. The hash changes, so an old approval does not match."""
        exact = text if isinstance(text, str) else ""

        def change(row):
            if row.get("state") != "pending":
                return
            row["text"] = exact
            row["text_hash"] = text_hash(_bound(row.get("addressee"), exact))
            row["preparing"] = preparing is True

        return self._update(conversation, action_id, change)

    def find_wrapped(self, conversation: str, code: str) -> dict | None:
        want = (code or "").upper()
        for row in self.pending(conversation):
            wrapped = row.get("wrapped") or {}
            if str(wrapped.get("code") or "").upper() == want:
                return row
        return None

    def find_addressee(self, conversation: str, who: str) -> list[dict]:
        needle = " ".join(who.split()).casefold()
        return [row for row in self.pending(conversation)
                if needle and needle in str(row.get("addressee") or "").casefold()]


def present(row: dict, *, full: bool = False) -> dict:
    """What the chat shows. A long document is its title and outline until the full text is asked for."""
    text = row.get("text") or ""
    shown = {
        "id": row["id"],
        "conversation": row.get("conversation"),
        "partner": row.get("partner"),
        "kind": row.get("kind"),
        "addressee": row.get("addressee"),
        "state": row.get("state"),
        "text_hash": row.get("text_hash"),
        "created": row.get("created"),
        "source": row.get("source"),
        "preparing": row.get("preparing") is True,
        "receipt": row.get("receipt"),
        "wrapped": row.get("wrapped"),
    }
    if row.get("preparing") is True and row.get("state") == "pending":
        shown["title"] = "Preparing the draft."
        shown["long"] = False
        return shown
    first = text.splitlines()[0] if text else ""
    shown["title"] = first[:TITLE_CHARS]
    long = len(text) > LONG
    shown["long"] = long
    if row.get("state") == "approved" and row.get("kind") == "draft" and not row.get("receipt"):
        shown["runs_next"] = True
    if full or not long:
        shown["text"] = text
    else:
        outline = "\n".join(text.splitlines()[:OUTLINE_LINES])
        shown["outline"] = outline[:OUTLINE_CHARS]
    return shown
