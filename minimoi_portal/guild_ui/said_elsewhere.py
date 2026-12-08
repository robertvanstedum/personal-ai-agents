"""What the owner and MC said elsewhere: his other chats with MC and his own meetings (core/recent_talk, slices 9 and 10)."""
from __future__ import annotations

import logging

from core import recent_talk as T

_log = logging.getLogger("guild_ui.said_elsewhere")


def chat_rows(services, principal, since, *, besides=None) -> tuple[list, bool]:
    """(time, speaker, text) of his MC chats used since then, "Through CoS" included, and whether one could not be read. Never
    meetings (list leaves them out) or test chats. A chat's platform notes hold the item he pointed at, so they come too."""
    from .conversations import conversations_of
    store = conversations_of(services)
    chats = [c for c in store.list(principal, hide_empty=True) if not c.get("uat") and c.get("id") != besides
             and c.get("updated_at") and T.when(c["updated_at"]) >= since]
    unread = bool(store.unreadable) and store.damaged_at >= since.timestamp()
    chats.sort(key=lambda c: c["updated_at"], reverse=True)                    # list puts pinned ones first
    rows = []
    for chat in chats[:T.CHATS]:
        page = services.floor.for_floor(chat["notes_floor"]).list_notes(limit=T.SHOWN)
        if not page.ok:
            unread = True
            continue
        rows.extend((n["created_at"], n["author_label"] or n["who"], n["text"]) for n in page.data["notes"])
    return rows, unread


def last_answered(floor):
    """When the last message MC answered in this chat began, or None when that was before the window. A message that failed has no
    reply of MC's, so it does not count, and neither does the one being sent. It reads back as far as it must: a voice call alone
    leaves many platform notes."""
    before, reply = None, None
    while True:
        page = floor.list_notes(before=before, limit=200)
        if not page.ok:
            raise ValueError("this chat could not be read")
        for note in reversed(page.data["notes"]):
            if T.when(note["created_at"]) < T.start():
                return None
            if reply is None:
                reply = note if note.get("author_kind") == "agent" else None
            elif note.get("author_kind") == "owner":
                return note["created_at"]
        if not page.data["more"] or not page.data["notes"]:
            return reply["created_at"] if reply else None
        before = page.data["notes"][0]["id"]


def block(services, conv, principal, floor, *, environ) -> str:
    """For one ordinary message in ``conv`` (the caller checked that it is his, open and on the record). Never raises."""
    if conv.get("uat"):
        return ""
    try:
        since = T.start(last_answered(floor))
    except Exception as exc:
        _log.warning("this chat not read, nothing brought from elsewhere (%s)", type(exc).__name__)
        return T.UNREAD
    rows, unread, met, met_unread = [], False, [], False
    try:
        rows, unread = chat_rows(services, principal, since, besides=conv["id"])
    except Exception as exc:
        _log.warning("other chats not read for a message (%s)", type(exc).__name__)
        unread = True
    try:
        folder = environ.get("MINIMOI_MC_ROOMS_STATE_DIR")
        met = T.MeetingTalk(folder).rows() if folder else []
    except Exception as exc:
        _log.warning("recent meetings not read for a message (%s)", type(exc).__name__)
        met_unread = True
    try:
        return T.quoted(rows, meetings=met, since=since, unread=unread, meetings_unread=met_unread, preface=T.ELSEWHERE)
    except Exception as exc:
        _log.warning("what was said elsewhere not quoted (%s)", type(exc).__name__)
        return T.UNREAD + "\n" + T.MEETINGS_UNREAD
