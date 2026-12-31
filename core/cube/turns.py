"""One row for each partner turn (contracts section 8): which model answered, what the record handed it, how it ended.

What the owner wrote and what the partner replied are never copied here, so a chat that is deleted or withdrawn leaves no
second copy: the reply is a length and a fingerprint. What the record itself handed over is kept whole for 30 days, then
only its fingerprint, and the row says so. Rows go after 12 months. Handed is not the same as used: nothing here says what
the answer relied on.

Only a turn in a saved, ordinary chat has a row. ``write`` decides that from the chat's own record, read again after the turn:
a caller cannot get past it by leaving something out.

A turn's tool calls are held in this process's memory until the turn ends (``called``, then ``taken``), because only then is it
known whether anything of it may be kept. The words that went in or came back are in neither place.

It runs after the turn, on its own thread, and never fails or delays it. Off unless MINIMOI_CUBE_TURNS=1.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
import threading
from collections import OrderedDict
from datetime import datetime, timezone

from . import enabled

TURNS = "MINIMOI_CUBE_TURNS"
DETAIL, SUMMARY = "30 days", "12 months"
BLOCK = "what_happened"
REF = r"o-[1-9][0-9]{0,11}|n-\d{8}T\d{6}Z-[0-9a-f]{6}|r-[0-9a-f]{20,40}"
CITED = re.compile(rf"(?<![\w-])(?:{REF})(?![\w-])")
WORD = re.compile(r"[A-Za-z0-9_:.-]{1,48}")
TURNS_HELD, CALLS_HELD = 200, 200
_log = logging.getLogger("cube.turns")
_calls, _lock = OrderedDict(), threading.Lock()


def _print(text):
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()


def called(reader, turn, tool, arguments, answer, started_at, environ=None) -> None:
    """A tool call of a turn that is under way. Never raises, and holds no value of an argument but a reference."""
    try:
        if not turn or not enabled(TURNS, environ):
            return
        given = arguments if isinstance(arguments, dict) else {}
        answer = answer if isinstance(answer, dict) else {}
        text = json.dumps(answer, ensure_ascii=False, sort_keys=True, default=str)
        word = lambda v: v if isinstance(v, str) and WORD.fullmatch(v) else None                           # noqa: E731
        status = word(answer.get("status"))
        row = {"tool": str(tool)[:64], "operation": word(given.get("operation")),
               "names": sorted(k for k in given if word(k))[:40],
               "opened": sorted({v for v in given.values() if isinstance(v, str) and re.fullmatch(REF, v)}),
               "status": (status or "")[:32] or None, "code": word(answer.get("code")),
               "ok": None if status in (None, "unknown") else status != "refused", "chars": len(text), "sha": _print(text),
               "at": started_at, "ms": max(0, int((datetime.now(timezone.utc) - started_at).total_seconds() * 1000))}
        with _lock:
            rows = _calls.setdefault((reader, str(turn)), [])
            _calls.move_to_end((reader, str(turn)))
            if len(rows) < CALLS_HELD:
                rows.append(row)
            while len(_calls) > TURNS_HELD:
                _calls.popitem(last=False)
    except Exception as exc:
        _log.warning("cube: a tool call was not noted (%s)", type(exc).__name__)


def taken(reader, turn, since) -> list[dict]:
    """The calls of the turn that began at ``since``, and nothing is held of it any longer. An earlier try's are let go."""
    with _lock:
        rows = _calls.pop((reader, str(turn)), [])
    return [r for r in rows if r["at"] >= since]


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
          model_served=None, reply=None, calls=()) -> bool:
    """Keep one turn, once, and let go of what is past its time. False when it was kept before, or when ``chat``, the
    chat's own saved record, is not one whose turns may be kept."""
    conversation = filed(chat)
    if conversation is None:
        return False
    from core.occurrences.told import guidance
    from utils.credential_scrub import scrub
    text = scrub(getattr(told, "text", "") or "")[0][:20000]
    row = {"turn": turn_id, "reader": reader, "conv": conversation, "at": started_at, "outcome": outcome,
           "asked": model_requested or None, "served": model_served or None, "refs": refs(told), "sha": _print(text),
           "chars": len(text), "rsha": None if reply is None else _print(reply), "rchars": None if reply is None else len(reply),
           "guidance": [guidance(reader)] if told is not None else []}

    def q(cur):
        cur.execute("""INSERT INTO guild.turn_records (turn_id, reader, conversation, started_at, outcome, model_requested,
                model_served, handed_refs, handed_sha256, handed_chars, reply_sha256, reply_chars)
            VALUES (%(turn)s, %(reader)s, %(conv)s, %(at)s, %(outcome)s, %(asked)s, %(served)s, %(refs)s, %(sha)s, %(chars)s,
                %(rsha)s, %(rchars)s) ON CONFLICT DO NOTHING RETURNING turn_id""", row)
        new = cur.fetchone() is not None
        if new and text:
            cur.execute("INSERT INTO guild.turn_handed (reader, turn_id, seq, block_name, text) VALUES (%s, %s, 1, %s, %s)",
                        (reader, turn_id, BLOCK, text))
        if new:
            _detail(cur, reader, turn_id, calls, row["guidance"], reply)
        cur.execute(f"DELETE FROM guild.turn_records WHERE finished_at < clock_timestamp() - interval '{SUMMARY}'")
        for table in ("turn_handed", *(["turn_tool_calls"] if _detailed(cur) else [])):
            cur.execute(f"""WITH gone AS (DELETE FROM guild.{table} h USING guild.turn_records r
                    WHERE h.reader = r.reader AND h.turn_id = r.turn_id AND r.finished_at < clock_timestamp() - interval '{DETAIL}'
                    RETURNING h.reader, h.turn_id)
                UPDATE guild.turn_records r SET detail_expired_at = COALESCE(detail_expired_at, clock_timestamp()) FROM gone
                WHERE r.reader = gone.reader AND r.turn_id = gone.turn_id""")
        return new
    return record._run(q)


def _detailed(cur) -> bool:
    """True once migration 011 is applied here."""
    cur.execute("SELECT to_regclass('guild.turn_tool_calls') IS NOT NULL AS there")
    return bool(cur.fetchone()["there"])


def _detail(cur, reader, turn_id, calls, guidance, reply) -> None:
    if not _detailed(cur):
        return
    # role_revision stays empty: neither partner's agent reports which role it runs, and a setting is not evidence of one.
    cur.execute("UPDATE guild.turn_records SET guidance_revisions = %s WHERE reader = %s AND turn_id = %s", (guidance, reader, turn_id))
    for seq, c in enumerate(calls, 1):
        cur.execute("""INSERT INTO guild.turn_tool_calls (reader, turn_id, seq, tool, operation, argument_names, opened, status, code, ok,
                result_chars, result_sha256, started_at, ms)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                    (reader, turn_id, seq, c["tool"], c["operation"], c["names"], c["opened"], c["status"], c["code"], c["ok"], c["chars"],
                     c["sha"], c["at"], c["ms"]))
    for ref in list(dict.fromkeys(CITED.findall(reply or "")))[:50]:
        cur.execute("INSERT INTO guild.turn_cited (reader, turn_id, ref) VALUES (%s, %s, %s)", (reader, turn_id, ref))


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
