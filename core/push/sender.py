"""Building and sending one phone notification (#787).

The payload is Declarative Web Push JSON (WebKit, iOS/iPadOS 18.4 and later): ``web_push: 8030`` and a
``notification`` with a non-empty ``title`` and the required ``navigate`` URL, which the browser opens on a tap. The
service worker (``/sw.js``) shows the same JSON on older systems and on desktop browsers.

What the lock screen may show is fixed: the title is the partner's name, the body is always "New message". The
message text never enters the payload. The link travels only inside the encrypted payload.

Encryption (RFC 8291, aes128gcm) and the VAPID signature (RFC 8292) sit behind one function, ``seal``, which is the only
code that imports ``pywebpush``/``py_vapid``; tests replace it. The HTTP POST is ``post`` (``requests``); tests replace
it too. Nothing here logs an endpoint, a key or a response body: results are status codes or fixed codes.
"""
from __future__ import annotations

import json
import re
import time
from urllib.parse import urlsplit

from .settings import TTL_S, URGENCY

BODY = "New message"
TEST_TITLE = "mini-moi"
TEST_BODY = "Test notification"
PAYLOAD_MAX = 3000                       # far below the 4 KB push services accept
HTTP_TIMEOUT_S = 10
VAPID_EXP_S = 12 * 3600

PARTNERS = {"master_craftsman": "Master Craftsman", "chief_of_staff": "Chief of Staff"}
# RFC 8030 Topic: at most 32 characters of the URL-safe base64 alphabet. One per partner, so messages that wait while
# the phone is offline collapse into one. Letters only: Apple's push service (web.push.apple.com) refuses a topic with
# "-" as 400 BadWebPushTopic although RFC 8030 allows it; "minimoitest" got 201 on production, 5 Dec 2026 (#790).
TOPICS = {"master_craftsman": "mastercraftsman", "chief_of_staff": "chiefofstaff", "test": "minimoitest"}
TOPIC_RE = re.compile(r"^[A-Za-z0-9]{1,32}$")      # what every push service accepts, Apple's included


def payload(title: str, navigate: str, *, body: str = BODY, app_badge: int | None = None) -> dict:
    """The Declarative Web Push message. ``navigate`` is an absolute URL on this site."""
    notification = {"title": title, "body": body, "navigate": navigate, "lang": "en", "dir": "ltr", "silent": False}
    if app_badge is not None:
        notification["app_badge"] = max(0, int(app_badge))
    return {"web_push": 8030, "notification": notification}


def encode(message: dict) -> bytes:
    raw = json.dumps(message, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(raw) > PAYLOAD_MAX:
        raise ValueError("payload_too_large")
    return raw


def headers_for(topic: str) -> dict:
    return {"TTL": str(TTL_S), "Urgency": URGENCY, "Topic": topic}


def seal(subscription: dict, data: bytes, *, key, contact: str, headers: dict, now: float | None = None):
    """(endpoint, headers, body) ready to POST: the payload encrypted for this subscription (aes128gcm) and the VAPID
    Authorization header. The one place that uses pywebpush; replaced in tests (pywebpush is pinned in
    docker/requirements.portal.txt)."""
    from py_vapid import Vapid
    from pywebpush import WebPusher
    endpoint = subscription["endpoint"]
    parts = urlsplit(endpoint)
    encoded = WebPusher({"endpoint": endpoint, "keys": dict(subscription["keys"])}).encode(data, "aes128gcm")
    out = dict(headers)
    out.update({"Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream"})
    claims = {"sub": contact, "aud": f"{parts.scheme}://{parts.netloc}",
              "exp": int(now if now is not None else time.time()) + VAPID_EXP_S}
    out.update(Vapid(private_key=key.private).sign(claims))
    return endpoint, out, encoded["body"]


def post(endpoint: str, headers: dict, body: bytes) -> int:
    """POST to the push service; the status code. Redirects are never followed."""
    import requests
    response = requests.post(endpoint, headers=headers, data=body, timeout=HTTP_TIMEOUT_S, allow_redirects=False)
    return int(response.status_code)


def send_one(entry: dict, data: bytes, *, key, contact: str, topic: str, seal_fn=seal, post_fn=post, now=None):
    """One device: its HTTP status, or a fixed code when nothing was sent (``seal_failed``) or the request failed
    (``http_failed:<ExceptionName>``). Never raises, never returns text from the push service."""
    try:
        endpoint, headers, body = seal_fn({"endpoint": entry["endpoint"], "keys": entry["keys"]}, data, key=key,
                                          contact=contact, headers=headers_for(topic), now=now)
    except Exception:
        return "seal_failed"
    try:
        return post_fn(endpoint, headers, body)
    except Exception as exc:
        return f"http_failed:{type(exc).__name__}"[:40]
