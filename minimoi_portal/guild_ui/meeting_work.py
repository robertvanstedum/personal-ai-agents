"""The door through which a builder's meeting seat reads the ongoing work (core/occurrences/meeting.py).

    POST /internal/meeting/v1/work     {turn_id, claim_id, room, op: "view" | "find" | "open", ...}

Records decides, this door only asks it, with the caller's own work credential and nothing of the portal's: is this that agent's own
running turn, and who is in the room. The answer names the agent; the caller never does. Only with the owner's own team in the room
(core/room_scope.py) is anything read, asked again for every look-up, so it ends when a guest joins. Read only. A browser gets nothing.
Off unless MINIMOI_MEETING_WORK=1; the planning files besides only with MINIMOI_MEETING_FILES=1. What was asked is logged by agent, kind and entry number, without its words.
"""
from __future__ import annotations

import logging
import re
from uuid import uuid4

PATH = "/internal/meeting/v1/work"
FLAG = "MINIMOI_MEETING_WORK"
FILES_FLAG = "MINIMOI_MEETING_FILES"
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
TOKEN = re.compile(r"Bearer [A-Za-z0-9_-]{32,256}")
BODY_MAX = 20_000
_log = logging.getLogger("guild_ui.meeting_work")


class Refused(Exception):
    def __init__(self, status, code):
        super().__init__(code)
        self.status, self.code = status, code


def admitted(records, body, principal="robert") -> dict:
    """The seat's own running turn as Records has it, with only the owner's team in the room; else Refused."""
    from core.occurrences.meeting import SEATS
    from core.room_scope import WORKSHOP, meeting_scope
    ids = {k: body.get(k) for k in ("turn_id", "claim_id", "room")}
    if not all(isinstance(v, str) and UUID.fullmatch(v) for v in ids.values()):
        raise Refused(400, "invalid_request")
    status, answer = records.call("POST", f"/turns/{ids['turn_id']}/heartbeat",
                                  {"claim_id": ids["claim_id"], "intent": "dispatch", "snapshot": True}, key=str(uuid4()))
    if status in (401, 403, 404):
        raise Refused(403, "not_your_turn")
    turn = answer.get("turn") if status == 200 and isinstance(answer, dict) and answer.get("dispatch") is True else None
    if not isinstance(turn, dict) or turn.get("id") != ids["turn_id"] or turn.get("room") != ids["room"] \
            or turn.get("claim_id") != ids["claim_id"] or turn.get("state") != "running" or turn.get("addressee") not in SEATS:
        raise Refused(409, "turn_not_running")
    if meeting_scope(turn.get("room_members"), principal) != WORKSHOP:
        raise Refused(403, "not_only_the_team")
    return turn


def planning_files(environ, principal="robert"):
    """The planning files for this meeting, or None while they are not switched on for builders or not on this host."""
    if environ.get(FILES_FLAG) != "1":
        return None
    from core.occurrences.meeting_files import Files
    from core.shared_files import host_working
    try:
        return Files(host_working.working(environ), principal)
    except PermissionError:
        print("meeting work: planning files are on for builders but not set up on this host", flush=True)
        return None


def answer(record, turn, body, files=None) -> str:
    from core.occurrences import meeting
    op = body.get("op")
    try:
        if op == "view":
            if files is not None:
                files.warm()
            return meeting.view(record, turn["addressee"], (turn.get("trigger") or {}).get("text") or "")
        if op == "find":
            return meeting.find(record, body.get("words"), body.get("offset", 0), files=files)
        if op == "open":
            return meeting.entry(record, body.get("number"), body.get("offset", 0), files=files)
    except ValueError:
        pass
    raise Refused(400, "invalid_request")


def attach(app, environ, *, records_for=None, open_record=None) -> bool:
    from flask import jsonify, request
    backend = environ.get("RECORDS_BACKEND") or ""
    if environ.get(FLAG) != "1" or not backend or "meeting_work" in app.view_functions:
        return False
    if records_for is None:
        from services.rooms_worker.clients import Records
        profile = "production_internal" if environ.get("MINIMOI_ROLE") == "production" else "dev"

        def records_for(token):
            return Records(backend, token, timeout=5, profile=profile)
    if open_record is None:
        from core.occurrences import record as open_record

    def meeting_work():
        def said(status, **doc):
            out = jsonify(**doc)
            out.headers["Cache-Control"] = "no-store"
            return out, status
        if any(request.headers.get(k) is not None for k in ("Origin", "Cookie", "X-Portal-Identity")):
            return said(403, error="machine_channel_required")
        auth = request.headers.get("Authorization", "")
        if not TOKEN.fullmatch(auth):
            return said(401, error="unauthorized")
        if request.mimetype != "application/json" or not 0 < (request.content_length or 0) <= BODY_MAX:
            return said(400, error="invalid_request")
        body = request.get_json(silent=True)
        if not isinstance(body, dict):
            return said(400, error="invalid_request")
        try:
            turn = admitted(records_for(auth[7:]), body)
            text = answer(open_record(), turn, body, planning_files(environ))
        except Refused as no:
            print(f"meeting work: refused {no.code}", flush=True)
            return said(no.status, error=no.code)
        except Exception as exc:
            _log.warning("meeting work: not read (%s)", type(exc).__name__)
            return said(503, error="not_readable")
        # Printed, because the portal's log takes only warnings from a logger.
        print(f"meeting work: {turn['addressee']} {body['op']}" + (f" {str(body['number'])[:160]!r}" if body["op"] == "open" else ""), flush=True)
        return said(200, text=text)
    app.add_url_rule(PATH, "meeting_work", meeting_work, methods=["POST"])
    return True
