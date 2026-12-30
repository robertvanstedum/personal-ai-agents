"""Chief of Staff's side of the one waiting view (#788): the same view Master Craftsman answers from.

CoS's own saved-for-approval files are read here on each turn. Every other source comes from the portal's internal
listener (``GET /internal/mc/v1/waiting?without=cos_saved``), signed with CoS's owner-assertion key (audience
waiting-from-cos), the channel CoS's room approvals already use. No turn waits for the portal (#841): the scheduler keeps
a background copy of its answer, and the block says when that copy was read. Without a usable copy every source the
portal reads is named as unreadable: CoS never says "nothing waiting" then.

Off unless MINIMOI_OWNER_WAITING=1: no reader, and nothing in the turn. Read-only.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime

from core import current_state as cs
from core import owner_waiting as ow
from core.owner_waiting import agent_work
from domains.cos.background_copy import BackgroundCopy
from domains.cos.in_flight import _TZ

FLAG = "MINIMOI_OWNER_WAITING"
STATE_SWITCH = "MINIMOI_CURRENT_STATE"             # the portal's switch, read here too: "0" takes the state out
STATE_MISSING = ("[Current state: not loaded. What runs where, job health and what went into a release are not known in "
                 "this turn. Say so when asked; never guess.]")
PATH = "/internal/mc/v1/waiting"
AUDIENCE = "waiting-from-cos"
PORTALS = (
    "http://portal:5011",
    "http://minimoi-portal:5011",
    "http://portal:5001",
    "http://minimoi-portal:5001",
)
TIMEOUT = (1, 4)
_log = logging.getLogger("cos.owner_waiting")


def enabled(environ=None) -> bool:
    return (os.environ if environ is None else environ).get(FLAG) == "1"


def _door(environ):
    """(portal address, key file, environment name) for the signed request, or None when it is not set up here."""
    base = (environ.get("COS_WAITING_URL") or environ.get("COS_ROOM_APPROVE_URL") or "").strip().rstrip("/")
    key_file, env = environ.get("COS_OWNER_ASSERTION_KEY_FILE"), environ.get("COS_OWNER_ASSERTION_ENV")
    return (base, key_file, env) if base in PORTALS and key_file and env else None


def read_portal(environ, session=None) -> dict:
    """The portal's part of the view. Raises when it cannot be had, so a failed read is never taken for a view."""
    import requests
    from core import portal_assertion as PA
    base, key_file, env = _door(environ)
    query = "without=cos_saved"
    header = PA.sign(PA.load_key(key_file), audience=AUDIENCE, subject="service:cos", method="GET",
                     target=PA.canonical_target(PATH, query), body=b"", env=env)
    s = session or requests.Session()
    if hasattr(s, "trust_env"):
        s.trust_env = False
    r = s.get(f"{base}{PATH}?{query}", headers={"X-CoS-Assertion": header}, timeout=TIMEOUT, allow_redirects=False)
    if r.status_code != 200:
        raise ow.Unreadable(f"the portal answered HTTP {r.status_code}")
    return ow.from_json(r.content)


def portal_copy(environ, session=None) -> BackgroundCopy | None:
    """The background copy of the portal's part, not yet started. None when the view is off or not set up here."""
    if not enabled(environ) or _door(environ) is None:
        return None
    return BackgroundCopy("waiting list", lambda: read_portal(environ, session))


def _own_saved():
    from core.pending_actions.roots import cos_store
    store = cos_store()
    root = store.root if store is not None else None
    return ow.saved_for_approval(root, source="cos_saved", partner="Chief of Staff",
                                 where=lambda c: ("this chat (Confer), conversation " + (ow.safe_id(c) or "?")
                                                  + ": say yes there, or tap Approve"))


# Said here because the tool's own description names only an id; the server takes all of these (task_tools._status).
FIND_TASKS = ("To find tracked work Robert means, use cos_tasks with operation status and, as task_id, a few of his own words, the "
              "proposal's id or the task's id; without task_id it lists the recent work. Never ask him for an id.")


def _work(work) -> str:
    return "\n\n" + agent_work.block(work) + "\n" + FIND_TASKS


def block(environ=None, portal: BackgroundCopy | None = None) -> str:
    """CoS's per-turn block: "" when off; never raises, and never asks the portal."""
    environ = os.environ if environ is None else environ
    if not enabled(environ):
        return ""
    try:
        mine = ow.collect([("cos_saved", _own_saved)])
        held = portal.get() if portal is not None else None
        if held is not None:
            at = datetime.fromtimestamp(held.read_at, _TZ).strftime("%H:%M:%S on %d %B")
            return (ow.block(ow.merge(mine, held.value))
                    + f"\nThe portal's part of this list was read at {at} (Chicago time); CoS's own saved items, just now."
                    + _work(held.value.get("work")))
        reason = ("not loaded: no read of the portal in the last 5 minutes" if _door(environ) is not None
                  else "the portal is not configured for her here")
        return (ow.block(ow.merge(mine, ow.unreadable_view([s for s in ow.SOURCES if s != "cos_saved"], reason)))
                + _work({"unreadable": reason}))
    except Exception as exc:  # noqa: BLE001 - never fail her turn; never say nothing either
        _log.exception("owner waiting view failed")
        reason = f"the view failed ({type(exc).__name__})"
        return ow.block(ow.unreadable_view(list(ow.SOURCES), reason)) + _work({"unreadable": reason})


def state_block(environ=None, portal: BackgroundCopy | None = None, owner_text="") -> str:
    """What runs where and what is open, in the same words Master Craftsman gets (core/current_state), and what went into
    the last release when the owner's words ask for it. From the same background copy as ``block``, whose read time the
    header shows. "" when off; never raises, never asks the portal, and without a copy says that it is not loaded."""
    environ = os.environ if environ is None else environ
    if not enabled(environ) or environ.get(STATE_SWITCH) == "0":
        return ""
    try:
        held = portal.get() if portal is not None else None
        state = held.value.get("state") if held is not None else None
        if not state:
            return STATE_MISSING
        merged = ow.merge(ow.collect([("cos_saved", _own_saved)]), held.value)
        return cs.text({**state, "waiting": cs.waiting_counts(merged)}, owner_text)
    except Exception:  # noqa: BLE001 - never fail her turn
        _log.exception("the current state could not be shown")
        return STATE_MISSING
