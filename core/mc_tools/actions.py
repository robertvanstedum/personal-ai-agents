"""Master Craftsman's actions tools (specs/guild-actions.md, part C): the Actions table, from MC's desk.

    minimoi_actions_read    tier 1   the open list (his desk, CoS's, or both), or one row with its comments
    minimoi_actions_write   tier 2   open a row, update one, comment on one, close one

The table is one table in the CoS store, written only by cos-scheduler. These tools hold no rows and no key to the
store. Each call is sent to MC's door there (domains/cos/mc_actions.py), signed by the portal as ``service:mc`` for that
exact request with the key the portal already uses for MC's calls to CoS (``PORTAL_COS_OWNER_KEY_FILE``).

Guarantees:
- who wrote a row is never the model's to say: the door writes every row as MC, on MC's desk;
- a write is one tier-2 effect with a receipt. Its operation id is fixed from the owner's note and the exact request
  (``ToolService._operation_id``) and sent as the call id, so a retry is the same operation and opens no second row;
- "saved" is said only when the door answered with the row. A call that could not be sent, or an answer that could not
  be read, is ``unknown`` for a write (never repeated blindly) and ``refused`` for a read (never "nothing is open");
- MC may read and comment on every row, and may change or close only a row on his own desk; the door refuses the rest.

Rows are written by the owner and his two partners only, so a read here does not mark the turn as having read outside
text, unlike a GitHub or web read.
"""
from __future__ import annotations

import logging
import uuid

import requests

from core import portal_assertion as PA

from . import effects

PATH = "/internal/cos/v1/mc-actions"            # domains.cos.mc_actions.PATH; a test holds the two equal
READ_CAPABILITY = "guild.actions.read"
WRITE_CAPABILITY = "guild.actions.write"
FLAG = "MINIMOI_GUILD_ACTIONS"
_WRITE_FIELDS = {
    "open": {"title", "kind", "priority", "status", "with", "due", "detail"},
    "update": {"item_id", "revision", "title", "kind", "priority", "status", "with", "due"},
    "comment": {"item_id", "revision", "text"},
    "close": {"item_id", "revision", "outcome", "note"},
}
_REQUIRED = {"open": {"title"}, "update": {"item_id", "revision"}, "comment": {"item_id", "revision", "text"},
             "close": {"item_id", "revision"}}
_REFUSALS = {
    "other_desk": ("actions_other_desk", "That row is on CoS's desk. You may comment on it; only CoS or Robert changes "
                                         "or closes it. Nothing was changed."),
    "not_found": ("actions_not_found", "No such row. List the actions and use an item_id from the list."),
    "revision_conflict": ("actions_changed", "That row changed since you read it. Read it again and use its current "
                                             "revision. Nothing was changed."),
    "read_current_revision_first": ("actions_changed", "Read the row first and pass its current revision. Nothing was "
                                                       "changed."),
    "use_close_for_completion": ("actions_use_close", "To complete a row, use op close with outcome done. Nothing was "
                                                      "changed."),
    "transition_not_allowed": ("actions_closed", "That row is closed; it still takes comments. Nothing was changed."),
}
_log = logging.getLogger(__name__)


class ActionsClient:
    """One signed POST to MC's door per call. Returns (status, body); (None, {}) when nothing usable came back."""

    def __init__(self, base_url: str, key_file: str, env: str, *, post=None, timeout=(2, 8)):
        self.url = base_url.rstrip("/") + PATH
        self.key_file, self.env, self.timeout = key_file, env, timeout
        self._post = post or requests.post

    def call(self, op: str, args: dict, call_id: str):
        key = PA.load_key(self.key_file)
        if key is None or not self.env:
            _log.warning("mc actions: no signing key or environment; nothing was sent")
            return None, {}
        body = {"op": op, "args": args, "call_id": call_id}
        raw = requests.Request("POST", self.url, json=body).prepare().body or b""
        header = PA.sign(key, audience="cos-owner", subject="service:mc", method="POST",
                         target=PA.canonical_target(PATH, ""), body=raw, env=self.env)
        try:
            response = self._post(self.url, data=raw, timeout=self.timeout, allow_redirects=False,
                                  headers={"Content-Type": "application/json", "X-Portal-Owner-Assertion": header})
            answer = response.json()
        except (requests.RequestException, OSError, ValueError):
            return None, {}
        return (response.status_code, answer) if isinstance(answer, dict) else (None, {})


def client_from_environ(environ, *, post=None):
    """The client, or None while the page is off or the portal cannot reach or sign for CoS: the tools then say
    they are unavailable, and nothing is sent."""
    if (environ.get(FLAG) or "").strip().lower() not in ("1", "on", "true", "yes"):
        return None
    base = str(environ.get("COS_BACKEND", "") or "").strip()
    key_file, env = environ.get("PORTAL_COS_OWNER_KEY_FILE"), environ.get("PORTAL_COS_OWNER_ENV")
    if not base.startswith(("http://", "https://")) or not key_file or not env:
        return None
    return ActionsClient(base, key_file, env, post=post)


def _brief(row: dict) -> dict:
    keep = ("item_id", "revision", "title", "kind", "status", "priority", "with", "due", "desk", "closed_at", "outcome")
    return {k: row.get(k) for k in keep}


def _line(row: dict) -> str:
    due = f", due {row['due']}" if row.get("due") else ""
    return (f"- {row['item_id']} (rev {row['revision']}): P{row['priority']} {row['kind']}, {row['status']}, "
            f"with {row['with']}, desk {row.get('desk') or 'cos'}{due}: {row['title']}")


def _refusal(result, status, body, nothing="Nothing was changed."):
    code = body.get("error") or (body.get("result") or {}).get("outcome") or "refused"
    if status == 409 and code == "conflict":
        code = "revision_conflict"
    if code in _REFUSALS:
        return result("refused", *_REFUSALS[code])
    words = body.get("message") if isinstance(body.get("message"), str) else f"The Actions table refused that ({code})."
    return result("refused", "actions_refused", f"{words} {nothing}".strip(), {"reason": code})


def read(service, args, caller):
    """The list or one row. Refused, never empty, when the table could not be read."""
    from .service import refused, result
    client = getattr(service, "actions", None)
    if client is None:
        return refused("tool_unavailable")
    with service._tx() as conn:
        service._bind(conn, caller)
    call_id = "read-" + uuid.uuid4().hex
    if "item_id" in args:
        status, body = client.call("get", {"item_id": args["item_id"]}, call_id)
        if status == 200 and isinstance(body.get("row"), dict):
            row = body["row"]
            comments = [{k: c.get(k) for k in ("at", "author", "text")} for c in row.get("comments", [])]
            words = _line(row) + "".join(f"\n  {c['author']} ({c['at'][:10]}): {c['text']}" for c in comments)
            return result("done", "actions_row", words, {"row": dict(_brief(row), comments=comments)})
    else:
        desk = args.get("desk", "mc")
        sent = {"open_only": args.get("open_only", True), "offset": args.get("offset", 0),
                **({} if desk == "all" else {"desk": desk})}
        status, body = client.call("list", sent, call_id)
        if status == 200 and isinstance(body.get("items"), list):
            items = body["items"]
            whose = {"mc": "your desk", "cos": "CoS's desk", "all": "both desks"}[desk]
            head = f"{len(items)} row(s) on {whose}" + (" (open only)" if sent["open_only"] else " (open and closed)")
            more = f"\nMore rows: call again with offset {body['next_offset']}." if body.get("next_offset") else ""
            return result("done", "actions_listed", head + ":\n" + "\n".join(_line(r) for r in items) + more if items
                          else head + ". Nothing is listed there.",
                          {"items": items, "next_offset": body.get("next_offset"), "desk": desk})
    if status is None or status >= 500:
        return result("refused", "actions_unavailable", "The Actions table could not be read just now. Do not say "
                      "nothing is open; tell Robert it could not be read.")
    return _refusal(result, status, body, nothing="Nothing was read.")


def write(service, args, caller):
    """One row opened, updated, commented on or closed, as one tier-2 effect with a receipt."""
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
    canonical = {"op": op, "args": fields}
    operation = service._operation_id(b, WRITE_CAPABILITY, canonical)
    effect = lease = None
    with service._tx() as conn:
        b = service._bind_again(conn, caller, b)
        if effects.receipt_exists(conn, service.principal, service.environment, operation):
            lease = effects.reconcile_effect(conn, principal=service.principal, environment=service.environment,
                                             operation_id=operation, worker=service.worker)
        else:
            effect = effects.begin_standing_effect(conn, b, effects.request(WRITE_CAPABILITY, canonical),
                                                   operation_id=operation, worker=service.worker)
    # Sent on every attempt: the door answers a repeated operation id with the row as it stands and writes nothing.
    status, body = client.call(op, fields, operation)
    row = body.get("row") if status == 200 else None
    if status is None or status >= 500:
        if effect is not None:
            with service._tx() as conn:
                effect.unknown(conn)
        return result("unknown", "actions_unconfirmed", "MiniMoi could not confirm the action was saved. Do not "
                      "repeat it; read the Actions list to see whether it is there, and tell Robert.")
    verified = isinstance(row, dict) and isinstance(row.get("item_id"), str)
    outcome = ({"state": "saved", "op": op, "item_id": row["item_id"], "revision": row["revision"]} if verified
               else {"state": "refused", "op": op, "reason": body.get("error") or "refused"})
    with service._tx() as conn:
        if effect is not None:
            receipt = effect.finish(conn, "guild_actions_write", outcome, verified=verified)
        elif lease is not None:
            evidence = effects.record_evidence(conn, b.context(), operation, "guild_actions_write", outcome)
            effects.RECEIPTS.finish(conn, lease, "verified" if verified else "failed", evidence_refs=(evidence,))
            receipt = effects.RECEIPTS.read(conn, service.principal, service.environment, operation)
        else:
            receipt = effects.RECEIPTS.read(conn, service.principal, service.environment, operation)
    if not verified:
        return _refusal(result, status, body)
    done = {"open": "Opened", "update": "Updated", "comment": "Commented on", "close": "Closed"}[op]
    kept = body.get("detail") or {}
    note = (" The detail was not kept as its first comment; add it as a comment." if kept.get("state") == "not_kept"
            else "")
    reminder = (body.get("reminder") or {}).get("state")
    return result("done", "actions_saved", f"{done} {row['item_id']} (revision {row['revision']}): {row['title']}. It is "
                  f"on the Guild's Actions page.{note} Tell Robert in a few words what you saved and where.",
                  {"row": _brief(row), "receipt_id": str(receipt["receipt_id"]),
                   **({"reminder": reminder} if reminder else {})})
