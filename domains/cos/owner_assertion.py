"""CoS owner writes need a portal-signed assertion, not forwarded headers (partnership v1.1 B0-2/F3; spec A02).

The portal adds ``X-Portal-Owner-Assertion`` to the CoS owner writes it has already gated (owner sign-in and CSRF):
the voice writes and In flight's writes. The assertion is bound to that exact request and spent once. Forwarded
``X-Minimoi-*`` headers are still read for display and reads, but never make a write the owner's: a container on the
same network can set a header, not sign an assertion.

Configuration (key, environment and nonce file, or every signed write is refused):
  COS_OWNER_ASSERTION_KEY_FILE      the portal's key, one line ``<kid>:<secret>``: may sign owner:<id> for any gated
                                    write, and service:mc for /chat and MC's reply path only
  COS_TELEGRAM_ASSERTION_KEY_FILE   optional, the Telegram bot's own key: may sign service:telegram for /chat only
  COS_EVENT_ASSERTION_KEY_FILE      optional, the Design/Dev agent's own key: may sign service:design-dev for /event only
  COS_OWNER_ASSERTION_ENV           the environment name both sign for (dev, staging, production)
  COS_OWNER_ASSERTION_NONCE_FILE    SQLite file for spent nonces (the CoS data volume)
Each key may sign only the subjects and paths mapped to it here, on the server (F2 design v0.3 D4): a valid MAC from
the Telegram key naming owner:<id>, or any path but /chat, is refused.
"""
from __future__ import annotations

import logging
import os
import sqlite3

from flask import has_request_context, request

from core import portal_assertion as PA

AUDIENCE = "cos-owner"
HEADER = "X-Portal-Owner-Assertion"
SUBJECT_PREFIX = "owner:"
ASSURANCE_PREFIX = "assurance:"
SERVICE_PREFIX = "service:"
EVENT_SUBJECT = "service:design-dev"             # Guild's Design/Dev agent (domains/guild/agents/dev_agent.py)
MC_REPLY_PATH = "/internal/cos/v1/mc-reply"      # MC's answer to a send through CoS (domains/cos/mc_send.py)


_ASSURANCE_PATHS = (
    "/ui/history/conversations",
    "/ui/send",
)


def _assurance_path(path):
    cleaned = (path or "").rstrip("/") or "/"
    if cleaned in _ASSURANCE_PATHS:
        return True
    if cleaned == "/ui/confer" and request.method in ("GET", "HEAD"):
        return True
    if cleaned.startswith("/ui/history/conversations/") and cleaned.endswith("/turns"):
        return True
    if cleaned.startswith("/ui/turn/"):
        return True
    return False


def _portal_may(subject, path):
    if subject == SUBJECT_PREFIX + "assurance-worker":
        return False
    return (subject.startswith(SUBJECT_PREFIX) and len(subject) > len(SUBJECT_PREFIX)) or \
        (subject.startswith(ASSURANCE_PREFIX) and len(subject) > len(ASSURANCE_PREFIX) and _assurance_path(path)) or \
        (subject == "service:mc" and path in ("/chat", MC_REPLY_PATH))


def _telegram_may(subject, path):
    return subject == "service:telegram" and path == "/chat"


def _event_may(subject, path):
    return subject == EVENT_SUBJECT and path == "/event"


def _config(environ):
    """({kid: (key, may)}, env, spend). Any two keys with the same kid are a configuration error: neither is used."""
    keys = {}
    for name, may in (("COS_OWNER_ASSERTION_KEY_FILE", _portal_may), ("COS_TELEGRAM_ASSERTION_KEY_FILE", _telegram_may),
                      ("COS_EVENT_ASSERTION_KEY_FILE", _event_may)):
        key = PA.load_key(environ.get(name))
        if key is None:
            continue
        if key[0] in keys:
            _log.warning("cos signed writes refused: two assertion keys share kid %s", key[0])
            return {}, None, None
        keys[key[0]] = (key, may)
    env = environ.get("COS_OWNER_ASSERTION_ENV") or None
    nonce_file = environ.get("COS_OWNER_ASSERTION_NONCE_FILE")
    return keys, env, (PA.NonceFile(nonce_file) if nonce_file else None)


def owner_writes_open(environ=None) -> bool:
    """Whether a page could send at all here now: the portal's key, the environment name and the nonce file are set. It
    admits nobody. The server's own send asks it, so that closing signed writes closes that too (queue_send.py)."""
    keys, env, spend = _config(os.environ if environ is None else environ)
    return bool(env and spend is not None and any(may is _portal_may for _key, may in keys.values()))


_CACHE = "minimoi.cos_owner_assertion"
_UAT_CACHE = "minimoi.cos_owner_assertion.uat"
MAX_BODY = 1_000_000          # default cap: owner writes are small JSON; uploads and audio pass their own route cap

_log = logging.getLogger(__name__)


class _TooLarge(Exception):
    pass


def verified_owner_write(environ=None, *, max_body=MAX_BODY):
    """The owner's id from the portal's signed assertion for THIS request, or None."""
    subject = verified_subject(environ, max_body=max_body)
    if subject and subject.startswith(SUBJECT_PREFIX) and len(subject) > len(SUBJECT_PREFIX):
        return subject[len(SUBJECT_PREFIX):]
    return None


def verified_assurance(environ=None, *, max_body=MAX_BODY):
    """The worker principal from a signed assurance subject, or None. Never an owner."""
    subject = verified_subject(environ, max_body=max_body)
    if subject and subject.startswith(ASSURANCE_PREFIX) and len(subject) > len(ASSURANCE_PREFIX):
        return subject[len(ASSURANCE_PREFIX):]
    return None


def verified_assurance_run(environ=None, *, max_body=MAX_BODY):
    """The run id bound into this signed worker request, or None."""
    from domains.cos.assurance_chats import RUN_QUERY, valid_run
    if verified_assurance(environ, max_body=max_body) is None:
        return None
    run = request.args.get(RUN_QUERY)
    return run if valid_run(run) else None


def verified_uat(environ=None, *, max_body=MAX_BODY) -> bool:
    """True when THIS request is a write the portal signed with the ``uat`` claim. Staging accepts that claim only
    from the UAT door on the standby host. Production accepts it only from the restricted assurance worker door.
    A conversation created by such a request is marked ``uat`` and never reaches Vault search. A header, a body
    field or an unsigned request can never say so."""
    env = os.environ if environ is None else environ
    env_name = (env.get("MINIMOI_ENV") or "").strip()
    role = (env.get("MINIMOI_ROLE") or "").strip()
    staging = env_name == "staging" and role == "standby"
    production = env_name in {"prod", "production"} and role == "production"
    if not (staging or production):
        return False
    return verified_subject(environ, max_body=max_body) is not None and request.environ.get(_UAT_CACHE) is True


def verified_subject(environ=None, *, max_body=MAX_BODY):
    """The subject ("owner:<id>" or "service:<name>") of the portal's signed assertion for THIS request, or None.
    Checked once per request (the nonce is spent on the first check; later checks in the same request reuse the
    answer, cached on the request itself, never on an app context that could outlive it). Every failure refuses; none
    is a 500. A held owner line sent with no page request has no assertion, and is not a worker turn."""
    if not has_request_context():
        return None
    cache = request.environ
    if _CACHE in cache:
        return cache[_CACHE]
    cache[_CACHE] = None
    header = request.headers.get(HEADER)
    if not header:
        return None
    keys, env, spend = _config(os.environ if environ is None else environ)
    if not keys or not env or spend is None:
        _log.warning("cos owner write refused: signed owner requests are not configured (COS_OWNER_ASSERTION_*)")
        return None
    def body():                                       # read only after the MAC and claims have passed
        length = request.content_length
        if (length is None and request.headers.get("Transfer-Encoding")) or (length or 0) > max_body:
            raise _TooLarge()                         # an unsized or oversized body is never read for an owner write
        return request.get_data(cache=True)
    chosen = keys.get(PA.claimed_kid(header))
    if chosen is None:
        return None
    key, may = chosen
    try:
        subject = PA.verify(header, key, audience=AUDIENCE, env=env, method=request.method,
                            target=PA.canonical_target(request.path, request.query_string),
                            body=body, spend=spend)
    except (PA.Refused, _TooLarge):
        return None
    except (sqlite3.Error, OSError):
        _log.exception("cos owner write refused: the spent-nonce store failed")
        return None
    if may(subject, request.path):                   # this key may sign this subject for this path (server-side map)
        cache[_CACHE] = subject
        cache[_UAT_CACHE] = (
            (subject.startswith(SUBJECT_PREFIX) or subject.startswith(ASSURANCE_PREFIX))
            and PA.claimed_uat(header)
        )
    else:
        _log.warning("cos signed write refused: key %s may not sign %s for %s", key[0], subject, request.path)
    return cache[_CACHE]
