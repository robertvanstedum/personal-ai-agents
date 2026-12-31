"""The portal's side of the one waiting view (#788): its sources, Master Craftsman's per-turn block, and the signed
read Chief of Staff uses to get the same view.

    GET /internal/mc/v1/waiting          on MC's internal listener (port 5011), never on the browser portal
    X-CoS-Assertion: <assertion>         audience waiting-from-cos, subject service:cos, spent once

The portal can read every record except Chief of Staff's own saved-for-approval files, which live with her. It asks
her service for those (``GET /ui/pending-all`` on COS_BACKEND, read-only). When she asks the portal, she reads her own
files herself, so the portal leaves that source out (``?without=cos_saved``) and never calls back into her.

Off unless MINIMOI_OWNER_WAITING=1. Read-only throughout: nothing here approves, sends or changes a record.
"""
from __future__ import annotations

import logging
import os
from urllib.parse import quote

from core import owner_waiting as ow, side_by_side
from core.owner_waiting import agent_work

FLAG = "MINIMOI_OWNER_WAITING"
PATH = "/internal/mc/v1/waiting"
AUDIENCE = "waiting-from-cos"
SUBJECT = "service:cos"
HEADER = "X-CoS-Assertion"
COS_TIMEOUT = (1, 3)
_log = logging.getLogger("guild_ui.owner_waiting")


def enabled(environ) -> bool:
    return (environ or {}).get(FLAG) == "1"


def owner_of(environ) -> str:
    environ = environ or {}
    for key in ("MINIMOI_MC_TOOLS_PRINCIPAL", "MINIMOI_SUPERVISION_OWNER", "MINIMOI_LIBRARY_INTAKE_OWNER"):
        value = (environ.get(key) or "").strip()
        if value:
            return value
    return ""


def _mc_where(prefix):
    def where(conversation, rid=None):
        cid = ow.safe_id(conversation)
        if not cid:
            return "Master Craftsman's floor" + (f" (request {rid})" if rid else "")
        return f"Master Craftsman's chat {prefix}/guild/build?c={quote(cid, safe='')}"
    return where


def _cos_where(conversation):
    cid = ow.safe_id(conversation)
    return "Chief of Staff's chat /app/cos" + (f", conversation {cid}" if cid else "") + ": say yes there, or tap Approve"


# ── sources ──

def _ledger_root():
    from . import agent_ask
    svc = agent_ask.service()
    return getattr(svc, "root", None) if svc is not None else None


def read_mc_saved(prefix, root=None):
    from core.pending_actions.roots import mc_store
    root = root if root is not None else _ledger_root()
    store = mc_store(root)
    base = _mc_where(prefix)
    return ow.saved_for_approval(store.root if store else None, source="mc_saved", partner="Master Craftsman",
                                 where=lambda c: base(c) + ": say yes there, or tap Approve")


def read_cos_saved(environ, *, session=None, owner=""):
    """Her saved items, through her own read-only route. Not configured, unreachable or refused: unreadable."""
    import requests
    base = (os.environ.get("COS_BACKEND") or "").rstrip("/")
    if not base:
        raise ow.Unreadable("Chief of Staff's service is not configured here")
    headers = {"X-Minimoi-User-Tier": "owner", "X-Minimoi-Username": owner or "owner"}
    try:
        r = (session or requests).get(base + "/ui/pending-all", headers=headers, timeout=COS_TIMEOUT,
                                      allow_redirects=False)
    except requests.RequestException as exc:
        raise ow.Unreadable(f"Chief of Staff's service did not answer ({type(exc).__name__})") from exc
    if r.status_code != 200:
        raise ow.Unreadable(f"Chief of Staff's service answered HTTP {r.status_code}")
    body = r.json()
    if not body.get("available"):
        raise ow.Unreadable("Chief of Staff's saved items are not set up on her host")
    out = []
    for row in body.get("items") or []:
        out.append(ow.item("cos_saved", "Chief of Staff: " + str(row.get("label") or "item saved for approval"),
                           row.get("title"), row.get("created"), _cos_where(row.get("conversation")), row.get("id")))
    return out


def read_mc_proposals(environ, prefix):
    """Master Craftsman's live proposals (P-codes) waiting for the owner's yes. Off when his tools are off here."""
    from .mc_tools_wiring import settings
    cfg = settings(environ)
    if cfg is None:
        return []
    import psycopg2
    import psycopg2.extras
    conn = psycopg2.connect(cfg["dsn"], connect_timeout=3, options="-c statement_timeout=3000")
    try:
        with conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
            cur.execute("""SELECT code, kind, conversation_id, shown_text, created_at FROM guild.mc_tool_proposals
                WHERE principal_id=%s AND environment=%s AND state='pending' AND expires_at > clock_timestamp()
                ORDER BY created_at LIMIT 50""", (cfg["principal"], cfg["environment"]))
            rows = cur.fetchall()
    finally:
        conn.close()
    where = _mc_where(prefix)
    return [ow.item("mc_proposals", f"Master Craftsman proposal ({r['kind'].replace('_', ' ')})",
                    (r["shown_text"] or "").strip().splitlines()[0] if r["shown_text"] else "", r["created_at"],
                    f"say “yes {r['code']}” or “no {r['code']}” in {where(r['conversation_id'])}", r["code"])
            for r in rows]


def read_task_approvals(user=None):
    from . import tasks_owner_api
    res = tasks_owner_api.approvals_waiting(user)
    if res is None:                               # this host has no task service: nothing can wait there
        return []
    if not res.ok:
        raise ow.Unreadable(res.error or "task service could not be read")
    return [ow.item("task_proposals", "Task proposal" if r["kind"] == "proposal" else "Work card", r.get("text"),
                    r.get("at"), "the task view on Master Craftsman's floor" if r["kind"] == "proposal"
                    else "Chief of Staff's chat /app/cos (Actions)", r.get("id"))
            for r in res.data or []]


_SAVED = None


def use_saved_notices(environ):
    """For a process that is not the portal's own (the morning record's reading): the notices as the running service
    last saved them. Where notices are switched off nothing changes, and they are reported off."""
    global _SAVED
    from minimoi_portal.action_waiting.settings import Settings
    settings = Settings.from_environ(environ)
    if settings.enabled:
        from minimoi_portal.action_waiting.saved import Saved
        _SAVED = Saved(settings)


def read_notices():
    from minimoi_portal import action_waiting as notices
    from minimoi_portal.action_waiting import store as st, words
    svc = notices.current() or _SAVED
    if svc is None:
        raise ow.Unreadable("the notices service is off on this host")
    data = svc.store.read()
    coverage = svc.coverage_view()
    out = []
    for i in st.open_items(data):
        if words.for_information(i):
            continue
        stale = " (may be outdated)" if i.get("stale") or i.get("source_lost") else ""
        answer = words.answer(i).replace(" here", " in Master Craftsman's chat")
        out.append(ow.item("notices", words.headline(i) + stale, i.get("words") or "", i.get("opened_at"), answer,
                           i.get("code")))
    if coverage["unavailable"]:
        raise _Partial(out, "partly: " + ", ".join(coverage["unavailable"]) + " could not be read")
    return out


class _Partial(ow.Unreadable):
    """A source that read some items but not all: its items are kept AND it is named as incomplete."""

    def __init__(self, items, reason):
        super().__init__(reason)
        self.items = items


_WORKER_EVENTS = ("receipt", "progress", "result")


def agent_needs_you(root, *, where) -> list:
    """Open agent requests whose latest word from the worker is a question for the owner (needs-you). A later
    progress, receipt or result means the agent went on, so it no longer waits on him.

    Here, not in core/owner_waiting: the request ledger is a Guild backend module, and only the portal reads it."""
    if root is None:
        raise ow.Unreadable("not configured on this host")
    from core.agent_requests import ledger
    if not os.path.isdir(os.path.join(str(root), "requests")):
        if os.path.isdir(str(root)):
            return []
        raise ow.Unreadable("ledger folder not found")
    out = []
    for rid in ledger._all_ids(str(root)):
        doc = ledger.load(str(root), rid)
        if not doc or doc["closed"] is not None or doc["needs_you"] is None:
            continue
        asked = doc["needs_you"]
        after = False
        for ev in doc["events"]:
            if ev is asked:
                after = True
                continue
            if after and ev.get("kind") in _WORKER_EVENTS:
                break
        else:
            req = doc["request"]
            who = {"claude-code": "Claude Code", "codex": "Codex", "grok": "Grok"}.get(req.get("to"), "An agent")
            conversation = req.get("conversation_id")
            out.append(ow.item("agent_requests", f"{who} asks you", asked.get("text"), asked.get("at"),
                            where(conversation, rid), rid))
    return out


def read_agent_requests(prefix, root=None):
    root = root if root is not None else _ledger_root()
    return agent_needs_you(root, where=_mc_where(prefix))


_AGENT_NAMES = {"claude-code": "Claude Code", "codex": "Codex", "grok": "Grok"}


def read_send_cards(prefix, root=None):
    """Send cards (#618) waiting for the owner's yes, in every Master Craftsman chat (staging E2E, 4 Dec: a proposed
    send to Claude Code was not in the list). Read from the card files beside the request ledger."""
    root = root if root is not None else _ledger_root()
    if root is None:
        raise ow.Unreadable("not configured on this host")
    from .send_cards import Store
    try:
        pending = Store(str(root)).all_pending()
    except (OSError, ValueError) as exc:
        raise ow.Unreadable("a send-card file could not be read") from exc
    where = _mc_where(prefix)
    # #780 (G staging E2E, 5 Dec): a card the managed Claude Code can't do says so here too, so neither partner tells
    # the owner "reply yes" for a card that yes would only keep waiting.
    from .agent_ask import _Once, held_for_hands, managed_claude_code
    managed = _Once(lambda: managed_claude_code(str(root)))
    out = []
    for conversation, card in pending:
        code = card.get("id") if isinstance(card.get("id"), str) else "?"
        who = _AGENT_NAMES.get(card.get("to"), "an agent")
        held = held_for_hands(card.get("text") or "", card.get("to"), managed)
        if held:
            action = f"{where(conversation)}: {held} Reply no {code} to cancel it"
        else:
            action = f"{where(conversation)}: reply yes {code} to send it, or no {code} to cancel it"
        out.append(ow.item("send_cards", f"Send card {code} to {who}", card.get("text"), card.get("issued_at"),
                           action, code))
    return out


def read_work():
    """Delegated jobs and their runner, from the live record (core/owner_waiting/agent_work.py)."""
    import time
    from . import supervision
    if not os.environ.get("DATABASE_URL"):
        raise ow.Unreadable("no database is configured on this host")
    try:
        rows, runners = supervision.store().delegated_work(hours=agent_work.HOURS)
    except LookupError as exc:
        raise ow.Unreadable(str(exc)) from exc
    return agent_work.from_rows(rows, runners, time.time())


def view(environ, *, prefix="", user=None, without=(), cos_session=None, ledger_root=None):
    """The whole view as the portal can read it. ``without``: sources the caller reads itself. ``ledger_root``: the
    agent-request folder, given where no Guild request is bound (the internal listener); else read from the mount."""
    owner = owner_of(environ)
    if user is None:          # the configured owner identity, so the read never depends on a browser request (voice, workers)
        auth = ((environ or {}).get("MINIMOI_ROOMS_OWNER_AUTH_ID") or "").strip()
        user = {"auth_id": auth} if auth else None
    readers = [("mc_saved", lambda: read_mc_saved(prefix, ledger_root)),
               ("cos_saved", lambda: read_cos_saved(environ, session=cos_session, owner=owner)),
               ("mc_proposals", lambda: read_mc_proposals(environ, prefix)),
               ("task_proposals", lambda: read_task_approvals(user)),
               ("notices", read_notices),
               ("agent_requests", lambda: read_agent_requests(prefix, ledger_root)),
               ("send_cards", lambda: read_send_cards(prefix, ledger_root))]
    from . import escalations
    if escalations.on():
        readers.append(("escalations", lambda: escalations.for_owner(f"{prefix}/guild/threads")))
    readers = [(n, r) for n, r in readers if n not in without]
    partial = []

    def keep_partial(name, read):
        def run():
            try:
                return read()
            except _Partial as exc:
                partial.append(exc.items)
                raise
        return name, run
    # Side by side: each source is read by itself and names its own failure, so the order they finish in means nothing.
    work = side_by_side.start(lambda: agent_work.collect(read_work))
    started = [(n, side_by_side.start(r)) for n, r in (keep_partial(n, r) for n, r in readers)]
    got = ow.collect(started)
    for items in partial:
        got["items"].extend(items)
    got["items"].sort(key=lambda i: (i.get("since") is None, i.get("since") or 0))
    got["work"] = work()
    return got


# ── Master Craftsman's per-turn block ──

def context_block(principal, environ, *, prefix="", seen=None) -> str:
    """The owner's turn only, with the switch on. Never fails the turn: any error names the view itself as unreadable.
    ``seen``: a dict that gets the view under "view" (None when it failed), so the turn's current-state block counts from
    this one read; left empty where the view is off."""
    if not enabled(environ) or not principal or principal != owner_of(environ):
        return ""
    try:
        if seen is not None:
            seen["view"] = None
        got = view(environ, prefix=prefix)
        if seen is not None:
            seen["view"] = got
        return ow.block(got) + "\n\n" + agent_work.block(got["work"])
    except Exception as exc:  # noqa: BLE001
        _log.exception("owner waiting view failed")
        reason = f"the view failed ({type(exc).__name__})"
        return ow.block(ow.unreadable_view(list(ow.SOURCES), reason)) + "\n\n" + agent_work.block({"unreadable": reason})


def voice_summary(principal, environ, *, prefix="") -> str:
    if not enabled(environ) or not principal or principal != owner_of(environ):
        return ""
    try:
        return ow.summary(view(environ, prefix=prefix))
    except Exception as exc:  # noqa: BLE001
        return f"the waiting list could not be read ({type(exc).__name__}); do not say nothing is waiting."


def runner_summary(principal, environ, *, prefix="") -> str:
    """The silent Mac runner as its own part of the voice digest, so a long list cannot cut it off. Else ""."""
    if not enabled(environ) or not principal or principal != owner_of(environ):
        return ""
    return agent_work.silent_line(view(environ, prefix=prefix).get("work"), short=True)


# ── the signed read for Chief of Staff ──

def attach(listener, environ, *, prefix="", ledger_root=None):
    if not enabled(environ):
        return
    from flask import Response, jsonify, request
    from core import portal_assertion as PA
    state = environ.get("MINIMOI_MC_ROOMS_STATE_DIR") or ""
    if not state or not os.path.isabs(state):
        # Never stops MC's listener: without the route, Chief of Staff names the portal's sources as unreadable.
        _log.warning("owner waiting: MINIMOI_MC_ROOMS_STATE_DIR is not set; Chief of Staff's read is not mounted")
        return

    def endpoint():
        if request.headers.get("Origin"):
            return jsonify(error="invalid_request"), 400
        try:
            subject = PA.verify(request.headers.get(HEADER), PA.load_key(os.environ.get("PORTAL_COS_OWNER_KEY_FILE")),
                                audience=AUDIENCE, env=os.environ.get("PORTAL_COS_OWNER_ENV"), method=request.method,
                                target=PA.canonical_target(request.path, request.query_string), body=b"",
                                spend=PA.NonceFile(os.path.join(state, "cos_waiting_nonces.sqlite3")))
        except PA.Refused:
            return jsonify(error="unauthorized"), 401
        if subject != SUBJECT:
            return jsonify(error="unauthorized"), 401
        without = tuple(s for s in (request.args.get("without") or "").split(",") if s in ow.SOURCES)
        try:
            got = view(environ, prefix=prefix, without=without, ledger_root=ledger_root)
        except Exception as exc:  # noqa: BLE001
            _log.exception("owner waiting view failed for Chief of Staff")
            got = ow.unreadable_view([s for s in ow.SOURCES if s not in without],
                                     f"the view failed ({type(exc).__name__})")
        try:
            from . import current_state
            if current_state.enabled(environ):
                got["state"] = current_state.for_partner(environ)
        except Exception:  # noqa: BLE001 - the list still goes; she says that the state is not loaded
            _log.exception("the current state was not added for Chief of Staff")
        return Response(ow.to_json(got), mimetype="application/json", headers={"Cache-Control": "no-store"})

    listener.add_url_rule(PATH, "owner_waiting", endpoint, methods=["GET"])
