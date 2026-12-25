"""Master Craftsman's Action Log tools (specs/action-log.md): the owner's list of actions and notes, as MC may use it.

    minimoi_actions_read    tier 1   what MC may see: the list, or one action with its comments and history
    minimoi_actions_write   tier 2   open an action or note, update one, comment on one, close one

The list is kept by the partnership task service, which no partner's container owns, so these tools work when Chief
of Staff's runtime is off. They hold no rows. Each call goes to the service with MC's own seat token, which the
portal holds and the agent never sees; the service takes who is calling from that seat, never from the arguments.

Guarantees:
- "Save this for later" is one call and asks the owner nothing: the service applies the defaults (seen by the owner
  and MC, MC accountable).
- MC sees only actions he is named on. For any other the service answers as if it did not exist, and so do these.
- A write is one tier-2 effect with a receipt. Its operation id is fixed from the owner's note and the exact request
  (``ToolService._operation_id``) and is sent to the service, so a retry is the same operation and makes no second row.
- "Saved" is said only when the service answered with the action. An outcome that could not be confirmed is
  ``unknown`` for a write (never repeated blindly) and ``refused`` for a read (never "nothing is open").
- Who can see, work on or close an action is the owner's to change. These tools cannot.

Rows are written by the owner and his agents only, so a read here does not mark the turn as having read outside text.
"""
from __future__ import annotations

import re

from . import effects

READ_CAPABILITY = "action_log.read"
WRITE_CAPABILITY = "action_log.write"
FLAG = "MINIMOI_ACTION_LOG"
_WRITE_FIELDS = {
    "open": {"type", "title", "detail", "kind", "priority", "status", "due", "next_move"},
    "update": {"id", "revision", "title", "kind", "priority", "status", "due", "next_move"},
    "comment": {"id", "revision", "text"},
    "close": {"id", "revision", "outcome", "note"},
}
_REQUIRED = {"open": {"title"}, "update": {"id", "revision"}, "comment": {"id", "revision", "text"},
             "close": {"id", "revision"}}
_SOURCE = re.compile(r"^[A-Za-z0-9_.:@/-]{1,200}$")
_THREAD = re.compile(r"^T-[0-9a-f]{8}$")
_NOT_YOURS = "That is the owner's to decide, or the action is not yours to change. You may comment on it. Nothing was changed."
_REFUSALS = {
    "not_found": ("actions_not_found", "No such action on your list. List the actions and use an id from the list."),
    "revision_conflict": ("actions_changed", "That action changed since you read it. Read it again and use its "
                                             "current revision. Nothing was changed."),
    "not_a_worker": ("actions_not_yours", _NOT_YOURS), "not_a_closer": ("actions_not_yours", _NOT_YOURS),
    "only_the_owner_shares": ("actions_not_yours", _NOT_YOURS),
    "use_close_to_finish": ("actions_use_close", "To finish an action, use op close with outcome done. Nothing was changed."),
    "closed": ("actions_closed", "That action is closed. Only Robert reopens it. Nothing was changed."),
    "next_move_cannot_see_it": ("actions_next_move", "The next move can only go to someone who can see the action: "
                                                     "owner or mc, unless Robert shared it. Nothing was changed."),
    "action_log_disabled": ("tool_unavailable", "The Action Log is not switched on here. Nothing was done."),
    "action_log_unavailable": ("tool_unavailable", "Your seat may not use the Action Log here. Nothing was done."),
}


def client_from_environ(environ):
    """MC's seat client for the task service, or None while the Action Log is off for MC or the portal holds no
    seat token for him: the tools then say they are unavailable, and nothing is sent."""
    if (environ.get(FLAG) or "").strip().lower() not in ("1", "on", "true", "yes"):
        return None
    url = str(environ.get("PARTNERSHIP_TASKS_URL", "") or "").strip()
    token_file = str(environ.get("PARTNERSHIP_MC_TOKEN_FILE", "") or "").strip()
    if not url.startswith(("http://", "https://")) or not token_file:
        return None
    from services.partnership_tasks.client import TaskClient, read_token
    return TaskClient(url, lambda: read_token(token_file))


def context_from_environ(environ):
    """The portal's signature that a save carries the portal's own conversation context (the work thread reference),
    or None where the portal has no signing key. Without it no thread reference is sent."""
    from core import portal_assertion as PA
    from services.partnership_tasks.http_api import CONTEXT_AUDIENCE, CONTEXT_HEADER, CONTEXT_SUBJECT
    key = PA.load_key(environ.get("PORTAL_PARTNERSHIP_OWNER_KEY_FILE"))
    env = str(environ.get("PORTAL_PARTNERSHIP_OWNER_ENV", "") or "").strip()
    if not key or not env:
        return None

    def sign(method, path, body):
        p, _, q = path.partition("?")
        return {CONTEXT_HEADER: PA.sign(key, audience=CONTEXT_AUDIENCE, subject=CONTEXT_SUBJECT, method=method,
                                        target=PA.canonical_target(p, q), body=body, env=env)}
    return sign


def _thread_of(service, conversation_id):
    """The work thread of this turn's conversation, as the record spells it, or None. Looked up by the portal from the
    turn's own binding: the model never names a thread, so it cannot name another conversation's."""
    find = getattr(service, "action_thread", None)
    if find is None or not conversation_id:
        return None
    try:
        ref = find(conversation_id)
    except Exception:                     # the thread store is away: the action is saved without the link
        return None
    return ref if isinstance(ref, str) and _THREAD.fullmatch(ref) else None


def _brief(action: dict) -> dict:
    keep = ("id", "revision", "type", "kind", "title", "status", "priority", "due", "next_move", "party",
            "visible_to", "accountable", "closed_at", "outcome")
    return {k: action.get(k) for k in keep}


def _line(a: dict) -> str:
    due = f", due {a['due']}" if a.get("due") else ""
    what = a["kind"] or "note"
    shared = "" if set(a["visible_to"]) <= {"owner", "mc"} else f", also seen by {', '.join(x for x in a['visible_to'] if x not in ('owner', 'mc'))}"
    return (f"- {a['id']} (rev {a['revision']}): P{a['priority']} {what}, {a['status']}, next move {a['next_move']}"
            f"{due}{shared}: {a['title']}")


def _refusal(result, code, nothing="Nothing was changed."):
    if code in _REFUSALS:
        return result("refused", *_REFUSALS[code])
    return result("refused", "actions_refused", f"The Action Log refused that ({code}). {nothing}", {"reason": code})


def read(service, args, caller):
    """The list or one action. Refused, never empty, when the list could not be read."""
    from services.partnership_tasks.client import TaskServiceRefused, TaskServiceUnavailable
    from .service import refused, result
    client = getattr(service, "actions", None)
    if client is None:
        return refused("tool_unavailable")
    with service._tx() as conn:
        service._bind(conn, caller)
    try:
        if "id" in args:
            got = client.action_log("get", {"id": args["id"]})
            a = got["action"]
            comments = [{k: c.get(k) for k in ("id", "at", "author", "text")} for c in got.get("comments", [])]
            words = _line(a) + "".join(f"\n  {c['author']} ({c['at'][:10]}): {c['text']}" for c in comments)
            return result("done", "actions_row", words, {"action": _brief(a), "comments": comments})
        sent = {k: args[k] for k in ("open_only", "offset", "query", "type") if k in args}
        sent["view"] = "daily" if args.get("view") == "needs_me" else "all"
        got = client.action_log("list", sent)
    except TaskServiceRefused as exc:
        return _refusal(result, exc.code, nothing="Nothing was read.")
    except (TaskServiceUnavailable, KeyError, TypeError):
        return result("refused", "actions_unavailable", "The Action Log could not be read just now. Do not say "
                      "nothing is open; tell Robert it could not be read.")
    items = got["items"]
    head = f"{got['total']} on your list" + (" that need you" if sent["view"] == "daily" else "") \
        + (" (open only)" if sent.get("open_only", True) else " (open and closed)")
    more = f"\nMore: call again with offset {got['next_offset']}." if got.get("next_offset") else ""
    words = head + ":\n" + "\n".join(_line(a) for a in items) + more if items else head + ". Nothing is listed there."
    return result("done", "actions_listed", words, {"items": [_brief(a) for a in items], "total": got["total"],
                                                    "next_offset": got.get("next_offset")})


def write(service, args, caller):
    """One action or note opened, updated, commented on or closed, as one tier-2 effect with a receipt."""
    from services.partnership_tasks.client import TaskServiceRefused, TaskServiceUnavailable
    from .service import refused, result
    client = getattr(service, "actions", None)
    if client is None or not service._tier2(caller):
        return refused("tool_unavailable")
    op = args["op"]
    fields = {k: v for k, v in args.items() if k != "op"}
    unknown, missing = sorted(set(fields) - _WRITE_FIELDS[op]), sorted(_REQUIRED[op] - set(fields))
    if unknown or missing:
        return result("refused", "tool_arguments_invalid", f"For op {op}, give {', '.join(sorted(_REQUIRED[op]))}"
                      f" and any of {', '.join(sorted(_WRITE_FIELDS[op] - _REQUIRED[op])) or 'nothing else'}. "
                      "Nothing was changed.", {"arguments": {"unknown": unknown, "missing": missing}})
    with service._tx() as conn:
        b = service._bind(conn, caller)
    canonical, context = {"op": op, "args": fields}, None
    operation = service._operation_id(b, WRITE_CAPABILITY, canonical)
    if op == "open":                      # where it came from, set here and never by the model
        source = f"mc:{getattr(b, 'conversation_id', '')}:{getattr(b, 'note_request_id', '')}"
        if _SOURCE.fullmatch(source) and not source.endswith("::"):
            fields = dict(fields, source_ref=source)
        signer = getattr(service, "action_context", None)
        thread = _thread_of(service, getattr(b, "conversation_id", "")) if signer is not None else None
        if thread:
            fields, context = dict(fields, thread_ref=thread), signer
    effect = lease = None
    with service._tx() as conn:
        b = service._bind_again(conn, caller, b)
        if effects.receipt_exists(conn, service.principal, service.environment, operation):
            lease = effects.reconcile_effect(conn, principal=service.principal, environment=service.environment,
                                             operation_id=operation, worker=service.worker)
        else:
            effect = effects.begin_standing_effect(conn, b, effects.request(WRITE_CAPABILITY, canonical),
                                                   operation_id=operation, worker=service.worker)
    # Sent on every attempt: the service answers a repeated operation id with the first result and writes nothing.
    refusal = action = None
    try:
        action = client.action_log(op, fields, operation_id=operation, context=context)["action"]
    except TaskServiceRefused as exc:
        refusal = exc.code
    except (TaskServiceUnavailable, KeyError, TypeError):
        if effect is not None:
            with service._tx() as conn:
                effect.unknown(conn)
        return result("unknown", "actions_unconfirmed", "MiniMoi could not confirm the action was saved. Do not "
                      "repeat it; read the Action Log to see whether it is there, and tell Robert.")
    verified = action is not None
    outcome = ({"state": "saved", "op": op, "id": action["id"], "revision": action["revision"]} if verified
               else {"state": "refused", "op": op, "reason": refusal})
    with service._tx() as conn:
        if effect is not None:
            receipt = effect.finish(conn, "action_log_write", outcome, verified=verified)
        elif lease is not None:
            evidence = effects.record_evidence(conn, b.context(), operation, "action_log_write", outcome)
            effects.RECEIPTS.finish(conn, lease, "verified" if verified else "failed", evidence_refs=(evidence,))
            receipt = effects.RECEIPTS.read(conn, service.principal, service.environment, operation)
        else:
            receipt = effects.RECEIPTS.read(conn, service.principal, service.environment, operation)
    if not verified:
        return _refusal(result, refusal)
    done = {"open": "Saved", "update": "Updated", "comment": "Commented on", "close": "Closed"}[op]
    return result("done", "actions_saved", f"{done} {action['id']} (revision {action['revision']}): {action['title']}. "
                  "It is on Robert's Action Log. Tell him in a few words what you saved and where.",
                  {"action": _brief(action), "receipt_id": str(receipt["receipt_id"])})
