"""The bound CoS tool listener the agent's sealed plugin calls (F2 design v0.2 D3, v0.3; step 2).

    POST /internal/cos/v1/tools/<tool>
    Authorization: Bearer <listener credential>     the listener keeps only its SHA-256
    X-CoS-Session:   <ctx.sessionKey>                host context, never a model argument
    X-CoS-Agent:     <ctx.agentId>
    X-CoS-Run:       <OpenClaw run id>               sealed by the plugin's before_tool_call hook
    X-CoS-Tool-Call: <host tool-call id>             likewise
    X-CoS-Instance:  <the plugin's gateway-process id>
    body: {"arguments": {...}}

    POST /internal/cos/v1/instance                   the plugin announces its gateway process
    body: {"instance": "<32 hex>"}

    POST /internal/cos/v1/answer                     the plugin reports a run's final assistant step (its answer without narration)
    POST /internal/cos/v1/served                     the plugin reports the model call a run completed (provider, model, api),
    body: {"provider": "...", "model": "..."}        from the runtime's model_call_ended hook. Evidence only.

    POST /internal/cos/v1/native                     the plugin's hook reports one native write/edit/exec call in an
    body: {"tool": "...", "target": "..."}           owner turn, with the same sealed headers. Logged, never refused
                                                     (Robert, Q1); the answer never changes what the agent may do.

The listener credential authenticates the plugin, not a turn: identity comes only from resolving the sealed run and
call ids to a live binding (``domains/cos/binding.py``). Writes go to the actions tool v2 (``actions_v2.serve``),
which takes who, why, where and when from that binding; the store receipt is linked back to the call.

It runs inside cos-scheduler on its own port, published only on the agent network, never through the portal.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import time
from datetime import datetime, timezone

from flask import Flask, Response, g, jsonify, request
from werkzeug.exceptions import RequestEntityTooLarge

from domains.cos import action_log_tool
from domains.cos.binding import NotBound
from domains.cos.board_tool import MUTATIONS as board_mutations
from domains.cos.store import actions_v2

PREFIX = "/internal/cos/v1"
MAX_BODY = 16 * 1024
MAX_WORK_BODY = 128 * 1024  # Bounded Unicode JSON for 6000 chars + unresolved questions.
_DIGEST = re.compile(r"[0-9a-f]{64}")
_SESSION_KEY = re.compile(r"agent:(?P<agent>[a-z][a-z0-9-]{0,63}):openai-user:(?P<user>cos-confer:[0-9a-f]{32})")
STATUSES = ("done", "refused", "unknown")
_SERVED_FIELD = re.compile(r"[A-Za-z0-9._:/-]{1,80}")
# Per-turn admission limits for each bound tool (MC-equivalent defaults, design v0.1 §4).
# cos_tasks was 5 until #692: starting an initiative in one turn is find, list, file, sources, brief, status page and
# state, about nine calls, and the sixth was refused on its first live run (Dev, 27 Nov 2026).
# cos_send_telegram (#789): one send per message is kept by its delivery record; the limit only caps retries after a refusal.
# cos_shared_lookup was 5, like MC's, until the owner raised both on 1 January 2027: two documents in one message used them up.
LIMITS = {"cos_tutor": 5, "cos_actions": 20, "cos_tasks": 12, "cos_board": 20, "cos_send_to_mc": 3, "cos_send_telegram": 3,
          "cos_vault": 2, "cos_output": 5, "cos_shared_lookup": 10,
          "cos_curator": 5, "cos_business_mail": 12}
NATIVE_TOOLS = frozenset({"write", "edit", "exec", "apply_patch", "process"})
# What a spoken lookup's turn may do (Robert, 8 Nov: reads need no yes, writes still do): read only. Anything else on
# such a turn is refused before admission, so nothing changes and no quota is spent.
READ_OPERATIONS = {"cos_tasks": frozenset({"repository_catalog", "repository_list", "repository_read", "repository_receipt", "planning_read", "planning_receipt", "status", "helper_result", "work_find", "work_read", "initiative_list", "initiative_read", "initiative_find", "initiative_doc_read"}), "cos_actions": frozenset({"list", "get"}), "cos_board": frozenset({"read", "list", "result"}), "cos_vault": frozenset({"search"}), "cos_shared_lookup": frozenset({"lookup"}), "cos_business_mail": frozenset({"list", "search", "read"})}
READ_ONLY_REFUSAL = ("Robert asked by voice for a lookup only, so nothing was changed. Answer from what you can read, "
                     "and tell him that a change needs him to ask for it, so he can confirm it.")
# Every meeting is talk only (specs/mm13-path2.md section 3): the same reads, and nothing else.
MEETING_READ_ONLY_REFUSAL = ("Nothing is changed from a meeting, so nothing was done. Say in one sentence that actions are "
                             "confirmed in Robert's private chat with you, and that he can ask for it there.")
_log = logging.getLogger("cos_tools")


def _assurance_chat(binding, history_reader) -> bool:
    """A worker lookup may read only from the worker's own marked chat."""
    ref = binding.source_ref if isinstance(getattr(binding, "source_ref", None), dict) else {}
    cid = ref.get("conversation_id")
    if history_reader is None or not isinstance(cid, str) or not cid:
        return False
    try:
        chat = history_reader(cid)
    except Exception:
        return False
    return isinstance(chat, dict) and chat.get("conversation_id") == cid and chat.get("uat") is True


def _answer(status, code, message, data=None, http=200):
    body = {"status": status, "code": code, "message": message, "data": data or {}}
    encoded = json.dumps(body, ensure_ascii=False, separators=(",", ":"), default=str)
    if len(encoded.encode("utf-8")) > 64 * 1024:
        return jsonify(error="tool_result_too_large"), 500
    return Response(encoded, status=http, mimetype="application/json")


def _occurrence(wanted, offset, on_delivery=None, *, preview=False):
    """Read one original, waiting items or private recall previews under specs/partner-recall-p2.md."""
    from core import occurrences
    from core.occurrences import reading
    if not occurrences.enabled():
        return _answer("refused", "tool_unavailable", "The record of what happened is not connected here, so nothing was read.")
    number, listing = wanted
    try:
        record = occurrences.record()
        lines, facts = (reading.listed(record, "cos", listing, offset if type(offset) is int else 1,
                                       on_delivery=on_delivery, preview=preview) if listing else
                        reading.one(record, "cos", number, offset if type(offset) is int and offset > 0 else 0))
    except reading.NotVisible:  # A malformed result is unavailable, not proof of absence.
        if on_delivery is not None:
            on_delivery.clear()
        return _answer("refused", "not_found", reading.NOT_HERE)
    except Exception:
        if on_delivery is not None:
            on_delivery.clear()
        _log.exception("cos tool cos_shared_lookup: the record of what happened was not read")
        return _answer("unknown", "lookup_unavailable", "I could not read the record of what happened. That does not mean "
                                                        "nothing happened.")
    response = _answer("done", "ok", "\n".join(lines), facts)
    if on_delivery is not None and (not isinstance(response, Response) or response.status_code != 200):
        on_delivery.clear()
    return response


def _strict_json(raw: bytes):
    def pairs(items):
        out = {}
        for key, value in items:
            if key in out:
                raise ValueError("duplicate key")
            out[key] = value
        return out
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=pairs)
    except (ValueError, UnicodeError, RecursionError):
        return None


def session_user(session_key, agent_id, allowed_agents) -> str:
    """The adapter's session user from the host-supplied session key, or NotBound."""
    if not isinstance(session_key, str) or not isinstance(agent_id, str) or len(session_key) > 200:
        raise NotBound("session_invalid")
    m = _SESSION_KEY.fullmatch(session_key)
    if m is None or m.group("agent") != agent_id or agent_id not in allowed_agents:
        raise NotBound("session_invalid")
    return m.group("user")


def _actions_done(body: dict) -> str:
    """The answer line for an accepted Actions write: what was kept, in words she can repeat (#664)."""
    line = "Done."
    detail = body.get("detail") or {}
    if detail.get("state") == "kept":
        line += " The detail is kept as the item's first comment."
    elif detail.get("state") == "not_kept":
        line += " The item is saved; the detail is not. Add it with comment."
    reminder = body.get("reminder") or {}
    if reminder.get("state") == "set":
        line += f" A reminder is set for the morning of {reminder['on']}."
    elif reminder.get("state") == "due_today":
        line += " It is due today, so no reminder was set."
    elif reminder.get("state") == "comes_today":
        line += " It is due today; the notice comes to him today."
    elif reminder.get("state") == "withdrawn":
        line += " Its reminder is withdrawn."
    elif reminder.get("state") == "not_set":
        line += " No reminder could be set; tell Robert."
    if body.get("kept_in") == "action_log":
        line += " It is on Robert's Action Log."
    return line


def create_app(*, bindings, writer, token_sha256: str, allowed_agents=("cos-agent-a", "cos-meeting"),
               wait_s: float | None = None, task_tools=None, board_tool=None, mc_send=None,
               telegram_send=None, due_reminders=None, vault=None, own_action=None, restarted=None,
               meeting_open=None, output_sink=None, action_log=None, tutor_tool=None,
               connect_tutor=None, curator_save=None, history_reader=None, business_mail=None) -> Flask:
    """``task_tools`` (``domains.cos.task_tools.CosTaskTools``) serves ``cos_tasks`` and ``board_tool``
    (``domains.cos.board_tool.CosBoardTool``) serves ``cos_board``; ``mc_send`` (``domains.cos.mc_send.CosMcSend``) serves
    ``cos_send_to_mc``; ``telegram_send`` (``domains.cos.telegram_send.CosTelegramSend``) serves ``cos_send_telegram``
    (#789); None: that tool is refused. ``due_reminders`` (``domains.cos.follow_up_due.sync``) keeps a dated Actions
    item's one reminder (#664); None: no reminders are kept. ``vault`` (``domains.cos.vault_context.CosVault``) serves
    ``cos_vault`` (#841); None: refused. ``restarted()`` hears of each new agent process (#851).
    ``meeting_open(binding)``: the meeting still runs, with nobody in it from outside the owner's own team; None: no meeting gets passages.
    ``action_log`` (specs/action-log.md) is given while the Action Log is on: it returns CoS's seat client, or None when
    that is not configured. ``cos_actions`` is then served only from the Action Log, and ``due_reminders`` is not used:
    the task service keeps the reminder. None: ``cos_actions`` keeps the CoS store, as before.
    ``connect_tutor(app)`` returns ``tutor_tool`` and adds the tutors' question about a save to this app. It belongs here:
    this server answers many requests at once, while CoS's own holds its one place for the whole of a spoken turn."""
    if type(token_sha256) is not str or not _DIGEST.fullmatch(token_sha256):
        raise ValueError("cos_tools_listener_config_invalid")
    if bindings.environment != writer.environment:
        raise ValueError("cos_tools_listener_environment_mismatch")
    allowed = tuple(allowed_agents)
    app = Flask(__name__)
    app.config["MAX_CONTENT_LENGTH"] = MAX_WORK_BODY
    if connect_tutor is not None:
        tutor_tool = connect_tutor(app)

    @app.before_request
    def bound_work_body():
        if request.path.startswith('/internal/domain-api/'):
            return None                     # the signed door reads and bounds this body itself; reading it here would empty it
        raw = request.get_data(cache=True)
        if len(raw) <= MAX_BODY:
            return None
        if request.path == PREFIX + '/answer':
            return None                     # a long final answer, up to MAX_WORK_BODY; its own route bounds the text
        if request.path != '/internal/cos/v1/tools/cos_tasks':
            raise RequestEntityTooLarge()
        try:
            body = json.loads(raw)
            if not isinstance(body, dict) or not isinstance(body.get("arguments"), dict) or body["arguments"].get("operation") not in ("work_save", "repository_save", "planning_create", "planning_update"):
                raise RequestEntityTooLarge()
        except (ValueError, UnicodeError, RecursionError):
            raise RequestEntityTooLarge()
        return None

    @app.after_request
    def noted(response):
        """The cube's turn record: this call belonged to a turn. Read from the answer that is sent; never changes it."""
        call = g.pop("turn_call", None)
        if call is not None:
            from core.cube import turns
            turns.called("cos", *call[:3], response.get_json(silent=True), call[3])
        return response

    @app.errorhandler(RequestEntityTooLarge)
    def too_large(_error):
        return jsonify(error="tool_request_too_large"), 413

    def authorized():
        header = request.headers.get("Authorization", "")
        presented = header[7:] if header.startswith("Bearer ") else ""
        return 32 <= len(presented) <= 256 and secrets.compare_digest(
            hashlib.sha256(presented.encode("utf-8")).hexdigest(), token_sha256)

    def sealed():
        h = request.headers
        return dict(session_key=h.get("X-CoS-Session", ""), agent_id=h.get("X-CoS-Agent", ""),
                    run_id=h.get("X-CoS-Run") or None, tool_call_id=h.get("X-CoS-Tool-Call") or None,
                    instance_id=h.get("X-CoS-Instance") or None)

    def preflight():
        if not authorized():
            return None, (jsonify(error="tool_unauthorized"), 401)
        if request.mimetype != "application/json":
            return None, (jsonify(error="json_required"), 415)
        body = _strict_json(request.get_data(cache=False))
        if type(body) is not dict:
            return None, (jsonify(error="tool_request_invalid"), 400)
        return body, None

    @app.post(PREFIX + "/instance")
    def instance():
        body, refused = preflight()
        if refused:
            return refused
        if set(body) - {"instance", "public_key"} or type(body.get("instance")) is not str:
            return jsonify(error="tool_request_invalid"), 400
        try:
            new = bindings.register_instance(body["instance"], **({"public_key": body["public_key"]} if "public_key" in body else {}))
        except NotBound as exc:
            return jsonify(error=exc.code), 409
        if new and restarted is not None:
            restarted()
        return jsonify(status="recorded")

    @app.post(PREFIX + "/terminal")
    def terminal():
        body, refused = preflight()
        if refused:
            return refused
        ids = sealed()
        from core.model_routes.runtime_proof import valid_receipt
        if (not valid_receipt(body) or any(body[k] != ids[v] for k, v in
                (("run", "run_id"), ("instance", "instance_id"), ("agent", "agent_id"), ("session", "session_key")))):
            return jsonify(error="terminal_invalid"), 400
        try:
            kept = bindings.record_terminal(body)
        except NotBound:
            return jsonify(error="terminal_not_bound"), 409
        return jsonify(status="kept" if kept else "refused"), 200 if kept else 409

    @app.post(PREFIX + "/served")
    def served():
        body, refused = preflight()
        if refused:
            return refused
        if set(body) - {"provider", "model", "api", "harness", "trace"} or ("trace" in body and not (
                type(body["trace"]) is str and re.fullmatch(r"[0-9a-f]{32}", body["trace"]))) or not all(
                type(v) is str and _SERVED_FIELD.fullmatch(v) for v in body.values()) or not {"provider", "model"} <= set(body):
            return jsonify(error="tool_request_invalid"), 400
        try:
            known = bindings.record_served(run_id=sealed()["run_id"], fields=body)
        except Exception:
            _log.exception("cos served evidence: not kept")
            return jsonify(status="not_kept"), 503
        return jsonify(status="kept" if known else "ignored")

    @app.post(PREFIX + "/answer")
    def answer():
        """The run's final assistant step, from the plugin's agent_end hook (only where it has conversation access)."""
        body, refused = preflight()
        if refused:
            return refused
        if set(body) != {"text"} or type(body["text"]) is not str or not body["text"].strip() or len(body["text"]) > 40_000:
            return jsonify(error="tool_request_invalid"), 400
        try:
            known = bindings.record_answer(run_id=sealed()["run_id"], text=body["text"])
        except Exception:
            _log.exception("cos run answer: not kept")
            return jsonify(status="not_kept"), 503
        return jsonify(status="kept" if known else "ignored")

    @app.post(PREFIX + "/native")
    def native():
        body, refused = preflight()
        if refused:
            return refused
        if set(body) - {"tool", "target"} or type(body.get("tool")) is not str:
            return jsonify(error="tool_request_invalid"), 400
        ids = sealed()
        # A draft mark does not stop this call. The plugin reports it and lets it run (Q1).
        try:
            bound = bindings.log_native(run_id=ids["run_id"], tool_call_id=ids["tool_call_id"],
                                        tool=body["tool"] if body["tool"] in NATIVE_TOOLS else "other:" + body["tool"][:48],
                                        target=body.get("target") if isinstance(body.get("target"), str) else None)
        except Exception:
            _log.exception("cos native call: not logged")
            return jsonify(status="not_logged"), 503
        return jsonify(status="logged", bound=bound)

    @app.post(PREFIX + "/tools/<name>")
    def call(name):
        began = datetime.now(timezone.utc)
        body, refused = preflight()
        if refused:
            return refused
        if set(body) != {"arguments"} or type(body["arguments"]) is not dict:
            return jsonify(error="tool_request_invalid"), 400
        if name not in LIMITS:
            return _answer("refused", "tool_unknown", "That tool is not served here, so nothing was done.")
        if name == "cos_tutor" and tutor_tool is None:
            return _answer("refused", "tool_unavailable", "Tutor access is unavailable.")
        if name == "cos_output" and (output_sink is None or bindings.environment != "dev"):
            return _answer("refused", "tool_unavailable", "File delivery is unavailable.")
        if name == "cos_tasks" and task_tools is None:
            return _answer("refused", "tool_unavailable", "Task tracking is not connected here, so nothing was done.")
        if name == "cos_board" and board_tool is None:
            return _answer("refused", "tool_unavailable", "The Board is not connected here, so nothing was done.")
        if name == "cos_send_to_mc" and mc_send is None:
            return _answer("refused", "tool_unavailable", "Sending to MC is switched off here, so nothing was sent.")
        if name == "cos_send_telegram" and telegram_send is None:
            return _answer("refused", "tool_unavailable", "Not sent: Telegram is not set up on this host.")
        if name == "cos_curator" and curator_save is None:
            return _answer("refused", "tool_unavailable", "Saving to Curator is switched off here, so nothing was saved.")
        if name == "cos_business_mail" and business_mail is None:
            return _answer("refused", "tool_unavailable", "The business mailbox is not connected here, so nothing was read.")
        if name == "cos_vault" and vault is None:
            return _answer("refused", "tool_unavailable", "The Vault is not connected here, so nothing was searched.")
        if name == "cos_shared_lookup":
            from core.shared_files.host_inject import enabled as planning_enabled
            from core.shared_files.host_working import enabled as working_enabled
            if not planning_enabled() and not working_enabled():
                return _answer("refused", "tool_unavailable", "Planning lookup is not connected here, so nothing was read.")
        ids = sealed()
        try:
            user = session_user(ids["session_key"], ids["agent_id"], allowed)
            kwargs = {} if wait_s is None else {"wait_s": wait_s}
            binding = bindings.resolve(run_id=ids["run_id"], tool_call_id=ids["tool_call_id"],
                                       instance_id=ids["instance_id"], agent_id=ids["agent_id"],
                                       session_user=user, **kwargs)
            args = dict(body["arguments"])
            g.turn_call = (binding.turn_id, name, dict(args), began)
            if name == "cos_shared_lookup":
                op = args.get("operation", "lookup")
            else:
                op = args.pop("operation", None)
            if not isinstance(op, str):
                return _answer("refused", "arguments_invalid", "Name the operation, so nothing was done.")
            if binding.origin == "assurance" and name != "cos_shared_lookup":
                return _answer("refused", "read_only",
                               "This turn may look up files and records only. Nothing was changed.")
            if (binding.read_only or binding.scope == "meeting") and op not in READ_OPERATIONS.get(name, ()):
                _log.info("cos tool %s refused: read_only (%s)", name, op[:24])
                return _answer("refused", "read_only",
                               MEETING_READ_ONLY_REFUSAL if binding.scope == "meeting" else READ_ONLY_REFUSAL)
            from core.pending_actions.draft import REFUSAL as draft_refusal
            from core.pending_actions.draft import refused as draft_refused
            from core.pending_actions.draft import turn_marked, run_blocked
            if name in ("cos_output", "cos_tutor") and (turn_marked(binding.turn_id) or run_blocked(ids["run_id"])):
                return _answer("refused", "draft", draft_refusal)
            if draft_refused(name, op, turn_id=binding.turn_id, run_id=ids["run_id"]):
                _log.info("cos tool %s refused: draft (%s)", name, op[:24])
                return _answer("refused", "draft", draft_refusal)
            if name != "cos_shared_lookup":
                bound_call = bindings.admit(binding, tool=name, tool_call_id=ids["tool_call_id"],
                                            instance_id=ids["instance_id"], session_user=user, limit=LIMITS[name])
        except NotBound as exc:
            _log.info("cos tool %s refused: %s", name, exc.code)
            if name == "cos_tutor" and exc.code != "quota_exceeded":
                from core.domain_operations.partner_tutor import TURN_ENDED
                return _answer("refused", exc.code, TURN_ENDED)
            return _answer("refused", exc.code, "This call does not belong to a live CoS turn, so nothing was done.")
        if name == "cos_shared_lookup":
            # Central information flow, step 0 (INIT-2026-0038): open "o-<number>" reads one occurrence whole, and
            # open "o-unshown" lists what arrived and was not shown. Until the stream is on the work-thread log this
            # lookup also finds earlier work by o-recent and o-find. These reads require her own owner turn.
            from core.occurrences.reading import Follow, Pending, parse as occurrence_reference
            wanted = occurrence_reference(args.get("open"))
            if wanted is not None:
                worker_read = (getattr(binding, "origin", None) == "assurance" and binding.read_only
                               and getattr(binding, "scope", None) == "owner")
                if (op != "lookup" or set(args) - {"operation", "open", "offset"}
                        or not ((getattr(binding, "origin", None) == "owner" and getattr(binding, "scope", None) == "owner")
                                or worker_read)):
                    return _answer("refused", "lookup_denied", "The record was not read: this is for Robert's own turns, "
                                                               "with open and, for a long one, offset.")
                offset = args.get("offset", 0)
                if type(offset) is not int or not 0 <= offset <= (999999 if isinstance(wanted[0], (str, Follow, Pending)) else 10000000):
                    return _answer("refused", "arguments_invalid", "Give a valid offset. Nothing was read.")
            from core.shared_files.host_inject import adapter as planning_adapter, journal as planning_journal, kwargs as planning_kwargs
            from core.shared_files.host_lookup import cos_lookup, cos_record_lookup
            from core.shared_files.host_working import enabled as working_enabled, working as working_files
            from core.shared_files.working_view import NotCurrent, Unavailable
            # Issue 977: "find" and "open" read the owner's working files; "planning" + "view" stay the sealed lookup.
            from core.shared_files.host_working import shape as lookup_shape
            try:
                wants_working = lookup_shape(args) == "working"
            except ValueError:
                return _answer("refused", "arguments_invalid",
                               "Give find, or open (with offset), or a planning id and view, so nothing was read.")
            if wanted is None and not (working_enabled() if wants_working else planning_enabled()):
                return _answer("refused", "tool_unavailable",
                               "Working files are not connected here, so nothing was read." if wants_working
                               else "The sealed Planning lookup is not connected here, so nothing was read.")
            try:
                headers = dict(run_id=ids["run_id"], tool_call_id=ids["tool_call_id"],
                               instance_id=ids["instance_id"], agent_id=ids["agent_id"], session_user=user)
                if wanted is not None:
                    def read_bound(pending):
                        # A source reference belongs to the binding. A missing history record cannot clear the queue.
                        ref = binding.source_ref
                        preview = False
                        if wanted[1] and ref is not None:
                            try:
                                cid = ref["conversation_id"]
                                chat = history_reader(cid)
                                preview = not (isinstance(cid, str) and cid and isinstance(chat, dict)
                                               and chat.get("conversation_id") == cid and not chat.get("uat"))
                            except Exception:
                                preview = True
                        if binding.origin == "assurance":
                            preview = True
                            if not _assurance_chat(binding, history_reader):
                                raise PermissionError
                        return _occurrence(wanted, offset, pending, preview=preview)
                    return cos_record_lookup(bindings, headers, LIMITS[name], planning_journal(), read_bound)
                sealed_on = not wants_working
                if binding.origin == "assurance" and not _assurance_chat(binding, history_reader):
                    return _answer("refused", "lookup_denied", "The lookup was refused, so nothing was read.")
                grant = binding.principal
                if binding.origin == "assurance":
                    grant = (os.environ.get("MINIMOI_ASSURANCE_OWNER") or "").strip()
                    if not grant:
                        return _answer("refused", "lookup_denied", "The lookup was refused, so nothing was read.")
                hits = cos_lookup(
                    planning_adapter(grant) if sealed_on else None,
                    bindings, headers,
                    lambda b: getattr(b, "scope", None) == "owner" and (
                        getattr(b, "origin", None) == "owner"
                        or (getattr(b, "origin", None) == "assurance" and getattr(b, "read_only", False))),
                    LIMITS[name],
                    {key: args[key] for key in ("planning", "view", "find", "open", "offset") if key in args},
                    calls=planning_journal(),
                    deliver=lambda _binding, result: result,
                    working=working_files() if wants_working else None,
                    grant_principal=grant,
                    **(planning_kwargs() if sealed_on else {}),
                )
            except NotBound as exc:
                # The turn's limit, or a turn that ended meanwhile: a plain refusal she can act on. It used to fall
                # through to "could not confirm, tell Robert", with an error in the log, for an ordinary limit.
                _log.info("cos tool cos_shared_lookup refused: %s", exc.code)
                if exc.code == "quota_exceeded":
                    return _answer("refused", "quota_exceeded",
                                   "Nothing was read: this was more than the %d lookups one reply may make. Answer from "
                                   "what you have read, and say what you have not read yet." % LIMITS[name])
                if wanted is not None:
                    return _answer("refused", exc.code, "The CoS turn is no longer live. No record was returned.")
                return _answer("refused", exc.code, "This call does not belong to a live CoS turn, so nothing was read.")
            except PermissionError:
                return _answer("refused", "lookup_denied", "The lookup was refused, so nothing was read.")
            except NotCurrent:
                return _answer("refused", "not_a_current_file",
                               "That is not a current working file in the copy I checked. Find it again; "
                               "it may have changed or may not be a readable format.")
            except Unavailable:
                return _answer("refused", "lookup_unavailable",
                               "I could not check the working files: no verified copy is available here. "
                               "This does not mean the file does not exist.")
            except LookupError:
                return _answer("refused", "lookup_unavailable", "That Planning view is not available.")
            except ValueError:
                return _answer("refused", "arguments_invalid",
                               "Give find, or open (with offset), or a planning id and view, so nothing was read.")
            except Exception:
                _log.exception("cos tool cos_shared_lookup: outcome unconfirmed")
                return _answer("unknown", "tool_outcome_unconfirmed",
                               "CoS could not confirm the Planning lookup. Do not repeat it; tell Robert.")
            if wants_working:
                return _answer("done", "ok", "Working files lookup complete.", hits)
            rows = [{"source": hit.source, "version": hit.version, "revision": hit.revision,
                     "checked": hit.checked, "topic": hit.topic}
                    for hit in hits]
            return _answer("done", "ok", "Planning lookup complete.", {"hits": rows})
        if name == "cos_output":
            if op != "stage" or binding.agent_entry != "cos-agent-a" or binding.scope != "owner":
                _log.info("cos tool cos_output refused: op=%s entry=%s scope=%s",
                          op, binding.agent_entry, binding.scope)
                return _answer("refused", "output_denied", "File refused.")
            try:
                output_sink.write(binding, dict(ids, session_user=user), args)
            except (PermissionError, ValueError, NotBound) as exc:
                _log.info("cos tool cos_output refused: %s owner_request_id=%s",
                          type(exc).__name__, bool(binding.owner_request_id))
                return _answer("refused", "output_denied", "File refused.")
            except Exception:
                return _answer("unknown", "output_unknown", "File status unknown. Do not repeat.")
            return _answer("done", "output_staged", "File staged. Delivery is pending.")
        # INIT-2026-0036 Language. Never hold the binding database across a tutor call.
        if name == "cos_tutor":
            from core.domain_operations.partner_tutor import TURN_ENDED, after_turn
            out = None
            try:
                def live():
                    return bindings.hold_live(binding, tool_call_id=ids["tool_call_id"],
                                              instance_id=ids["instance_id"], session_user=user)

                def dispatch(_identity, send):
                    with live():
                        pass
                    return send(False)

                out = tutor_tool.serve("cos", binding, op, args, dispatch=dispatch)
                # Before the turn is checked again: a made save is recorded even when the owner has stopped the turn.
                if op == "save" and out["status"] == "done":
                    receipt = out["data"]["receipt"]
                    bindings.record_receipt(binding, ids["tool_call_id"], command_id=receipt["operation_id"],
                                            receipt_id=receipt["target_ref"])
                with live():
                    return _answer(**out)
            except NotBound as exc:
                ended = out and after_turn(op, out)
                return _answer(**ended) if ended else _answer("refused", exc.code, TURN_ENDED)
        if name == "cos_curator":
            out = None
            try:
                def live():
                    return bindings.hold_live(binding, tool_call_id=ids["tool_call_id"],
                                              instance_id=ids["instance_id"], session_user=user)
                out = curator_save.serve(binding, op, args, live=live)
                if out["status"] == "done":
                    bindings.record_receipt(binding, ids["tool_call_id"], command_id=out["data"]["operation_id"],
                                            receipt_id="curator:" + str(out["data"]["article_id"]))
                with live():
                    return _answer(**out)
            except NotBound as exc:
                if out is None or out["status"] == "refused":
                    return _answer("refused", exc.code, "This turn has ended, so nothing was sent to Curator.")
                return _answer(out["status"], out["code"], "This turn had ended. " + out["message"])
            except Exception:
                _log.exception("cos tool cos_curator: outcome unconfirmed")
                return _answer("unknown", "tool_outcome_unconfirmed",
                               "CoS could not confirm the save to Curator. Tell Robert to look in the Library.")
        if name == "cos_tasks":
            try:
                if op in ("repository_save", "work_save", "planning_create", "planning_update"):
                    with bindings.hold_live(binding, tool_call_id=ids["tool_call_id"],
                                            instance_id=ids["instance_id"], session_user=user):
                        out = task_tools.serve(binding, op, args)
                else:
                    out = task_tools.serve(binding, op, args)
            except Exception:
                _log.exception("cos tool cos_tasks: outcome unconfirmed")
                return _answer("unknown", "tool_outcome_unconfirmed",
                               "CoS could not confirm what happened. Do not repeat it; tell Robert.")
            if out["status"] == 200:
                return _answer("done", "ok", out["body"].get("message", "Done."), out["body"])
            if out["status"] == 503 or out["body"].get("committed") is True:
                code = str(out["body"].get("error") or "work_outcome_unconfirmed")
                return _answer("unknown", code, out["body"].get("message") or "The save is not fully verified. Reconcile the canonical artifact before another write.", out["body"])
            # A definite refusal says so plainly: "Nothing was saved: ..." (Lane G change 6), never "not verified".
            return _answer("refused", str(out["body"].get("error", "refused")), out["body"].get("message") or "Nothing was recorded.", out["body"])
        if name == "cos_send_to_mc":
            try:
                out = mc_send.serve(binding, op, args)
            except Exception:
                _log.exception("cos tool cos_send_to_mc: outcome unconfirmed")
                return _answer("unknown", "tool_outcome_unconfirmed",
                               "CoS could not confirm whether MC received it. Do not repeat it; tell Robert it is unknown.")
            answer = out["body"]
            if out["status"] == 200:
                return _answer("done", "sent", answer["message"], answer)
            if answer.get("state") == "unknown":
                return _answer("unknown", "outcome_unknown", answer["message"], answer)
            return _answer("refused", str(answer.get("error", "refused")), answer.get("message", "Nothing was sent."), answer)
        if name == "cos_send_telegram":
            try:
                out = telegram_send.serve(binding, op, args)
            except Exception:
                _log.exception("cos tool cos_send_telegram: outcome unconfirmed")
                return _answer("unknown", "outcome_unknown", "Not confirmed: it may have reached your Telegram. "
                               "It was not sent again. Tell Robert exactly that.")
            receipt = out["body"]
            # His receipt in the chat (#789): she repeats this line as it is.
            line = receipt["message"] + " Tell Robert this line as it is."
            return _answer({"sent": "done"}.get(out["status"], out["status"]), str(receipt.get("code", "refused")),
                           line, receipt)
        if name == "cos_vault":
            started = time.monotonic()
            try:
                out = vault.serve(binding, op, args, call_id=bound_call.call_id)
            except Exception as exc:
                _log.error("cos tool cos_vault failed: %s", type(exc).__name__)     # never the error's words
                out = {"status": "refused", "code": "vault_unavailable", "data": {},
                       "message": "The Vault could not be read. Say that; do not say that nothing was found."}
            if binding.scope == "meeting" and out["status"] == "done" and not (meeting_open and meeting_open(binding)):
                # Someone joined, or the meeting ended, while the search ran: its passages stay out of the room. Asked now,
                # because the turn's own watch looks only once a second.
                out = {"status": "refused", "code": "meeting_changed", "data": {},
                       "message": "This meeting changed during the search, so its result was dropped. Nothing is known "
                                  "about what the Vault holds."}
            _log.info("cos_vault turn=%s code=%s ms=%d", binding.turn_id, out["code"],
                      round((time.monotonic() - started) * 1000))
            return _answer(out["status"], out["code"], out["message"], out["data"])
        if name == "cos_business_mail":
            try:
                out = business_mail.serve(binding, op, args)
                # The read can take a while. A turn that was stopped meanwhile gets none of the mail.
                with bindings.hold_live(binding, tool_call_id=ids["tool_call_id"], instance_id=ids["instance_id"], session_user=user):
                    return _answer(**out)
            except NotBound as exc:
                return _answer("refused", exc.code, "This turn has ended, so its mail was dropped.")
            except Exception as exc:
                _log.error("cos tool cos_business_mail failed: %s", type(exc).__name__)     # never the error's words
                return _answer("refused", "mail_unavailable", "The business mailbox could not be read. Say that; do not say "
                                                              "that there is no mail.")
        if name == "cos_board":
            try:
                out = board_tool.serve(bound_call, op, args)
            except Exception:
                _log.exception("cos tool cos_board: outcome unconfirmed")
                return _answer("unknown", "tool_outcome_unconfirmed",
                               "CoS could not confirm what happened. Do not repeat it; read the result first.")
            body, outcome = out["body"], out["outcome"]
            if out["status"] != 200:
                return _answer("refused", str(body.get("error", "refused")), "Nothing was sent to the Board.", body)
            receipt = body.get("receipt") if isinstance(body.get("receipt"), dict) else None
            if op in board_mutations and outcome == "done" and receipt and receipt.get("target_ref"):
                # Only a verified write links the call to the note; refusals and doubt never replace that link.
                try:
                    bindings.record_receipt(binding, ids["tool_call_id"], command_id=body["operation_id"],
                                            receipt_id=str(receipt["target_ref"]))
                except Exception:
                    _log.exception("cos tool cos_board: receipt link not recorded")
            code = body.get("code") or ("verified" if outcome == "done" and op in board_mutations else "ok")
            return _answer(outcome, str(code), "Board answer. Report saved only when state is verified.", body)
        try:
            if action_log is not None:
                out = action_log_tool.serve(action_log(), bound_call, op, args)
            else:
                out = actions_v2.serve(writer, bound_call, op, args, remind=due_reminders)
            result = out["body"].get("result") if isinstance(out.get("body"), dict) else None
            if result and result.get("receipt_id"):
                bindings.record_receipt(binding, ids["tool_call_id"], command_id=result["command_id"],
                                        receipt_id=result["receipt_id"])
        except Exception:
            _log.exception("cos tool %s: outcome unconfirmed", name)
            return _answer("unknown", "tool_outcome_unconfirmed",
                           "CoS could not confirm what happened. Do not repeat it; tell Robert.")
        if out["status"] == 200:
            if own_action is not None and op in actions_v2.WRITES:
                own_action(op, args, out["body"].get("row"))          # CoS's own change is not news to CoS (#841)
            return _answer("done", "ok", _actions_done(out["body"]), out["body"])
        said = out["body"].get("message", "Nothing was saved.") if action_log is not None else "Nothing was saved."
        # 503 comes only from the Action Log: a write whose outcome is not known, or a read that could not be made.
        unsure = out["status"] == 503 and op in actions_v2.WRITES
        return _answer("unknown" if unsure else "refused", str(out["body"].get("error", "refused")), said, out["body"])

    return app
