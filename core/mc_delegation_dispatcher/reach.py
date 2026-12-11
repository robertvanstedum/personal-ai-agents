"""Could a delegated job start now: has a runner that does its agent's work been heard from lately? And the words for no.

11 Dec 2026, the owner: better to be told at the moment of asking that it cannot be delivered. The proposal card, the
reply to his yes, the job card and both partners say it from here. The longer rule that sends him a message when nobody
is asking is core/supervision/watch.py's.
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

CANT_START_S = 120      # a free runner polls every 20 s and a version 2 host calls every 30 s: four or more missed in a row
RESEARCH_MINUTES, BUILD_MINUTES = 30, 60        # jobs.Limits.deadline_s and BUILD_DEADLINE_S: a job past it is dropped
_ZONE = ZoneInfo("America/Chicago")             # the owner's clock


def does(capabilities, actor) -> bool:
    """Whether this runner can take a job the portal starts for ``actor``. The portal starts version 1 items (no route),
    which only a version 1 runner claims: its capabilities are an object. A version 2 host's list never counts."""
    return isinstance(capabilities, dict) and actor in (capabilities.get("cost_enforced_actors") or [])


def away(contacts, actor, within_s=CANT_START_S) -> dict | None:
    """``contacts``: DispatcherStore.runner_contacts(). None when a runner for ``actor`` was heard from within
    ``within_s``; else {"since": unix time of the last contact, or None when none was ever heard}."""
    mine = [r for r in contacts if does(r["capabilities"], actor)]
    if any((r["now"] - r["seen_at"]).total_seconds() < within_s for r in mine):
        return None
    return {"since": max(r["seen_at"] for r in mine).timestamp() if mine else None}


def _clock(at: float, now: float) -> str:
    then = datetime.fromtimestamp(at, _ZONE)
    same_day = then.date() == datetime.fromtimestamp(now, _ZONE).date()
    return then.strftime("%H:%M %Z" if same_day else "%d %b %H:%M %Z")


def line(found: dict, now: float) -> str:
    """The one sentence, for what ``away`` found."""
    heard = f"last heard {_clock(found['since'], now)}" if found.get("since") else "no runner has been heard from"
    return f"Your Mac can't be reached ({heard}), so this job can't start now."


def dropped(minutes: int) -> str:
    return f"A queued job is dropped if your Mac has not picked it up within {minutes} minutes."
