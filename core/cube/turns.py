"""One row for each partner turn (contracts section 8): which model answered, what the record handed it, how it ended.

What the owner wrote and what the partner replied are never copied here, so a chat that is deleted or withdrawn leaves no
second copy: the reply is a length and a fingerprint. What the record itself handed over is kept whole for 30 days, then
only its fingerprint, and the row says so. Rows go after 12 months. Handed is not the same as used: nothing here says what
the answer relied on.

Only a turn in a saved, ordinary chat has a row. ``write`` decides that from the chat's own record, read again after the turn:
a caller cannot get past it by leaving something out.

It runs after the turn, on its own thread, and never fails or delays it. Off unless MINIMOI_CUBE_TURNS=1.
"""
from __future__ import annotations

import hashlib
import logging
import threading

from . import enabled

TURNS = "MINIMOI_CUBE_TURNS"
DETAIL, SUMMARY = "30 days", "12 months"
BLOCK = "what_happened"
_log = logging.getLogger("cube.turns")


def _print(text):
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def told_in(state):
    """The record's own block inside a partner's turn state, or None. Only that one names a reader."""
    if getattr(state, "_reader", None) and getattr(state, "_record", None) is not None:
        return state
    # Master Craftsman's wrapper names its parts one way here and another on the staging line; Chief of Staff's says happened.
    inner = [*getattr(state, "_parts", ()), *(getattr(state, name, None) for name in ("_state", "_happened", "happened"))]
    return next((found for part in inner if part is not None for found in [told_in(part)] if found), None)


def refs(told) -> list[str]:
    return list(getattr(told, "refs", None) or [f"o-{n}" for n in getattr(told, "_shown", [])])


def filed(chat) -> str | None:
    """The id of a chat whose turns may be kept, or None: not saved, not readable, Private, a test, or off the record."""
    if not isinstance(chat, dict):
        return None
    if any(chat.get(k) for k in ("uat", "private", "unfiled", "off_record", "revoked", "read_only")):
        return None
    if chat.get("record_mode") not in (None, "on_record"):
        return None
    if "conversation_id" in chat:                   # Chief of Staff's record always says whether it is Private
        return (chat["conversation_id"] or None) if chat.get("private") is False else None
    return chat.get("id") or None


def write(record, *, reader, turn_id, chat, started_at, outcome, told=None, model_requested=None,
          model_served=None, reply=None) -> bool:
    """Keep one turn, once, and let go of what is past its time. False when it was kept before, or when ``chat``, the
    chat's own saved record, is not one whose turns may be kept."""
    conversation = filed(chat)
    if conversation is None:
        return False
    from utils.credential_scrub import scrub
    text = scrub(getattr(told, "text", "") or "")[0][:20000]
    row = {"turn": turn_id, "reader": reader, "conv": conversation, "at": started_at, "outcome": outcome,
           "asked": model_requested or None, "served": model_served or None, "refs": refs(told), "sha": _print(text),
           "chars": len(text), "rsha": None if reply is None else _print(reply), "rchars": None if reply is None else len(reply)}

    def q(cur):
        cur.execute("""INSERT INTO guild.turn_records (turn_id, reader, conversation, started_at, outcome, model_requested,
                model_served, handed_refs, handed_sha256, handed_chars, reply_sha256, reply_chars)
            VALUES (%(turn)s, %(reader)s, %(conv)s, %(at)s, %(outcome)s, %(asked)s, %(served)s, %(refs)s, %(sha)s, %(chars)s,
                %(rsha)s, %(rchars)s) ON CONFLICT DO NOTHING RETURNING turn_id""", row)
        new = cur.fetchone() is not None
        if new and text:
            cur.execute("INSERT INTO guild.turn_handed (reader, turn_id, seq, block_name, text) VALUES (%s, %s, 1, %s, %s)",
                        (reader, turn_id, BLOCK, text))
        cur.execute(f"DELETE FROM guild.turn_records WHERE finished_at < clock_timestamp() - interval '{SUMMARY}'")
        cur.execute(f"""WITH gone AS (DELETE FROM guild.turn_handed h USING guild.turn_records r
                WHERE h.reader = r.reader AND h.turn_id = r.turn_id AND r.finished_at < clock_timestamp() - interval '{DETAIL}'
                RETURNING h.reader, h.turn_id)
            UPDATE guild.turn_records r SET detail_expired_at = clock_timestamp() FROM gone
            WHERE r.reader = gone.reader AND r.turn_id = gone.turn_id""")
        return new
    return record._run(q)


def keep(state, *, chat, environ=None, **turn):
    """Keep the turn that has just ended, given the state its text came from and ``chat()``, which reads the chat's saved
    record. Returns the thread, or None: switched off, or the record gave this turn nothing."""
    try:
        told = told_in(state) if enabled(TURNS, environ) else None
        if told is None:
            return None

        def run():
            try:
                write(told._record, reader=told._reader, told=told, chat=chat(), **turn)
            except Exception as exc:
                _log.warning("cube: a turn was not kept (%s)", type(exc).__name__)
        thread = threading.Thread(target=run, name="cube-turn", daemon=True)
        thread.start()
        return thread
    except Exception as exc:
        _log.warning("cube: a turn was not kept (%s)", type(exc).__name__)
        return None
