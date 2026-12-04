"""The portal's push routes (#787).

Public, no sign-in (a redirect makes the browser refuse a service worker; neither file holds anything secret):

* ``GET /sw.js``                 the service worker, push only, scope ``/``;
* ``GET /manifest.webmanifest``  the web app manifest (``display: standalone``);
* ``GET /push/icons/<name>.png``  the Home Screen icons the manifest and the pages' head tags name (four fixed files).

The owner only (JSON 401/403 otherwise, as the Shop floor API answers); every POST carries the portal's CSRF token
(``X-CSRF-Token``, the Shop floor's or Confer's, whichever page sends it), JSON, same origin:

* ``GET  /push/v1/key``           the VAPID public key (the browser's ``applicationServerKey``);
* ``POST /push/v1/subscribe``     ``{"subscription": PushSubscription.toJSON(), "device": "<8-64 of A-Za-z0-9_->"}``;
* ``POST /push/v1/unsubscribe``   ``{"endpoint": "..."}`` or ``{"device": "..."}``;
* ``POST /push/v1/seen``          ``{"partner": "master_craftsman"|"chief_of_staff", "conversation_id": "...",
  "visible": true|false}``, the page's report every 30 s while that chat is open and visible;
* ``POST /push/v1/test``          one test notification to the owner's devices;
* ``GET  /push/v1/status``        devices, last send, last error code; never an endpoint.

Chief of Staff, from her own container: ``POST /internal/push/v1/raise`` (``door.py``).
"""
from __future__ import annotations

import json
from pathlib import Path

from core.push.store import Refused

STATIC = Path(__file__).resolve().parent / "static"
BODY_MAX = 4096


ICONS = ("icon-192.png", "icon-512.png", "apple-touch-icon.png", "badge-96.png")


def _files():
    files = {"sw": (STATIC / "sw.js").read_bytes(), "manifest": (STATIC / "manifest.webmanifest").read_bytes()}
    files.update({name: (STATIC / "icons" / name).read_bytes() for name in ICONS})
    return files


def attach(app, service, *, require_owner, current_user, base_url, csrf_keys):
    if "push_service_worker" in app.view_functions:
        return False
    from flask import jsonify, make_response, request

    from minimoi_portal import csrf as _csrf
    from minimoi_portal.guild_ui.security import json_error, json_guard

    files = _files()
    owner_json = json_guard(require_owner, current_user)

    def public_file(body, mimetype, extra=None):
        response = make_response(body)
        response.mimetype = mimetype
        response.headers["Cache-Control"] = "no-cache"
        response.headers["X-Content-Type-Options"] = "nosniff"
        for k, v in (extra or {}).items():
            response.headers[k] = v
        return response

    def service_worker():
        return public_file(files["sw"], "text/javascript", {"Service-Worker-Allowed": "/"})

    def manifest():
        return public_file(files["manifest"], "application/manifest+json")

    def icon(name):
        if name not in ICONS:
            from flask import abort
            abort(404)
        response = public_file(files[name], "image/png")
        response.headers["Cache-Control"] = "public, max-age=86400"
        return response

    def answer(payload, status=200):
        response = jsonify(payload)
        response.status_code = status
        response.headers["Cache-Control"] = "no-store, private"
        return response

    def guarded_body():
        """(body, None) for a verified owner write, else (None, refusal)."""
        reasons = [_csrf.refusal(key, base_url, content=_csrf.JSON) for key in csrf_keys]
        if all(reasons):
            why = next((r for r in reasons if r != "token"), "token")
            return None, json_error("csrf", f"This request could not be verified ({why}). Nothing was changed.", 403)
        if (request.content_length or 0) > BODY_MAX:
            return None, json_error("invalid", "The request is too large.", 413)
        raw = request.get_data(cache=False)[:BODY_MAX + 1]
        if len(raw) > BODY_MAX:
            return None, json_error("invalid", "The request is too large.", 413)
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            return None, json_error("invalid", "Send JSON.", 400)
        if not isinstance(body, dict):
            return None, json_error("invalid", "Send a JSON object.", 400)
        return body, None

    def username():
        return (current_user() or {}).get("username") or "owner"

    def key():
        public = service.public_key()
        if not public:
            return answer({"error": "not_configured", "message": "Phone notifications are not set up here."}, 503)
        return answer({"public_key": public})

    def subscribe():
        body, refused = guarded_body()
        if refused is not None:
            return refused
        try:
            device_id, new = service.store.upsert(username(), body.get("subscription"), service.clock(),
                                                  device=body.get("device"))
        except Refused as exc:
            return answer({"error": exc.code, "message": "This subscription cannot be kept."}, 400)
        except Exception:
            return answer({"error": "unavailable", "message": "Phone notifications are unavailable right now."}, 503)
        return answer({"device_id": device_id, "new": new})

    def unsubscribe():
        body, refused = guarded_body()
        if refused is not None:
            return refused
        try:
            removed = service.store.remove(username(), endpoint=body.get("endpoint"), device=body.get("device"))
        except Refused as exc:
            return answer({"error": exc.code, "message": "Say which device to forget."}, 400)
        except Exception:
            return answer({"error": "unavailable", "message": "Phone notifications are unavailable right now."}, 503)
        return answer({"removed": removed})

    def seen():
        body, refused = guarded_body()
        if refused is not None:
            return refused
        visible = body.get("visible", True)
        if not isinstance(visible, bool):
            return answer({"error": "invalid", "message": "visible is true or false."}, 400)
        try:
            service.seen(body.get("partner"), body.get("conversation_id"), visible=visible)
        except ValueError:
            return answer({"error": "invalid", "message": "Name the partner and the conversation."}, 400)
        return answer({"ok": True})

    def test():
        _body, refused = guarded_body()
        if refused is not None:
            return refused
        return answer({"outcome": service.test()})

    def status():
        return answer(service.status())

    app.add_url_rule("/sw.js", "push_service_worker", service_worker, methods=["GET"])
    app.add_url_rule("/manifest.webmanifest", "push_manifest", manifest, methods=["GET"])
    app.add_url_rule("/push/icons/<name>", "push_icon", icon, methods=["GET"])
    for rule, endpoint, view, methods in (
            ("/push/v1/key", "push_key", key, ["GET"]),
            ("/push/v1/subscribe", "push_subscribe", subscribe, ["POST"]),
            ("/push/v1/unsubscribe", "push_unsubscribe", unsubscribe, ["POST"]),
            ("/push/v1/seen", "push_seen", seen, ["POST"]),
            ("/push/v1/test", "push_test", test, ["POST"]),
            ("/push/v1/status", "push_status", status, ["GET"])):
        view.__name__ = endpoint
        app.add_url_rule(rule, endpoint, owner_json(view), methods=methods)
    return True
