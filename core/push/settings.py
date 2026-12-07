"""Phone push settings (#787), parsed once from the environment when the portal starts.

Nothing here reads a file or a secret: the VAPID private key is read only by ``vapid.load_key``, from the file named here.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

# The VAPID ``sub`` claim is sent to the push service with every request: always the no-reply role address, never a
# personal one (design, 4 Dec).
DEFAULT_CONTACT = "mailto:no-reply@minimoi.ai"
_CONTACT = re.compile(r"^mailto:no-?reply@[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)+$")
_PUBLIC = re.compile(r"^[A-Za-z0-9_-]{80,100}$")
_AGENT = re.compile(r"^[a-z][a-z0-9-]{1,31}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")

# Constants of the design (4 Dec).
TTL_S = 3600
URGENCY = "normal"
JOIN_S = 20                    # at most one push per partner per 20 s; anything sooner joins the next push
DAILY_CEILING = 200
VISIBLE_S = 45                 # the page reports a visible chat every 30 s; a message within 45 s of it is not pushed
FAILURES_MAX = 5               # a device is forgotten after 5 failed sends in a row (and at once on 404 or 410)
DEVICES_MAX = 10
TICK_S = 3.0                   # the push thread: Master Craftsman's new rows and the joined pushes that are due


def parse_raise_tokens(raw) -> dict:
    """``chief-of-staff:<sha256>`` → {sha256: agent}. Malformed entries are dropped, never guessed."""
    out = {}
    for part in str(raw or "").split(","):
        agent, _, digest = part.strip().partition(":")
        digest = digest.strip().lower()
        if _AGENT.match(agent) and _HEX64.match(digest):
            out[digest] = agent
    return out


@dataclass(frozen=True)
class Settings:
    enabled: bool = False
    root: Path | None = None
    key_file: str | None = None
    public_key: str | None = None
    contact: str = DEFAULT_CONTACT
    contact_ok: bool = True
    raise_tokens: dict = field(default_factory=dict)
    base_url: str = ""

    @classmethod
    def from_environ(cls, environ, *, base_url: str = "") -> "Settings":
        enabled = str(environ.get("MINIMOI_PUSH", "") or "").strip().lower() == "on"
        root = str(environ.get("MINIMOI_PUSH_DIR", "") or "").strip()
        public = str(environ.get("MINIMOI_PUSH_VAPID_PUBLIC", "") or "").strip()
        contact = str(environ.get("MINIMOI_PUSH_CONTACT", "") or "").strip().lower() or DEFAULT_CONTACT
        return cls(
            enabled=enabled,
            root=Path(root) if root else None,
            key_file=str(environ.get("MINIMOI_PUSH_VAPID_KEY_FILE", "") or "").strip() or None,
            public_key=public if _PUBLIC.match(public) else None,
            contact=contact,
            contact_ok=bool(_CONTACT.match(contact)),
            raise_tokens=parse_raise_tokens(environ.get("MINIMOI_PUSH_RAISE_TOKENS")),
            base_url=str(base_url or environ.get("BASE_URL", "") or "").rstrip("/"),
        )
