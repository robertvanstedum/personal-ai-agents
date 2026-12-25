"""Owner-only UI adapter to the isolated staging simulator. No shell or Docker access."""
import json
import os
import socket

from flask import abort, jsonify, request

from . import cfg, owner_api
from .security import check_write

SOCKET = "/app/runtime/guild/machine-signals/machine.sock"


def enabled():
    return os.getenv("MINIMOI_ENV") == "staging" and request.blueprint == "guild_ui_next"


@owner_api
def control():
    if not enabled():
        abort(404)
    if request.method == "POST":
        refusal = check_write(cfg()["base_url"])
        if refusal is not None:
            return refusal
        payload = request.get_json(silent=True)
        if (not isinstance(payload, dict) or set(payload) - {"action", "actor", "version"}
                or any(not isinstance(x, str) or len(x) > 80 for x in payload.values())):
            return jsonify(error="Invalid lab command."), 400
    else:
        payload = {"action": "status"}
    try:
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(20)
            client.connect(SOCKET)
            client.sendall(json.dumps(payload).encode() + b"\n")
            with client.makefile("rb") as result:
                return jsonify(json.loads(result.readline(2_000_000)))
    except (OSError, ValueError):
        return jsonify(error="Lab unavailable. Refresh to check whether your last action completed."), 503
