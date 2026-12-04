"""Master Craftsman's new messages, read from the floor store (#787).

A reader beside the floor, not a hook in it: no write path of the floor changes. Every tick the push thread reads the
``guild.floor_messages`` rows written after its cursor by Master Craftsman himself (author ``master_craftsman``,
author kind ``agent``): never the owner's own notes, never a note the platform wrote (``guild_platform``, the scripted
stub), never another agent. It reads ids and floor keys only, never the text.

The cursor is a file beside the subscriptions. On the first start there is none, and the cursor becomes the newest
row there is, so nothing already on the floor is pushed (no backlog storm).

A floor key names the conversation: the floor's own key is the Shop floor thread, ``<floor>/c-<12 hex>`` is
conversation ``c-<12 hex>`` (``guild_ui.conversations``). The page for a conversation is the Shop floor with
``?c=<id>`` (``guild_ui.pages._current_conversation``). A row on any other floor (the Chief of Staff Board, say) has no
conversation of its own: it opens the Shop floor.
"""
from __future__ import annotations

import logging

from core.push.files import FilesUnavailable

_log = logging.getLogger("minimoi.push")
CURSOR = "push_mc_cursor.json"
CURSOR_SCHEMA = "minimoi.push.mc_cursor/1"
BATCH = 50


def conversation_of(floor_key: str, base_floor: str) -> str:
    """The conversation id a floor key belongs to; the floor key itself when it is no conversation's."""
    from minimoi_portal.guild_ui.conversations import ID_RE, LEGACY_ID
    if floor_key == base_floor:
        return LEGACY_ID
    head, sep, tail = floor_key.partition("/")
    if sep and head == base_floor and ID_RE.match(tail) and tail != LEGACY_ID:
        return tail
    return floor_key


class MasterCraftsmanWatcher:
    def __init__(self, service, floor_getter, *, batch: int = BATCH):
        self.service = service
        self.floor_getter = floor_getter
        self.batch = batch
        self._last_problem = None

    def _problem(self, code: str):
        if code != self._last_problem:                 # one line per new problem, not one per tick
            _log.warning("push: Master Craftsman watcher %s", code)
        self._last_problem = code

    def _cursor(self):
        data = self.service.folder.read_json(CURSOR)
        if isinstance(data, dict) and data.get("schema") == CURSOR_SCHEMA and isinstance(data.get("last_id"), int):
            return data["last_id"]
        return None

    def _set_cursor(self, last_id: int):
        self.service.folder.write_json(CURSOR, {"schema": CURSOR_SCHEMA, "last_id": int(last_id)})

    def poll(self) -> list:
        """One look at the floor. Returns [(message id, outcome)] for the rows it handed to the push service."""
        from minimoi_portal.guild_ui.stores import MASTER_CRAFTSMAN, FloorStoreUnavailable
        floor = self.floor_getter()
        if floor is None or not floor.configured():
            self._problem("no_floor_store")
            return []
        try:
            with self.service.folder.lock():
                cursor = self._cursor()
        except FilesUnavailable as exc:
            self._problem(str(exc))
            return []
        try:
            if cursor is None:
                # FloorStores._run: one read-only connection, never committed. Only ids and floor keys are read.
                newest = floor._run(lambda q: q("SELECT COALESCE(MAX(id), 0) FROM guild.floor_messages")[0][0],
                                    write=False)
                with self.service.folder.lock():
                    if self._cursor() is None:
                        self._set_cursor(int(newest or 0))
                self._last_problem = None
                return []
            rows = floor._run(lambda q: q(
                "SELECT id, floor FROM guild.floor_messages WHERE id > %s AND author = %s AND author_kind = 'agent' "
                "ORDER BY id ASC LIMIT %s", [int(cursor), MASTER_CRAFTSMAN.id, int(self.batch)]), write=False)
        except FloorStoreUnavailable as exc:
            self._problem(str(exc).split(":")[0].replace(" ", "_")[:40] or "floor_unreadable")
            return []
        except FilesUnavailable as exc:
            self._problem(str(exc))
            return []
        self._last_problem = None
        out = []
        base = getattr(floor, "floor", "guild")
        for row_id, floor_key in rows:
            message_id = f"floor-{int(row_id)}"
            try:
                outcome = self.service.raise_message("master_craftsman", conversation_of(str(floor_key), base),
                                                     message_id)
            except ValueError:
                outcome = "refused"
            out.append((message_id, outcome))
            try:
                with self.service.folder.lock():
                    self._set_cursor(int(row_id))
            except FilesUnavailable as exc:
                self._problem(str(exc))
                break
        return out
