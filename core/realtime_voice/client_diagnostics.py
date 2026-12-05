"""#799: a voice page's line, microphone and audio changes, as one server log line.

The owner's screen-sleep test (5 Dec 2026) could not be read from the logs: the call went silent while the page kept
posting, and nothing said what the phone's connection, microphone or audio did, or which browser it was. The OpenAI
adapter now reports those changes as "diagnostic" events, and the direct page and the Master Craftsman walk send them
here. A diagnostic is state, never content: a fixed set of fields, each a short plain token, and the browser's name.
Anything else in the body is dropped, and a body with no known kind is refused.
"""
from __future__ import annotations

import re

KINDS = frozenset({"client", "connection", "ice", "visibility", "mic", "audio", "stall", "lost"})
FIELDS = ("state", "direction", "why", "visibility", "error")
MAX_BYTES = 2048
_TOKEN = re.compile(r"[^A-Za-z0-9_.:-]")
_UA = re.compile(r"[^A-Za-z0-9_.:;,()/+ -]")


def _token(value, limit=40):
    return _TOKEN.sub("", str(value))[:limit] if isinstance(value, (str, int, float)) and not isinstance(value, bool) else ""


def client_line(body) -> str | None:
    """`kind=mic state=muted ... ua="..."` for a valid diagnostic, else None."""
    if not isinstance(body, dict) or not isinstance(body.get("kind"), str) or body["kind"] not in KINDS:
        return None
    parts = [f"kind={body['kind']}"]
    for name in FIELDS:
        value = _token(body.get(name))
        if value:
            parts.append(f"{name}={value}")
    at = body.get("at")
    if isinstance(at, (int, float)) and not isinstance(at, bool) and 0 < at < 1e14:
        parts.append(f"at_ms={int(at)}")
    ua = body.get("ua")
    if isinstance(ua, str) and ua.strip():
        parts.append('ua="%s"' % _UA.sub("", ua)[:300])
    return " ".join(parts)
