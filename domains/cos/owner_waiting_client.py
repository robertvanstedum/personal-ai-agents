"""Chief of Staff's side of the one waiting view (#788): the same view Master Craftsman answers from.

She reads her own saved-for-approval files here, and asks the portal for every other source over the internal
listener (``GET /internal/mc/v1/waiting?without=cos_saved``), signed with her owner-assertion key (audience
waiting-from-cos), the channel her room approvals already use. If the portal cannot be asked, every source it reads is
named as unreadable: she never says "nothing waiting" then.

Off unless MINIMOI_OWNER_WAITING=1. Read-only.
"""
from __future__ import annotations

import logging
import os

from core import owner_waiting as ow

FLAG = "MINIMOI_OWNER_WAITING"
PATH = "/internal/mc/v1/waiting"
AUDIENCE = "waiting-from-cos"
PORTALS = ("http://portal:5011", "http://minimoi-portal:5011")
TIMEOUT = (1, 4)
_log = logging.getLogger("cos.owner_waiting")


def enabled(environ=None) -> bool:
    return (os.environ if environ is None else environ).get(FLAG) == "1"


def _portal_view(environ, session=None) -> dict:
    import requests
    from core import portal_assertion as PA
    others = [s for s in ow.SOURCES if s != "cos_saved"]
    base = (environ.get("COS_WAITING_URL") or environ.get("COS_ROOM_APPROVE_URL") or "").strip().rstrip("/")
    key_file, env = environ.get("COS_OWNER_ASSERTION_KEY_FILE"), environ.get("COS_OWNER_ASSERTION_ENV")
    if base not in PORTALS or not key_file or not env:
        return ow.unreadable_view(others, "the portal is not configured for her here")
    query = "without=cos_saved"
    try:
        header = PA.sign(PA.load_key(key_file), audience=AUDIENCE, subject="service:cos", method="GET",
                         target=PA.canonical_target(PATH, query), body=b"", env=env)
        s = session or requests.Session()
        if hasattr(s, "trust_env"):
            s.trust_env = False
        r = s.get(f"{base}{PATH}?{query}", headers={"X-CoS-Assertion": header}, timeout=TIMEOUT,
                  allow_redirects=False)
        if r.status_code != 200:
            return ow.unreadable_view(others, f"the portal answered HTTP {r.status_code}")
        return ow.from_json(r.content)
    except (requests.RequestException, OSError, ValueError) as exc:
        return ow.unreadable_view(others, f"the portal could not be asked ({type(exc).__name__})")


def _own_saved():
    from core.pending_actions.roots import cos_store
    store = cos_store()
    root = store.root if store is not None else None
    return ow.saved_for_approval(root, source="cos_saved", partner="Chief of Staff",
                                 where=lambda c: ("this chat (Confer), conversation " + (ow.safe_id(c) or "?")
                                                  + ": say yes there, or tap Approve"))


def view(environ=None, session=None) -> dict:
    environ = os.environ if environ is None else environ
    mine = ow.collect([("cos_saved", _own_saved)])
    return ow.merge(mine, _portal_view(environ, session))


def block(environ=None, session=None) -> str:
    """Her per-turn block: "" when off; never raises."""
    environ = os.environ if environ is None else environ
    if not enabled(environ):
        return ""
    try:
        return ow.block(view(environ, session))
    except Exception as exc:  # noqa: BLE001 - never fail her turn; never say nothing either
        _log.exception("owner waiting view failed")
        return ow.block(ow.unreadable_view(list(ow.SOURCES), f"the view failed ({type(exc).__name__})"))
