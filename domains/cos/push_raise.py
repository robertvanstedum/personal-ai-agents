"""Chief of Staff's phone push call (#787): after her reply to the owner is saved, tell the portal.

One small, non-blocking call: ``POST <MINIMOI_PUSH_RAISE_URL>/internal/push/v1/raise`` with the bearer token read from
``MINIMOI_PUSH_RAISE_TOKEN_FILE`` (a file only the owner of the process may read), carrying the partner, the
conversation id and the turn id. Never the reply's text. The portal holds the subscriptions, the key and the caps.

* No URL or no token file in the environment: nothing is sent (push is off here).
* The call runs on its own daemon thread, with a short timeout: a reply never waits on it.
* A failure is logged once (again only after a call has succeeded) and never fails the reply.
"""
from __future__ import annotations

import json
import logging
import os
import stat
import threading
import urllib.error
import urllib.request

PATH = "/internal/push/v1/raise"
TIMEOUT_S = 5
_log = logging.getLogger("cos.push")
_state = {"warned": False}
_lock = threading.Lock()


def _token(path: str) -> str | None:
    try:
        info = os.stat(path)
        if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
            return None
        with open(path, encoding="utf-8") as fh:
            token = fh.read(512).strip()
    except (OSError, UnicodeDecodeError):
        return None
    return token if 32 <= len(token) <= 256 else None


def _post(url: str, token: str, body: bytes) -> int:
    request = urllib.request.Request(url, data=body, method="POST", headers={
        "Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=TIMEOUT_S) as response:      # noqa: S310 (internal URL from config)
        return response.status


def _failed(code: str):
    with _lock:
        if _state["warned"]:
            return
        _state["warned"] = True
    _log.warning("cos push: raise failed (%s); later failures are not logged until one succeeds", code)


def _call(url: str, token_file: str, body: bytes, post):
    try:
        token = _token(token_file)
        if token is None:
            _failed("token_file_unusable")
            return
        status = post(url, token, body)
        if 200 <= int(status) < 300:
            with _lock:
                _state["warned"] = False
        else:
            _failed(f"http_{int(status)}")
    except urllib.error.HTTPError as exc:
        _failed(f"http_{exc.code}")
    except Exception as exc:
        _failed(type(exc).__name__)


def reply_saved(conversation_id: str, turn_id: str, *, environ=None, post=None, wait: bool = False):
    """Chief of Staff's reply on this turn was saved for the owner. Returns the thread (None when nothing is sent);
    never raises."""
    try:
        env = os.environ if environ is None else environ
        base = str(env.get("MINIMOI_PUSH_RAISE_URL") or "").strip().rstrip("/")
        token_file = str(env.get("MINIMOI_PUSH_RAISE_TOKEN_FILE") or "").strip()
        if not base or not token_file or not base.startswith(("http://", "https://")):
            return None
        body = json.dumps({"partner": "chief_of_staff", "conversation_id": str(conversation_id),
                           "message_id": str(turn_id)}).encode("utf-8")
        thread = threading.Thread(target=_call, args=(base + PATH, token_file, body, post or _post), daemon=True,
                                  name="cos-push-raise")
        thread.start()
        if wait:
            thread.join(TIMEOUT_S + 1)
        return thread
    except Exception as exc:
        _failed(type(exc).__name__)
        return None
