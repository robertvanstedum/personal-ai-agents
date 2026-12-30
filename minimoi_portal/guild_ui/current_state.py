"""The portal's side of the current-state block (core/current_state; specs/current-state-block-2026-12-30.md): when a
turn carries it, and which files on this host it is read from.

On unless MINIMOI_CURRENT_STATE=0. ``block`` is for Master Craftsman's turns with the configured owner. Chief of Staff
gets the same state with the waiting view she already reads (``for_partner``; domains/cos/owner_waiting_client.py).
"""
from __future__ import annotations

from core import current_state as cs

from . import jobs_health

SWITCH = "MINIMOI_CURRENT_STATE"
RELEASE_DIR = cs.RELEASE_DIR
HEALTH_ROOT = jobs_health.ROOT
RECORD_UID = 0                          # root writes the release records


def enabled(environ) -> bool:
    return (environ or {}).get(SWITCH) != "0"


def attached(principal, environ, kind) -> bool:
    """Whether this turn carries the block. ``kind``: the chat partner's backend. "cos" is Chief of Staff, whose own
    service adds it, so it is not added twice."""
    return enabled(environ) and kind != "cos" and bool(principal) and principal == jobs_health._owner(environ or {})


def _state(environ, waiting=None, jobs=True, now=None):
    from . import cfg
    from .mc_tools_wiring import host_facts
    try:
        base_url = cfg().get("base_url")
    except Exception:                                   # noqa: BLE001 - no mount here: the setting or the record decides
        base_url = ""
    return cs.collect(release_dir=RELEASE_DIR, health_root=HEALTH_ROOT, role=host_facts(environ, base_url)["role"],
                      jobs=jobs and environ.get("MINIMOI_MC_JOBS_HEALTH") != "0", waiting=waiting, now=now, uid=RECORD_UID)


def block(environ, *, owner_text="", seen=None, now=None) -> str:
    """``seen``: what owner_waiting.context_block noted of the view it built in this turn; {} where that view is off.
    ``owner_text``: his words, which bring what went into the release when they ask for it."""
    waiting = cs.waiting_counts(seen["view"]) if seen else None
    return cs.text(_state(environ, waiting, now=now), owner_text)


def for_partner(environ) -> dict:
    """The state for Chief of Staff's service, without the counts: she counts from her own merged list."""
    return cs.to_wire(_state(environ))


def deploys_line(environ) -> str:
    """The voices' release line, from the records the typed block reads. With the switch off, or nothing recorded for
    this host, the last recorded deployment (release_context.summary, which raises when there is none)."""
    line = cs.voice_line(_state(environ, jobs=False)) if enabled(environ) else ""
    if line:
        return line
    from . import release_context
    return release_context.summary()
