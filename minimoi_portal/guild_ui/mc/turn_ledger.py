"""The durable Master Craftsman turn ledger (issue #346, P1; sql/007_mc_turn_ledger.sql).

Every ledger-enabled turn is recorded and claimed BEFORE it is dispatched:

- by default one running turn per owner, across conversations, restarts and workers. A transaction-scoped
  advisory lock orders the decision, and a partial unique index is the backstop;
- a claim carries a random token and a generation. Only that token can extend the lease or
  finish the turn: no process id or worker name is authority;
- a claim whose lease runs out is "unknown": its outcome is not known and the backend may still
  be working. It is never replayed. It sets a persisted pause (barrier) that only an
  authenticated Continue naming that entry can lift, and only in that conversation;
- an entry that already exists is never dispatched again: a finished one returns its earlier
  content-free outcome, and a running one says so. A replay must match the entry exactly
  (owner, conversation, both ids, kind, files and topic items); anything else is refused;
- a turn refused before dispatch is finished "not_sent" (no pause). A turn that failed or whose
  outcome is unknown after dispatch pauses that conversation until Continue. Other chats stay sendable.

Nothing here stores a message, reply, file or topic text: only ids, states and outcomes. The
lease clock is the database's, so host clock skew cannot shorten or extend a claim.
"""
from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
import json
import re
import secrets
import threading
from typing import Callable

from ..topics import ITEM_RE, REV_RE, TOPIC_RE
from ..topic_context import REFS_MAX
from ..turn_files import DOC_ID_RE, IDS_MAX
from ..conversations import ASSET_ID_RE

LEASE_S = 120                     # a claim without a heartbeat for this long is abandoned
QUEUE_MAX = 5                     # waiting turns per owner (issue #346 P2)
QUEUE_TTL_S = 24 * 3600           # a waiting turn not sent within this is expired (never sent)
HEARTBEAT_S = 30
# 'joined': a held line answered together with the lines before it. Its entry names the turn that took it
# (outcome.joined_to) and that turn lists its lines (outcome.lines); specs/in-flight-notes.md, section 5.
TERMINAL = ("answered", "failed", "unknown", "not_sent", "cancelled", "expired", "joined")
JOIN_MAX = 4                      # lines a turn may take after its own: five in all, as the queue holds
FINISH_STATES = ("answered", "failed", "unknown", "not_sent", "cancelled")
# A wake turn (mc_wake.py) is started by the platform, with no tools and voice only: nothing it does can still be
# working on anything when it ends badly, so its unknown or failed end never pauses the owner's own turns. Its note id
# prefix is the platform's own (an owner note may not use it: api._read_json_body).
NO_PAUSE_PREFIX = "wake-"


def pauses(entry: dict) -> bool:
    """Whether this entry's unknown or failed end sets the owner's pause."""
    return not str((entry or {}).get("note_request_id") or "").startswith(NO_PAUSE_PREFIX)
KINDS = ("typed", "voice")


class LedgerUnavailable(Exception):
    """The ledger could not be read or written; nothing was dispatched."""


_CLAIM_INDEXES = frozenset({
    "mc_one_class_claim", "mc_one_chat_claim", "mc_pair_first", "mc_pair_second",
})


def _claim_index_conflict(exc):
    """A unique index refused a second live claim. That is busy, not an outage."""
    if getattr(exc, "pgcode", None) != "23505" and type(exc).__name__ != "UniqueViolation":
        return False
    name = getattr(getattr(exc, "diag", None), "constraint_name", None)
    return name in _CLAIM_INDEXES


@dataclass(frozen=True)
class Claim:
    ledger_id: int
    token: str
    generation: int


@dataclass
class Admission:
    """What admit() decided. Only result == "claimed" may dispatch."""
    result: str                               # claimed | busy | paused | running | done | queued |
                                              # queue_pending | queue_full | not_next | gone
    position: int | None = None               # for a queued entry: 1 is next
    entry: dict | None = None                 # the owner's relevant entry (content-free)
    claim: Claim | None = None
    barrier: dict | None = None
    released: list = field(default_factory=list)   # entries just found abandoned (now unknown)


def _default_connect(url: str):
    import psycopg2
    return psycopg2.connect(url, connect_timeout=4, options="-c statement_timeout=4000")


# Send now puts a line ahead of the others: a conversation line (send_now) interrupts the reply, a platform command
# (first) waits for it to end and then runs first. A failed turn the owner retries goes ahead as well. Among lines
# sent ahead, the earlier one still goes first.
_ORDER = ("(COALESCE(outcome->>'send_now', 'false') = 'true' OR COALESCE(outcome->>'first', 'false') = 'true' "
          "OR COALESCE(outcome->>'retry', 'false') = 'true') DESC, id")
# What a retried turn keeps of its record: the lines it took and whether it is a command sent first. Everything
# that described the failed attempt, or bound it to a reply it interrupted, goes.
_RETRY_KEEPS = ("lines", "first")


def line_ids(entry: dict) -> list:
    """The permanent ids (kept notes) of the lines a turn took, in order. One for an ordinary turn."""
    found = (entry.get("outcome") or {}).get("lines")
    return list(found) if isinstance(found, list) and found else [entry["note_request_id"]]
_COLS = ("id, principal, conversation_id, note_request_id, turn_request_id, kind, attachment_ids, topic_refs, "
         "state, claim_generation, lease_until, queued_at, created_at, updated_at, outcome")


def _iso(value):
    return value.isoformat() if hasattr(value, "isoformat") else value


def _json(value):
    return value if not isinstance(value, str) else json.loads(value)


def _entry(row) -> dict:
    (lid, principal, conv, note_id, turn_id, kind, files, refs, state, generation,
     lease, queued, created, updated, outcome) = row
    return {"id": int(lid), "principal": principal, "conversation_id": conv, "note_request_id": note_id,
            "turn_request_id": turn_id, "kind": kind, "attachment_ids": _json(files) or [],
            "topic_refs": _json(refs) or [], "state": state, "claim_generation": int(generation),
            "lease_until": _iso(lease), "queued_at": _iso(queued), "created_at": _iso(created),
            "updated_at": _iso(updated), "outcome": _json(outcome)}


def _barrier(row) -> dict | None:
    if row is None:
        return None
    principal, ledger_id, reason, created = row
    return {"principal": principal, "ledger_id": int(ledger_id), "reason": reason, "created_at": _iso(created)}


_ID = re.compile(r"[A-Za-z0-9_.:-]{1,80}")
_WORD = re.compile(r"[a-z][a-z0-9_]{0,39}")
# Outcome fields: content-free by construction. Anything else is refused, never stored.
_OUTCOME = {
    "turn_id": _ID, "backend_turn_id": _ID, "request_id": _ID,
    "backend_kind": re.compile(r"(?:cos|openclaw|grok|platform|stub)"),
    "status": _WORD, "failure_class": _WORD, "reason": _WORD,
    "finish_reason": re.compile(r"length"),
    "reply_note_id": int, "http_status": int, "history_saved": bool,
}
_OPERATION = {"type": _WORD, "saved": bool, "id": int, "repeated": bool, "reason": _WORD, "state": _WORD}


def _check(spec, key, value):
    rule = spec.get(key) if isinstance(key, str) else None
    if rule is None:
        raise ValueError(f"outcome field {key!r} is not allowed")
    if value is None:
        return
    if rule is int:
        if type(value) is not int:
            raise ValueError(f"outcome field {key!r} must be an integer")
    elif rule is bool:
        if type(value) is not bool:
            raise ValueError(f"outcome field {key!r} must be true or false")
    elif not isinstance(value, str) or not rule.fullmatch(value):
        raise ValueError(f"outcome field {key!r} is not an id or code")


def _clean_outcome(outcome) -> dict:
    """An allowlisted, content-free outcome: ids, codes, numbers and flags only. Refuses the rest."""
    if outcome is None:
        return {}
    if not isinstance(outcome, dict):
        raise ValueError("outcome must be a dict")
    out = {}
    for key, value in outcome.items():
        if key == "operation":
            if value is None:
                out[key] = None
                continue
            if not isinstance(value, dict):
                raise ValueError("operation must be a dict")
            for k, v in value.items():
                _check(_OPERATION, k, v)
            out[key] = dict(value)
            continue
        _check(_OUTCOME, key, value)
        out[key] = value
    return out


def _clean_files(attachment_ids) -> list:
    files = list(attachment_ids or [])
    # Image uploads use Media UUIDs, documents use d- ids. Conversation/owner
    # membership is checked by the route and again before queued dispatch.
    if len(files) > IDS_MAX or not all(
            isinstance(f, str) and (DOC_ID_RE.fullmatch(f) or ASSET_ID_RE.fullmatch(f)) for f in files
    ) or len(set(files)) != len(files):
        raise ValueError(f"attachment ids are up to {IDS_MAX} distinct document or image ids")
    return files


def _clean_refs(topic_refs) -> list:
    refs = list(topic_refs or [])
    if len(refs) > REFS_MAX:
        raise ValueError(f"at most {REFS_MAX} topic items")
    out = []
    for r in refs:
        if not isinstance(r, dict) or set(r) - {"topic_id", "item_id", "rev"} or \
                not isinstance(r.get("topic_id"), str) or not TOPIC_RE.fullmatch(r["topic_id"]) or \
                not isinstance(r.get("item_id"), str) or not ITEM_RE.fullmatch(r["item_id"]) or \
                (r.get("rev") is not None and (not isinstance(r["rev"], str) or not REV_RE.fullmatch(r["rev"]))):
            raise ValueError("a topic item is {topic_id, item_id, rev} with valid ids")
        out.append({"topic_id": r["topic_id"], "item_id": r["item_id"], "rev": r.get("rev")})
    if len({(r["topic_id"], r["item_id"]) for r in out}) != len(out):
        raise ValueError("topic items must be distinct")
    return out


class TurnLedger:
    def __init__(self, database_url: Callable[[], str | None], *, connect: Callable | None = None,
                 lease_s: int = LEASE_S, worker: str | None = None, split: bool = False, pair: bool = False):
        self.split = split is True
        self.pair = pair is True
        if self.pair and not self.split:
            raise ValueError("pair requires split admission")
        self._database_url = database_url
        self._connect = connect or _default_connect
        self.lease_s = int(lease_s)
        self.worker = (worker or "worker")[:80]
        # Called, with nothing, after a message starts to wait or a pause is lifted in this process: the server's
        # sender (mc_queue_send.py) sleeps, without a query, until then.
        self.on_waiting: Callable | None = None

    def _tell_waiting(self):
        """After the commit only: a query made on this word must see the row. Never fails what was just recorded."""
        try:
            if self.on_waiting is not None:
                self.on_waiting()
        except Exception:
            pass

    # ── connection ────────────────────────────────────────────────────────────
    @contextmanager
    def _tx(self, principal: str | None = None):
        url = self._database_url()
        if not url:
            raise LedgerUnavailable("not_configured")
        try:
            conn = self._connect(url)
        except Exception as exc:
            raise LedgerUnavailable("unavailable") from exc
        try:
            with conn:
                with conn.cursor() as cur:
                    if self.pair:
                        cur.execute("LOCK TABLE guild.mc_turn_ledger IN ROW EXCLUSIVE MODE")
                        cur.execute("SELECT to_regclass('guild.mc_pair_first') IS NOT NULL "
                                    "AND to_regclass('guild.mc_pair_second') IS NOT NULL "
                                    "AND to_regclass('guild.mc_one_chat_claim') IS NOT NULL")
                        if not cur.fetchone()[0]:
                            raise LedgerUnavailable("pair_schema_required")
                        cur.execute("SET LOCAL minimoi.admission = 'chat_pair_v1'")
                    elif self.split:
                        # Serialize schema changes with the transaction. A reverted
                        # schema cannot accept split queue or claim decisions.
                        cur.execute("LOCK TABLE guild.mc_turn_ledger IN ROW EXCLUSIVE MODE")
                        cur.execute("SELECT to_regclass('guild.mc_one_chat_claim') IS NOT NULL "
                                    "AND to_regclass('guild.mc_one_class_claim') IS NOT NULL")
                        if not cur.fetchone()[0]:
                            raise LedgerUnavailable("split_schema_required")
                        cur.execute("SET LOCAL minimoi.admission = 'split_v1'")
                    if principal is not None:
                        # One decision at a time per owner, across every worker.
                        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", ("mc_turn:" + principal,))
                    yield cur
        except LedgerUnavailable:
            raise
        except (ValueError, TypeError):
            raise
        except Exception as exc:
            if _claim_index_conflict(exc):
                raise
            raise LedgerUnavailable("unavailable") from exc
        finally:
            conn.close()

    @staticmethod
    def _release_abandoned(cur, principal: str) -> list:
        """Claims past their lease become unknown (never replayed) and set the owner's pause."""
        cur.execute("UPDATE guild.mc_turn_ledger SET state = 'unknown', claim_token = NULL, lease_until = NULL, "
                    "updated_at = now(), outcome = COALESCE(outcome, '{}'::jsonb) || '{\"reason\": \"lease_expired\"}'::jsonb "
                    "WHERE principal = %s AND state = 'claimed' AND lease_until < now() RETURNING " + _COLS, (principal,))
        released = [_entry(r) for r in cur.fetchall()]
        for e in (e for e in released if pauses(e)):
            cur.execute("INSERT INTO guild.mc_turn_barrier (principal, conversation_id, ledger_id, reason) "
                        "VALUES (%s, %s, %s, 'unknown') ON CONFLICT (principal, conversation_id) DO NOTHING",
                        (principal, e["conversation_id"], e["id"]))
        return released

    # ── admission ─────────────────────────────────────────────────────────────
    @staticmethod
    def _validate(principal, conversation_id, note_request_id, turn_request_id, kind, attachment_ids, topic_refs, *, service_review=False):
        for name, value in (("principal", principal), ("conversation_id", conversation_id),
                            ("note_request_id", note_request_id), ("turn_request_id", turn_request_id)):
            if not isinstance(value, str) or not value or len(value) > 200:
                raise ValueError(f"{name} is required")
        if kind not in KINDS and not (service_review and kind == "lead_review"):
            raise ValueError("unknown turn kind")
        return _clean_files(attachment_ids), _clean_refs(topic_refs)

    def _expire_waiting(self, cur, principal: str) -> int:
        """A waiting turn not sent within QUEUE_TTL_S of being queued is expired (reason queue_expired).
        The waiting turns queued after it are then cancelled (reason earlier_expired): a later
        message must never run without the earlier one it followed, and they did not themselves
        wait that long. Neither was sent; neither sets a pause."""
        cur.execute("UPDATE guild.mc_turn_ledger SET state = 'expired', updated_at = now(), "
                    "outcome = COALESCE(outcome, '{}'::jsonb) || '{\"reason\": \"queue_expired\"}'::jsonb "
                    "WHERE principal = %s AND state = 'queued' AND queued_at < now() - make_interval(secs => %s) "
                    "RETURNING id, conversation_id", (principal, QUEUE_TTL_S))
        rows = cur.fetchall()
        if rows:
            # A turn that was put back with the lines it had taken: those lines waited as long and expire with it,
            # each under its own id, so none is left recorded as taken by a turn that never ran.
            cur.execute("UPDATE guild.mc_turn_ledger SET state = 'expired', updated_at = now(), "
                        "outcome = (COALESCE(outcome, '{}'::jsonb) - 'joined_to') || '{\"reason\": \"queue_expired\"}'::jsonb "
                        "WHERE principal = %s AND state = 'joined' AND (outcome->>'joined_to')::bigint = ANY(%s)",
                        (principal, [int(r[0]) for r in rows]))
        if self.split:
            cancelled = 0
            for expired_id, cid in rows:
                cur.execute("UPDATE guild.mc_turn_ledger SET state='cancelled', updated_at=now(), "
                            "outcome=COALESCE(outcome,'{}'::jsonb) || jsonb_build_object('reason','earlier_expired') "
                            "WHERE principal=%s AND conversation_id=%s AND state='queued' AND id>%s",
                            (principal, cid, expired_id))
                cancelled += cur.rowcount
            return len(rows) + cancelled
        expired = [r[0] for r in rows]
        if not expired:
            return 0
        cur.execute("UPDATE guild.mc_turn_ledger SET state = 'cancelled', updated_at = now(), "
                    "outcome = COALESCE(outcome, '{}'::jsonb) || '{\"reason\": \"earlier_expired\"}'::jsonb "
                    "WHERE principal = %s AND state = 'queued' AND id > %s", (principal, min(expired)))
        return len(expired) + (cur.rowcount or 0)

    def _schedule(self, cur, principal):
        """Read under the principal transaction lock. The queue is bounded by QUEUE_MAX."""
        cur.execute("SELECT " + _COLS + " FROM guild.mc_turn_ledger "
                    "WHERE principal=%s AND state='claimed' ORDER BY id", (principal,))
        active = [_entry(row) for row in cur.fetchall()]
        cur.execute("SELECT " + _COLS + " FROM guild.mc_turn_ledger "
                    "WHERE principal=%s AND state='queued' ORDER BY " + _ORDER, (principal,))
        return active, self._in_order(active, [_entry(row) for row in cur.fetchall()])

    def _in_order(self, active, waiting):
        """The waiting entries in the order they may go, given what runs. ``waiting`` comes in _ORDER."""
        if self.split:
            # Each chat keeps its own order, with a line sent ahead (_ORDER) at its front, so Send now is next in its
            # chat. Between chats, one that cannot start now ranks last: this list says who may go next, and must
            # not be read as a line's place in its own chat (_position).
            held = {row["conversation_id"] for row in active if self.pair or row["kind"] == "lead_review"}
            by_chat = {}
            for row in waiting:
                by_chat.setdefault(row["conversation_id"], []).append(row)
            waiting = []
            while by_chat:
                def rank(cid):
                    row = by_chat[cid][0]
                    return (cid in held, not (row.get("outcome") or {}).get("send_now"), row["id"])
                cid = min(by_chat, key=rank)
                waiting.append(by_chat[cid].pop(0))
                if not by_chat[cid]:
                    del by_chat[cid]
        return waiting

    def heads(self, active, waiting, paused):
        """The message at the front of each line, in the order they may go: [{"entry", "rest", "can"}]. ``rest``: what
        waits behind it in its line. ``can``: "ready", "busy" or "paused", by the rules claim_queued applies.
        ``paused``: the chats with a pause. One line per chat under split admission, one for the owner otherwise.
        A hint, never a permission: claim_queued decides again under the owner's lock."""
        waiting = self._in_order(active, waiting)
        lines = {}
        for row in waiting:
            lines.setdefault(row["conversation_id"] if self.split else None, []).append(row)
        out = []
        for head, *rest in lines.values():
            can = ("paused" if head["conversation_id"] in paused
                   else "busy" if self._blocked(active, head["conversation_id"]) else "ready")
            out.append({"entry": head, "rest": rest, "can": can})
        return out

    def waiting_heads(self, principal: str) -> list:
        """What waits and whether it could go now (``heads``), by one plain SELECT on one connection. It takes no lock
        and changes nothing: an abandoned claim is not released here, only read as what it will become (nothing
        running, and a pause where turn_ledger.pauses says so), so it cannot hold up the owner's other chats."""
        url = self._database_url()
        if not url:
            raise LedgerUnavailable("not_configured")
        try:
            conn = self._connect(url)
        except Exception as exc:
            raise LedgerUnavailable("unavailable") from exc
        try:
            with conn, conn.cursor() as cur:
                cur.execute("SELECT " + _COLS + ", (state = 'claimed' AND lease_until < now()), EXISTS (SELECT 1 FROM "
                            "guild.mc_turn_barrier b WHERE b.principal = l.principal AND b.conversation_id = l.conversation_id) "
                            "FROM guild.mc_turn_ledger l WHERE principal = %s AND state IN ('queued', 'claimed') "
                            "ORDER BY " + _ORDER, (principal,))
                rows = [(_entry(r[:-2]), r[-2], r[-1]) for r in cur.fetchall()]
        except Exception as exc:
            raise LedgerUnavailable("unavailable") from exc
        finally:
            conn.close()
        active = sorted((e for e, over, _ in rows if e["state"] == "claimed" and not over), key=lambda e: e["id"])
        paused = {e["conversation_id"] for e, over, barred in rows if barred or (over and pauses(e))}
        return self.heads(active, [e for e, _, _ in rows if e["state"] == "queued"], paused)

    def review_available(self, principal, cid):
        """A scheduling hint only. Never claim, expire or settle a turn here."""
        with self._tx(principal) as cur:
            active, waiting = self._schedule(cur, principal)
            return not self._blocked(active, cid, review=True) and not any(
                self.pair or not self.split or row["conversation_id"] == cid for row in waiting)

    def _position(self, cur, principal, ledger_id):
        """The line's place among those it really waits behind, 1 is next: the lines of its own chat under split or
        pair admission, where claim_queued orders each chat by itself; all the owner's lines otherwise."""
        _, waiting = self._schedule(cur, principal)
        if self.split:
            chat = next(row["conversation_id"] for row in waiting if row["id"] == ledger_id)
            waiting = [row for row in waiting if row["conversation_id"] == chat]
        return next(i for i, row in enumerate(waiting, 1) if row["id"] == ledger_id)

    @staticmethod
    def _chat_barrier(cur, principal, conversation_id=None):
        if conversation_id:
            cur.execute("SELECT principal, ledger_id, reason, created_at FROM guild.mc_turn_barrier "
                        "WHERE principal = %s AND conversation_id = %s", (principal, conversation_id))
        else:
            cur.execute("SELECT principal, ledger_id, reason, created_at FROM guild.mc_turn_barrier "
                        "WHERE principal = %s ORDER BY created_at, ledger_id LIMIT 1", (principal,))
        return _barrier(cur.fetchone())

    def _blocked(self, active, cid, review=False, *, typed=True):
        if self.pair:
            if not active:
                return None
            if review or not typed or len(active) >= 2:
                return active[0]
            writer = active[0]
            if writer["kind"] != "typed" or writer["conversation_id"] == cid:
                return writer
            return None
        if not self.split:
            return active[0] if active else None
        from core.lead_wake.admission import conflicts
        return conflicts(active, cid, review=review)

    def _existing(self, cur, principal, conversation_id, note_request_id, turn_request_id, kind, files, refs):
        """An entry already using these ids: its admission (never a new dispatch), or None."""
        cur.execute("SELECT " + _COLS + " FROM guild.mc_turn_ledger WHERE note_request_id = %s OR turn_request_id = %s "
                    "ORDER BY id LIMIT 1", (note_request_id, turn_request_id))
        row = cur.fetchone()
        if row is None:
            return None
        earlier = _entry(row)
        same = (earlier["principal"] == principal and earlier["conversation_id"] == conversation_id
                and earlier["note_request_id"] == note_request_id and earlier["turn_request_id"] == turn_request_id
                and earlier["kind"] == kind and earlier["attachment_ids"] == files and earlier["topic_refs"] == refs)
        if not same:
            # Never answer with an unrelated earlier outcome, and never dispatch it again.
            raise ValueError("request_mismatch: these ids were already used for a different turn")
        if earlier["state"] == "queued":
            return Admission("queued", entry=earlier, position=self._position(cur, principal, earlier["id"]))
        return Admission("running" if earlier["state"] == "claimed" else "done", entry=earlier)

    def admit(self, *, principal: str, conversation_id: str, note_request_id: str, turn_request_id: str,
              kind: str = "typed", attachment_ids: list | None = None, topic_refs: list | None = None,
              _service_source: str | None = None) -> Admission:
        """Record and claim this turn before dispatch, or say why not. A refusal records nothing.
        While the owner has waiting turns, a new immediate turn is refused (queue_pending): it
        would jump the queue."""
        files, refs = self._validate(principal, conversation_id, note_request_id, turn_request_id, kind,
                                     attachment_ids, topic_refs, service_review=_service_source is not None)
        if _service_source is not None and kind != "lead_review":
            raise ValueError("service source requires service-origin kind")
        token = secrets.token_hex(16)
        try:
            with self._tx(principal) as cur:
                released = self._release_abandoned(cur, principal)
                self._expire_waiting(cur, principal)
                if _service_source is not None:
                    cur.execute("SELECT state FROM guild.mc_turn_ledger WHERE principal=%s AND conversation_id=%s AND note_request_id=%s AND kind IN ('typed','voice')",
                                (principal,conversation_id,_service_source))
                    origin = cur.fetchone()
                    # Continue lifts an owner pause; it does not prove that an
                    # unknown backend has stopped. Service work needs settlement.
                    if origin is None or origin[0] not in ("answered", "failed", "not_sent", "cancelled", "expired"):
                        return Admission("busy", released=released)
                known = self._existing(cur, principal, conversation_id, note_request_id, turn_request_id, kind, files, refs)
                if known is not None:
                    known.released = released
                    return known
                barrier = self._chat_barrier(cur, principal, conversation_id)
                if barrier is not None:
                    return Admission("paused", barrier=barrier, released=released)
                active, waiting = self._schedule(cur, principal)
                review = kind == "lead_review"
                blocked = self._blocked(active, conversation_id, review, typed=kind == "typed")
                if blocked:
                    return Admission("busy", entry=blocked, released=released)
                mine = [row for row in waiting if row["conversation_id"] == conversation_id]
                if mine or (not self.split and waiting):
                    return Admission("queue_pending", released=released)
                cur.execute("INSERT INTO guild.mc_turn_ledger (principal, conversation_id, note_request_id, turn_request_id, "
                            "kind, attachment_ids, topic_refs, state, claim_token, claim_generation, claimed_by, lease_until) "
                            "VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s::jsonb, 'claimed', %s, 1, %s, "
                            "now() + make_interval(secs => %s)) RETURNING " + _COLS,
                            (principal, conversation_id, note_request_id, turn_request_id, kind, json.dumps(files),
                             json.dumps(refs), token, self.worker, self.lease_s))
                entry = _entry(cur.fetchone())
                return Admission("claimed", entry=entry, claim=Claim(entry["id"], token, entry["claim_generation"]),
                                 released=released)
        except Exception as exc:
            if _claim_index_conflict(exc):
                return Admission("busy")
            raise

    def admit_service_review(self, *, principal, conversation_id, source_note_request_id, operation_id):
        """Host-only continuation on the same owner-wide lane, behind queued owner turns.
        The service-origin entry is not a note from Robert and creates no tool binding.
        """
        if not isinstance(operation_id,str) or not re.fullmatch(r'OB-wake-[0-9a-f]{40}',operation_id):
            raise ValueError('invalid wake identity')
        if not isinstance(source_note_request_id,str) or not source_note_request_id:
            raise ValueError('kept owner source required')
        return self.admit(principal=principal,conversation_id=conversation_id,
                          note_request_id='service:'+operation_id,turn_request_id='wake:'+operation_id,
                          kind='lead_review',_service_source=source_note_request_id)

    # ── the queue (P2): waiting turns, sent strictly in order ─────────────────
    def enqueue(self, *, principal: str, conversation_id: str, note_request_id: str, turn_request_id: str,
                attachment_ids: list | None = None, topic_refs: list | None = None, send_now=False,
                first=False) -> Admission:
        """Record a typed turn as waiting (state queued), in order; at most QUEUE_MAX waiting (per chat under split
        admission, per owner otherwise).
        Nothing is dispatched here. An exact replay returns the same entry; a mismatch is refused.
        ``send_now`` puts it ahead and binds the reply to interrupt. ``first`` (a platform command sent with Send
        now) puts it ahead and binds nothing: the running reply is never stopped for it."""
        files, refs = self._validate(principal, conversation_id, note_request_id, turn_request_id, "typed",
                                     attachment_ids, topic_refs)
        with self._tx(principal) as cur:
            released = self._release_abandoned(cur, principal)
            self._expire_waiting(cur, principal)
            barrier = self._chat_barrier(cur, principal, conversation_id)
            known = self._existing(cur, principal, conversation_id, note_request_id, turn_request_id, "typed", files, refs)
            if known is not None:
                known.released, known.barrier = released, barrier
                return known
            if self.split:
                cur.execute("SELECT count(*) FROM guild.mc_turn_ledger WHERE principal = %s AND conversation_id = %s AND state = 'queued'",
                            (principal, conversation_id))
            else:
                cur.execute("SELECT count(*) FROM guild.mc_turn_ledger WHERE principal = %s AND state = 'queued'", (principal,))
            if int(cur.fetchone()[0]) >= QUEUE_MAX + int(send_now is True or first is True):
                return Admission("queue_full", released=released, barrier=barrier)
            cur.execute("INSERT INTO guild.mc_turn_ledger (principal, conversation_id, note_request_id, turn_request_id, "
                        "kind, attachment_ids, topic_refs, state, queued_at) "
                        "VALUES (%s, %s, %s, %s, 'typed', %s::jsonb, %s::jsonb, 'queued', now()) RETURNING " + _COLS,
                        (principal, conversation_id, note_request_id, turn_request_id, json.dumps(files), json.dumps(refs)))
            entry = _entry(cur.fetchone())
            if first is True:
                entry = self._prioritize(cur, principal, entry, interrupt=False)
            elif send_now is True:
                entry = self._prioritize(cur, principal, entry)
            admission = Admission("queued", entry=entry, position=self._position(cur, principal, entry["id"]),
                                  barrier=barrier, released=released)
        self._tell_waiting()
        return admission

    @staticmethod
    def _prioritize(cur, principal, entry, *, interrupt=True):
        # Bind only the typed claim visible at admission. A retry must never stop its successor.
        # interrupt=False (a platform command): ahead of the others, bound to no running reply.
        if (entry.get("outcome") or {}).get("send_now") or (entry.get("outcome") or {}).get("first"):
            return entry
        if not interrupt:
            cur.execute("UPDATE guild.mc_turn_ledger SET outcome = COALESCE(outcome, '{}'::jsonb) || '{\"first\": true}'::jsonb "
                        "WHERE id = %s AND principal = %s AND state = 'queued' RETURNING " + _COLS, (entry["id"], principal))
            return _entry(cur.fetchone())
        flags = {"send_now": True}
        cur.execute("SELECT id, note_request_id FROM guild.mc_turn_ledger WHERE principal = %s "
                    "AND conversation_id = %s AND state = 'claimed' AND kind = 'typed'",
                    (principal, entry["conversation_id"]))
        prior = cur.fetchone()
        if prior:
            flags.update(previous_id=int(prior[0]), previous_note=prior[1])
        cur.execute("UPDATE guild.mc_turn_ledger SET outcome = COALESCE(outcome, '{}'::jsonb) || %s::jsonb "
                    "WHERE id = %s AND principal = %s AND state = 'queued' RETURNING " + _COLS,
                    (json.dumps(flags), entry["id"], principal))
        return _entry(cur.fetchone())

    def promote(self, principal, ledger_id, *, interrupt=True):
        with self._tx(principal) as cur:
            self._release_abandoned(cur, principal)
            self._expire_waiting(cur, principal)
            cur.execute("SELECT " + _COLS + " FROM guild.mc_turn_ledger WHERE principal = %s "
                        "AND id = %s AND state = 'queued'", (principal, ledger_id))
            row = cur.fetchone()
            if not row:
                return None
            entry = self._prioritize(cur, principal, _entry(row), interrupt=interrupt)
            return entry, self._position(cur, principal, ledger_id)

    def claim_queued(self, principal: str, ledger_id: int, together=()) -> Admission:
        """Claim the owner's next waiting turn, only if it is this one and nothing is running or paused.

        ``together``: ledger ids of held lines to answer in the same turn. Only those that are the very next waiting
        entries, in that order, in the same conversation, typed, with no files or topic items and no Send now, are
        taken; the first that is not ends the list. Each one taken ends in state 'joined' and the claimed entry's
        outcome lists the notes of all its lines. The caller decides which lines are conversation; this method
        guarantees order and that no line is taken twice. If the store refuses the new state, the turn is claimed
        with its own line only."""
        if type(ledger_id) is not int or ledger_id <= 0:
            raise ValueError("ledger_id is required")
        together = list(together or ())[:JOIN_MAX]
        if any(type(i) is not int or i <= 0 for i in together):
            raise ValueError("together takes ledger ids")
        token = secrets.token_hex(16)
        try:
            with self._tx(principal) as cur:
                released = self._release_abandoned(cur, principal)
                self._expire_waiting(cur, principal)
                cur.execute("SELECT " + _COLS + " FROM guild.mc_turn_ledger WHERE id = %s AND principal = %s", (ledger_id, principal))
                row = cur.fetchone()
                if row is None or _entry(row)["state"] != "queued":
                    return Admission("gone", entry=_entry(row) if row else None, released=released)
                entry = _entry(row)
                barrier = self._chat_barrier(cur, principal, entry["conversation_id"])
                if barrier is not None:
                    return Admission("paused", barrier=barrier, released=released)
                active, waiting = self._schedule(cur, principal)
                if active and not self.split:
                    return Admission("busy", entry=active[0], released=released)
                blocked = self._blocked(active, entry["conversation_id"])
                if blocked:
                    return Admission("busy", entry=blocked, released=released)
                if self.split:
                    waiting = [w for w in waiting if w["conversation_id"] == entry["conversation_id"]]
                if not waiting or waiting[0]["id"] != ledger_id:
                    return Admission("not_next", entry=_entry(row), position=self._position(cur, principal, ledger_id),
                                     released=released)
                cur.execute("UPDATE guild.mc_turn_ledger SET state = 'claimed', claim_token = %s, "
                            "claim_generation = claim_generation + 1, claimed_by = %s, "
                            "lease_until = now() + make_interval(secs => %s), updated_at = now() "
                            "WHERE id = %s AND state = 'queued' RETURNING " + _COLS,
                            (token, self.worker, self.lease_s, ledger_id))
                row = cur.fetchone()
                if row is None:
                    return Admission("gone", released=released)
                entry = _entry(row)
                if together and not (entry.get("outcome") or {}).get("lines"):
                    entry = self._join(cur, principal, entry, waiting[1:], together)
                return Admission("claimed", entry=entry, claim=Claim(entry["id"], token, entry["claim_generation"]),
                                 released=released)
        except Exception as exc:
            if _claim_index_conflict(exc):
                return Admission("busy")
            raise

    @staticmethod
    def _join(cur, principal, head, after, together):
        """Give the claimed turn the held lines that follow it. Returns the turn's entry, with its lines if any
        were taken. All or nothing inside a savepoint: a store that refuses leaves the turn with its own line."""
        take = []
        for row, wanted in zip(after, together):
            if (row["id"] != wanted or row["conversation_id"] != head["conversation_id"] or row["kind"] != "typed"
                    or row["attachment_ids"] or row["topic_refs"] or (row.get("outcome") or {}).get("send_now")
                    or (row.get("outcome") or {}).get("first")):
                break
            take.append(row)
        if (not take or head["kind"] != "typed" or (head.get("outcome") or {}).get("send_now")
                or (head.get("outcome") or {}).get("first")):
            return head
        notes = [head["note_request_id"]] + [row["note_request_id"] for row in take]
        cur.execute("SAVEPOINT held_lines")
        try:
            cur.execute("UPDATE guild.mc_turn_ledger SET state = 'joined', updated_at = now(), "
                        "outcome = COALESCE(outcome, '{}'::jsonb) || %s::jsonb "
                        "WHERE principal = %s AND state = 'queued' AND id = ANY(%s) RETURNING id",
                        (json.dumps({"joined_to": head["id"]}), principal, [row["id"] for row in take]))
            if len(cur.fetchall()) != len(take):
                raise LookupError("a held line changed")
            cur.execute("UPDATE guild.mc_turn_ledger SET outcome = COALESCE(outcome, '{}'::jsonb) || %s::jsonb "
                        "WHERE id = %s AND state = 'claimed' RETURNING " + _COLS, (json.dumps({"lines": notes}), head["id"]))
            joined = _entry(cur.fetchone())
            cur.execute("RELEASE SAVEPOINT held_lines")
            return joined
        except Exception:
            cur.execute("ROLLBACK TO SAVEPOINT held_lines")
            return head

    def requeue(self, claim: Claim) -> bool:
        """A turn claimed FROM the queue was refused before anything was sent (MC unavailable, a
        transient store error): put it back at the head of the queue, same id and place, so no later
        message overtakes it. Only the current claim can; anything else returns False."""
        with self._tx() as cur:
            cur.execute("SELECT principal FROM guild.mc_turn_ledger WHERE id = %s", (claim.ledger_id,))
            row = cur.fetchone()
            if row is None:
                return False
        with self._tx(row[0]) as cur:
            cur.execute("UPDATE guild.mc_turn_ledger SET state = 'queued', claim_token = NULL, lease_until = NULL, "
                        "updated_at = now() WHERE id = %s AND state = 'claimed' AND claim_token = %s "
                        "AND claim_generation = %s AND queued_at IS NOT NULL RETURNING id",
                        (claim.ledger_id, claim.token, claim.generation))
            back = cur.fetchone() is not None
        if back:
            self._tell_waiting()
        return back

    def cancel(self, principal: str, ledger_id: int) -> dict:
        """Cancel a waiting turn. Anything already claimed, finished or unknown cannot be cancelled.
        Lines the turn had taken (it was claimed with them and put back) are held again, never left as taken."""
        if type(ledger_id) is not int or ledger_id <= 0:
            raise ValueError("ledger_id is required")
        with self._tx(principal) as cur:
            cur.execute("UPDATE guild.mc_turn_ledger SET state = 'cancelled', updated_at = now(), "
                        "outcome = CASE WHEN outcome IS NULL THEN NULL ELSE outcome - 'lines' END "
                        "WHERE id = %s AND principal = %s AND state = 'queued' RETURNING id", (ledger_id, principal))
            if cur.fetchone() is not None:
                # A turn that was put back with lines it had taken: he cancelled this one line. The others are
                # held again, each by itself and in its own place, and the cancelled entry lists no lines.
                cur.execute("UPDATE guild.mc_turn_ledger SET state = 'queued', updated_at = now(), "
                            "outcome = NULLIF(outcome - 'joined_to', '{}'::jsonb) "
                            "WHERE principal = %s AND state = 'joined' AND (outcome->>'joined_to')::bigint = %s RETURNING id",
                            (principal, ledger_id))
                released = [int(r[0]) for r in cur.fetchall()]
                row = None
            else:
                released = None
                cur.execute("SELECT state FROM guild.mc_turn_ledger WHERE id = %s AND principal = %s", (ledger_id, principal))
                row = cur.fetchone()
        if released is not None:
            if released:
                self._tell_waiting()
            return {"result": "cancelled", "ledger_id": ledger_id, **({"released": released} if released else {})}
        return {"result": "not_queued", "ledger_id": ledger_id, "state": row[0] if row else None}

    # ── while running ─────────────────────────────────────────────────────────
    def heartbeat(self, claim: Claim) -> bool:
        """Extend the lease; False when this claim no longer holds the turn (expired or finished)."""
        with self._tx() as cur:
            cur.execute("UPDATE guild.mc_turn_ledger SET lease_until = now() + make_interval(secs => %s), updated_at = now() "
                        "WHERE id = %s AND state = 'claimed' AND claim_token = %s AND claim_generation = %s "
                        "AND lease_until >= now() RETURNING id",
                        (self.lease_s, claim.ledger_id, claim.token, claim.generation))
            return cur.fetchone() is not None

    @contextmanager
    def held(self, claim: Claim, *, interval_s: float = HEARTBEAT_S):
        """Heartbeat in the background while the caller runs the turn."""
        stop = threading.Event()

        def beat():
            while not stop.wait(interval_s):
                try:
                    if not self.heartbeat(claim):
                        return
                except LedgerUnavailable:
                    continue
        thread = threading.Thread(target=beat, name=f"mc-ledger-{claim.ledger_id}", daemon=True)
        thread.start()
        try:
            yield
        finally:
            stop.set()

    def finish(self, claim: Claim, state: str, outcome: dict | None = None) -> bool:
        """Record the turn's outcome. Only the current claim can; a late finish after the lease was
        taken over changes nothing and returns False.

        not_sent: refused before anything was dispatched (no pause). failed or unknown: after
        dispatch, which pauses that conversation until an authenticated Continue."""
        if state not in FINISH_STATES:
            raise ValueError("unknown finish state")
        clean = _clean_outcome(outcome)
        if state == "cancelled" and not (clean.get("status") == "stopped" and
                clean.get("reason") == "owner_stop_acknowledged"):
            raise ValueError("a dispatched cancellation requires an acknowledged owner Stop")
        with self._tx() as cur:
            cur.execute("SELECT principal FROM guild.mc_turn_ledger WHERE id = %s", (claim.ledger_id,))
            row = cur.fetchone()
            if row is None:
                return False
        principal = row[0]
        with self._tx(principal) as cur:
            cur.execute("UPDATE guild.mc_turn_ledger SET state = %s, claim_token = NULL, lease_until = NULL, "
                        "updated_at = now(), outcome = COALESCE(outcome, '{}'::jsonb) || %s::jsonb "
                        "WHERE id = %s AND state = 'claimed' AND claim_token = %s AND claim_generation = %s "
                        "RETURNING " + _COLS, (state, json.dumps(clean), claim.ledger_id, claim.token, claim.generation))
            done = cur.fetchone()
            if done is None:
                return False
            entry = _entry(done)
            if state in ("failed", "unknown") and pauses(entry):
                cur.execute("INSERT INTO guild.mc_turn_barrier (principal, conversation_id, ledger_id, reason) "
                            "VALUES (%s, %s, %s, %s) ON CONFLICT (principal, conversation_id) DO NOTHING",
                            (principal, entry["conversation_id"], entry["id"], state))
            return True

    # ── a lost stream, settled on proof ───────────────────────────────────────
    def settle_unknown(self, *, principal: str, conversation_id: str, note_request_id: str, run_end) -> bool:
        """A turn whose stream was lost (its lease expired, e.g. a portal restart) is 'unknown': the run may still be
        working. It settles as 'failed' (the answer was not delivered) only on the runtime's signed end receipt for its
        exact bound run, verified against that runtime instance's registered key. ``run_end(run_id)`` fetches the
        receipt (the relay). No receipt, a bad one, or any doubt leaves the turn unknown. The owner's pause stays until
        his Continue; it now says the turn failed rather than that its outcome is unknown."""
        with self._tx(principal) as cur:
            cur.execute("""SELECT l.id, t.runtime_run_id, t.runtime_instance, t.runtime_agent, t.runtime_user, k.public_key
                FROM guild.mc_turn_ledger l
                JOIN guild.mc_tool_turns t ON t.ledger_id = l.id AND t.claim_generation = l.claim_generation
                LEFT JOIN guild.mc_runtime_proof_keys k ON k.instance_id = t.runtime_instance
                WHERE l.principal = %s AND l.conversation_id = %s AND l.note_request_id = %s
                  AND l.kind IN ('typed', 'voice') AND l.state = 'unknown' AND l.outcome->>'reason' = 'lease_expired'""",
                        (principal, conversation_id, note_request_id))
            row = cur.fetchone()
        if row is None or not row[1] or not row[5]:
            return False
        ledger_id, run, instance, agent, user, key = row
        try:
            receipt = run_end(run)
        except Exception:
            return False
        if not run_end_proved(receipt, run=run, instance=instance, agent=agent, user=user, public_key=key):
            return False
        with self._tx(principal) as cur:
            cur.execute("UPDATE guild.mc_turn_ledger SET state = 'failed', updated_at = now(), "
                        "outcome = COALESCE(outcome, '{}'::jsonb) || %s::jsonb WHERE id = %s AND state = 'unknown'",
                        (json.dumps({"status": "failed", "failure_class": "stream_lost_run_ended"}), ledger_id))
            if cur.rowcount != 1:
                return False
            cur.execute("UPDATE guild.mc_turn_barrier SET reason = 'failed' WHERE ledger_id = %s AND reason = 'unknown'",
                        (ledger_id,))
        return True

    # ── owner view and Continue ───────────────────────────────────────────────
    def status(self, principal: str, *, recent: int = 10, conversation_id: str | None = None) -> dict:
        """The owner's running entry, pause, waiting entries in order and most recent entries (content-free).

        When conversation_id is set, pause and queued are that chat only so a
        new chat is not held by another chat's failed turn or waiting notes.
        """
        with self._tx(principal) as cur:
            released = self._release_abandoned(cur, principal)
            self._expire_waiting(cur, principal)
            active, waiting = self._schedule(cur, principal)
            running = next((r for r in active if not self.split or r["kind"] != "lead_review"), None)
            if conversation_id:
                barrier = self._chat_barrier(cur, principal, conversation_id)
                waiting = [w for w in waiting if w["conversation_id"] == conversation_id]
                running = next((r for r in active if r["conversation_id"] == conversation_id
                                and (not self.split or r["kind"] != "lead_review")), None)
            else:
                barrier = self._chat_barrier(cur, principal)
            cur.execute("SELECT " + _COLS + " FROM guild.mc_turn_ledger WHERE principal = %s ORDER BY id DESC LIMIT %s",
                        (principal, max(1, min(int(recent), 50))))
            entries = [_entry(r) for r in cur.fetchall()]
        pair_view = {}
        if self.pair:
            # Return the eligible head only as a hint. claim_queued rechecks
            # capacity and priority under the owner lock after every poll.
            head = waiting[0] if waiting else None
            eligible = head and not barrier and not self._blocked(active, head["conversation_id"])
            pair_view = {"running_chats": active, "ready_id": head["id"] if eligible else None}
        return {"running": running, "pause": barrier, **pair_view,
                **({"reviewing": next((r for r in active if r["kind"] == "lead_review"), None)} if self.split else {}),
                "queued": waiting, "recent": entries, "released": released}

    def recorded(self, principal: str, note_request_id: str) -> dict | None:
        """The owner's entry for this kept note, or None if none was ever recorded. It reads only: it claims nothing."""
        with self._tx(principal) as cur:
            cur.execute("SELECT " + _COLS + " FROM guild.mc_turn_ledger WHERE principal = %s AND note_request_id = %s",
                        (principal, note_request_id))
            row = cur.fetchone()
        return _entry(row) if row else None

    def paused_entry(self, principal: str) -> dict | None:
        """The oldest pause's ledger entry (so a link can open that conversation), or None.
        Other chats stay sendable. Read-only: nothing is released, expired or lifted here (#690)."""
        with self._tx(principal) as cur:
            cur.execute("SELECT " + _COLS + " FROM guild.mc_turn_ledger WHERE principal = %s AND id = "
                        "(SELECT ledger_id FROM guild.mc_turn_barrier WHERE principal = %s ORDER BY created_at, ledger_id LIMIT 1)", (principal, principal))
            row = cur.fetchone()
        return _entry(row) if row else None

    def retry_after(self, principal: str, ledger_id: int) -> dict:
        """The owner retries the failed turn that paused this chat: it waits again, first, with the lines it took,
        and the pause is lifted, in one transaction (SPEC_CONFER_INFLIGHT_NOTES v0.8 section 4, item 6).

        Only a turn recorded 'failed' whose pause says 'failed'. A turn whose outcome is unknown may have run, or
        may still be running: it is refused ``unknown_outcome`` and is never sent again by the platform. Returns
        {"result": "retrying" | "not_paused" | "unknown_outcome", ...}; nothing changes unless "retrying"."""
        if type(ledger_id) is not int or ledger_id <= 0:
            raise ValueError("ledger_id is required")
        with self._tx(principal) as cur:
            cur.execute("SELECT reason FROM guild.mc_turn_barrier WHERE principal = %s AND ledger_id = %s FOR UPDATE",
                        (principal, ledger_id))
            pause = cur.fetchone()
            if pause is None:
                return {"result": "not_paused"}
            cur.execute("SELECT state, outcome, turn_request_id FROM guild.mc_turn_ledger WHERE principal = %s AND id = %s "
                        "FOR UPDATE", (principal, ledger_id))
            row = cur.fetchone()
            if pause[0] != "failed" or row is None or row[0] != "failed":
                return {"result": "unknown_outcome", "reason": pause[0]}
            before = _json(row[1]) or {}
            outcome = {**{k: before[k] for k in _RETRY_KEEPS if k in before},
                       "retry": True, "retries": int(before.get("retries") or 0) + 1}
            cur.execute("UPDATE guild.mc_turn_ledger SET state = 'queued', queued_at = now(), updated_at = now(), "
                        "outcome = %s::jsonb WHERE principal = %s AND id = %s AND state = 'failed'",
                        (json.dumps(outcome), principal, ledger_id))
            if cur.rowcount != 1:
                return {"result": "unknown_outcome", "reason": pause[0]}
            cur.execute("DELETE FROM guild.mc_turn_barrier WHERE principal = %s AND ledger_id = %s", (principal, ledger_id))
        self._tell_waiting()
        return {"result": "retrying", "ledger_id": ledger_id, "retries": outcome["retries"], "turn_request_id": row[2],
                "message": "Retrying the failed message first. The messages held behind it follow."}

    def continue_after(self, principal: str, ledger_id: int) -> dict:
        """Lift the pause that names this entry. Other chats were never held by it. The earlier
        work's outcome stays unknown: it may have run, or may still be running."""
        if type(ledger_id) is not int or ledger_id <= 0:
            raise ValueError("ledger_id is required")
        with self._tx(principal) as cur:
            cur.execute("DELETE FROM guild.mc_turn_barrier WHERE principal = %s AND ledger_id = %s RETURNING ledger_id, reason",
                        (principal, ledger_id))
            row = cur.fetchone()
        if row is None:
            return {"result": "not_paused"}
        self._tell_waiting()
        return {"result": "continued", "ledger_id": int(row[0]), "reason": row[1],
                "message": ("Continuing. The earlier message's outcome is still unknown: it may have run, "
                            "or may still be running.") if row[1] == "unknown" else "Continuing after the failed message."}


def run_end_proved(receipt, *, run, instance, agent, user, public_key) -> bool:
    """True only for the runtime's signed end receipt of exactly this run, instance, agent and runtime user."""
    from core.model_routes.runtime_proof import valid_receipt, verified
    return (valid_receipt(receipt) and receipt["run"] == run and receipt["instance"] == instance
            and receipt["agent"] == agent and receipt["session"] == f"agent:{agent}:openai-user:{user}"
            and verified(receipt, public_key))

