"""The cube (INIT-2026-0038, Pillar 2): what is owed, and whether this installation is well. No model anywhere here.

    obligations.py   every ask in the record becomes something owed, closed only by proof
    status.py        the dated answer to "is it well": yes, no, or cannot say
    warn.py          who is told when it is not, and the signal to the outside service
    where.py         how things stand, in front of what a partner is told on a turn
    judgments.py     what was decided, judged and learned, what it rested on and what came of it
    turns.py         one row for each partner turn: model, what was handed over, how it ended
    passes.py        the timer that runs them

Off unless MINIMOI_CUBE_OBLIGATIONS=1 and MINIMOI_CUBE_STATUS=1 (and MINIMOI_CUBE_NOTIFY=1 to tell anyone), each with the record itself (MINIMOI_OCCURRENCES).
"""
from __future__ import annotations

import os

OBLIGATIONS, STATUS = "MINIMOI_CUBE_OBLIGATIONS", "MINIMOI_CUBE_STATUS"
PLACES = {"ec2": "production", "dev": "staging"}             # the same hosts, in words the owner reads


def enabled(flag, environ=None) -> bool:
    from core import occurrences
    env = os.environ if environ is None else environ
    return env.get(flag) == "1" and occurrences.enabled(env)


def host(environ=None) -> str:
    """This host by the name its own watchdog signs with (scripts/jobs/host_watchdog.sh): production's is ``ec2``."""
    env = os.environ if environ is None else environ
    return "ec2" if env.get("MINIMOI_ROLE") == "production" else "dev"
