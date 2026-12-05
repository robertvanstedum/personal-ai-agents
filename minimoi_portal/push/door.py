"""Chief of Staff's door into phone push (#787): ``POST /internal/push/v1/raise`` on the portal's port.

A copy of the notices door (``minimoi_portal.action_waiting.door``): the bearer token's SHA-256 is compared in constant
time against every configured digest (``MINIMOI_PUSH_RAISE_TOKENS``, ``<agent>:<sha256>``; the token itself is never in
the portal's configuration), 30 calls a minute per address, a bounded JSON body. The caller's partner comes from its
token, and the body may only name that partner.

Body: ``{"partner": "chief_of_staff", "conversation_id": "...", "message_id": "..."}``. The answer is the outcome code
(``sent``, ``joined``, ``duplicate``, ``visible``, ``ceiling``, ``no_devices``, ...).
"""
from __future__ import annotations

import json
import logging
import time

from minimoi_portal.action_waiting.door import caller

RAISE = "/internal/push/v1/raise"
BODY_MAX = 2048
PER_MINUTE = 30
# The agent a token names → the partner it may raise for.
PARTNER_OF = {"chief-of-staff": "chief_of_staff"}
_log = logging.getLogger("minimoi.push")


def attach(app, service, *, clock=time.monotonic, per_minute=PER_MINUTE):
    if "push_raise" in app.view_functions or not service.settings.raise_tokens:
        return False
    from flask import jsonify, request
    seen = {}

    def view():
        now, who = clock(), request.headers.get("X-Real-IP") or request.remote_addr or "-"
        window = [t for t in seen.get(who, ()) if now - t < 60]
        if len(window) >= per_minute:
            return jsonify(error="rate_limited"), 429
        seen[who] = window + [now]
        if len(seen) > 1000:
            seen.clear()
        agent = caller(service.settings.raise_tokens, request.headers.get("Authorization", ""))
        partner = PARTNER_OF.get(agent or "")
        if partner is None:
            return jsonify(error="unauthorized"), 401
        if request.mimetype != "application/json" or (request.content_length or 0) > BODY_MAX:
            return jsonify(error="request_invalid"), 400
        raw = request.stream.read(BODY_MAX + 1)
        if len(raw) > BODY_MAX:
            return jsonify(error="request_invalid"), 400
        try:
            body = json.loads(raw)
            if not isinstance(body, dict) or body.get("partner") != partner or set(body) - {
                    "partner", "conversation_id", "message_id"}:
                raise ValueError("request_invalid")
            outcome = service.raise_message(partner, body.get("conversation_id"), body.get("message_id"))
        except ValueError:
            return jsonify(error="request_invalid"), 400
        except Exception as exc:
            _log.warning("push: door call failed (%s)", type(exc).__name__)
            return jsonify(error="unavailable"), 503
        return jsonify(outcome=outcome)

    app.add_url_rule(RAISE, "push_raise", view, methods=["POST"])
    return True
