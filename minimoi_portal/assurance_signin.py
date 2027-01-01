"""Production sign-in for the Service Assurance worker.

The worker is not an owner. This door opens only on production, with a
dedicated token hash, and issues a short-lived restricted session. That
session can open test chats and send in them. It cannot approve anything.
Chats created under it are marked as tests and stay out of the Vault, the
shared record, and recall.

The staging UAT door stays staging-only and still signs in as the owner.
This production door never mints an owner session.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import time
from urllib.parse import urlsplit

HEADER = "X-MiniMoi-Assurance-Token"
ENV_HASH = "MINIMOI_ASSURANCE_SIGNIN_SHA256"
ENV_NAME = "MINIMOI_ENV"
ENV_ROLE = "MINIMOI_ROLE"
PRODUCTION_HOST = "minimoi.ai"
PRODUCTION_ENVS = frozenset({"prod", "production"})
WORKER_USERNAME = "assurance-worker"
WORKER_TIER = "assurance"
MAX_AGE_S = 2 * 3600
_HEX64 = re.compile(r"[0-9a-f]{64}")
_ALL_METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"]

_MC_CHAT = re.compile(
    r"^/guild-next/api/v1/(?:session|conversations|notes|mc/turns)/?$"
)
_COS_CHAT = (
    re.compile(r"^ui/confer/?$"),
    re.compile(r"^ui/history/conversations(?:/cosc-[0-9a-f]{12,32}(?:/turns)?)?/?$"),
    re.compile(r"^ui/send/?$"),
    re.compile(r"^ui/turn/[A-Za-z0-9_-]+/?$"),
)


def _is_production(env) -> bool:
    if (env.get(ENV_NAME) or "").strip() not in PRODUCTION_ENVS:
        return False
    if (env.get(ENV_ROLE) or "").strip() != "production":
        return False
    base = urlsplit((env.get("BASE_URL") or "").strip())
    return base.scheme == "https" and (base.hostname or "").lower() == PRODUCTION_HOST


def expected_hash(environ=None) -> str | None:
    env = os.environ if environ is None else environ
    if not _is_production(env):
        return None
    value = (env.get(ENV_HASH) or "").strip().lower()
    return value if _HEX64.fullmatch(value) else None


def token_ok(sent: str | None, environ=None) -> bool:
    want = expected_hash(environ)
    if want is None or not isinstance(sent, str) or not _HEX64.fullmatch(sent):
        return False
    got = hashlib.sha256(sent.encode("ascii")).hexdigest()
    return hmac.compare_digest(got, want)


def worker_session_user(now: float | None = None) -> dict:
    issued = int(time.time() if now is None else now)
    return {
        "username": WORKER_USERNAME,
        "tier": WORKER_TIER,
        "display_name": "Service Assurance worker",
        "uat": True,
        "assurance": True,
        "uat_issued_at": issued,
        "assurance_issued_at": issued,
    }


def expired(user, now: float | None = None) -> bool:
    if not isinstance(user, dict) or user.get("assurance") is not True:
        return False
    issued = user.get("assurance_issued_at")
    if not isinstance(issued, int):
        return True
    return (time.time() if now is None else now) - issued > MAX_AGE_S


def is_worker(user, environ=None, now: float | None = None) -> bool:
    return (
        isinstance(user, dict)
        and user.get("assurance") is True
        and user.get("tier") == WORKER_TIER
        and user.get("username") == WORKER_USERNAME
        and user.get("uat") is True
        and expected_hash(environ) is not None
        and not expired(user, now)
    )


def marks_test_chat(user, environ=None, now: float | None = None) -> bool:
    from minimoi_portal import uat_signin
    return uat_signin.is_uat(user, environ, now) or is_worker(user, environ, now)


def mc_chat_allowed(path: str, method: str) -> bool:
    if method not in {"GET", "POST"}:
        return False
    return bool(_MC_CHAT.fullmatch((path or "").split("?", 1)[0]))


def cos_chat_allowed(path: str, method: str) -> bool:
    cleaned = (path or "").strip("/")
    if method == "GET" and any(rule.fullmatch(cleaned) for rule in _COS_CHAT):
        return True
    if method == "POST" and cleaned in {"ui/history/conversations", "ui/send"}:
        return True
    return False


def cos_write_may_be_signed(user, path, method, environ=None, now: float | None = None) -> bool:
    """True when a CoS write may carry the portal's signed assertion. Owners always may.
    The production worker may only for the allowlisted chat writes."""
    if isinstance(user, dict) and user.get("tier") == "owner":
        return True
    return is_worker(user, environ, now) and cos_chat_allowed(path, method)


def scrub_sentry_event(event):
    try:
        headers = (event.get("request") or {}).get("headers")
        if isinstance(headers, dict):
            for key in list(headers):
                if key.lower() == HEADER.lower():
                    headers[key] = "[removed]"
        elif isinstance(headers, list):
            event["request"]["headers"] = [
                h for h in headers
                if not (isinstance(h, (list, tuple)) and h and str(h[0]).lower() == HEADER.lower())
            ]
    except Exception:
        pass
    return event


def install(app, session) -> None:
    from flask import abort, request

    def assurance_sign_in():
        if request.method != "POST" or expected_hash() is None or not token_ok(request.headers.get(HEADER)):
            abort(404)
        session.clear()
        session["user"] = worker_session_user()
        app.logger.warning(
            "assurance sign-in: restricted worker session issued on production (uat=true, max age %ss)",
            MAX_AGE_S,
        )
        return {"ok": True, "uat": True, "tier": WORKER_TIER}, 200

    @app.before_request
    def _drop_expired_assurance_session():
        if expired(session.get("user")):
            session.pop("user", None)

    assurance_sign_in.provide_automatic_options = False
    app.add_url_rule("/assurance/sign-in", "assurance_sign_in", assurance_sign_in, methods=_ALL_METHODS)
