"""Master Craftsman's door to the Actions table (specs/guild-actions.md, part C).

    POST /internal/cos/v1/mc-actions      {"op": ..., "args": {...}, "call_id": "<MC's operation id>"}

The Actions table is one table in the CoS store, with one writer, in this process. MC has no key to it. When he calls
his actions tools, the portal's MC tool service (core/mc_tools/actions.py) sends the call here, signed as ``service:mc``
for exactly this path and these bytes with the key the portal already uses for MC's /chat and reply calls
(domains/cos/owner_assertion.py). Reads are POSTs too, so they are signed as well.

Guarantees:
- nothing is served without that signature: a header, a token or a call from the agent's own container is refused;
- the caller is always written as MC (actor, seat, author, desk): the body cannot name anyone else, and the arguments
  are checked against the same list as CoS's tool (``actions_v2.ARGS``);
- ``call_id`` is MC's operation id, fixed by the portal from the owner's note and the exact request, so the row id and
  command id derive from it and a repeated call opens no second row. A repeat arrives with a later clock, which the
  store refuses as the same command with other words; that refusal is answered with the row as it stands, marked
  ``replayed``, because the same operation id means the same arguments were already applied;
- with no store on this host the answer is 503 and nothing is claimed.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Callable

from flask import Blueprint, jsonify, request

from domains.cos.store import actions_v2

PATH = "/internal/cos/v1/mc-actions"
SUBJECT = "service:mc"
_CALL_ID = re.compile(r"^[A-Za-z0-9_.:-]{8,128}$")
_MAX_BODY = 64 * 1024


def create_blueprint(get_writer: Callable[[], object], *, verified_subject: Callable[[], str | None],
                     remind=None, clock: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> Blueprint:
    """``verified_subject`` is ``owner_assertion.verified_subject``; ``remind`` is ``follow_up_due.sync`` (a dated row
    comes back to the owner on its day, whichever desk it is on), or None."""
    bp = Blueprint("cos_mc_actions", __name__)

    @bp.post(PATH)
    def serve():
        if (request.content_length or 0) > _MAX_BODY:
            return jsonify({"error": "too_large"}), 413
        if verified_subject() != SUBJECT:
            return jsonify({"error": "not_allowed"}), 403
        writer = get_writer()
        if writer is None:
            return jsonify({"error": "not_configured"}), 503
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or set(body) - {"op", "args", "call_id"}:
            return jsonify({"error": "invalid"}), 400
        op, args, call_id = body.get("op"), body.get("args"), body.get("call_id")
        if not isinstance(op, str) or not isinstance(call_id, str) or not _CALL_ID.fullmatch(call_id):
            return jsonify({"error": "invalid"}), 400
        call = actions_v2.BoundCall(writer.environment, "owner", "mc:" + call_id, clock())
        try:
            out = actions_v2.serve(writer, call, op, args, remind=remind, actor="mc")
            if out["status"] == 409 and out["body"].get("error") == "command_id_reused":
                out = _replayed(writer, call, op, args) or out
        except OSError:
            return jsonify({"error": "store_unreadable"}), 503
        response = jsonify(out["body"])
        response.headers["Cache-Control"] = "no-store, private"
        return response, out["status"]

    return bp


def _replayed(writer, call, op: str, args) -> dict | None:
    """The row as it stands, for an operation the store already applied under this call id; None when it has no row."""
    item = "IF-" + call.ref[3:43] if op == "open" else (args or {}).get("item_id")
    row = writer.get("cos.in_flight", item) if isinstance(item, str) else None
    if row is None:
        return None
    return {"status": 200, "body": {"schema": actions_v2.SCHEMA, "replayed": True, "call_ref": call.ref, "row": row}}
