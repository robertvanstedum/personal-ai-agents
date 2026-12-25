"""Escalations with a severity: the fixed words and settings (specs/mm13-path2.md section 9).

Shared by the portal's rules, Master Craftsman's tool, the pages and the morning record. Nothing here reads a record or
sends anything. The one rule that matters for privacy is in ``phone``: a phone message is made only from this file's own
words, a level, two references and the names of the platform's agents, never from words a partner or an agent wrote.
"""
from __future__ import annotations

import logging
import os
import re

LOG = logging.getLogger(__name__)
SWITCH = "MINIMOI_ESCALATIONS"
MIN_LEVEL = "MINIMOI_ESCALATIONS_MIN_LEVEL"
LEVELS = ("S1", "S2", "S3")
MEANING = {"S1": "something is broken or at risk now", "S2": "work has stopped and needs the owner's decision",
           "S3": "for information"}

# kind: (what it is, in the owner's words; the line that goes to his phone)
RAISED_BY_LEAD = {
    "production": ("production", "Production is down or changed unexpectedly."),
    "secret": ("secret", "A secret may be exposed."),
    "rights": ("rights", "An agent acted outside its rights."),
    "blocked": ("work stopped", "An item is held and blocks the rest."),
    "disagreement": ("work stopped", "Two agents still disagree after one round."),
    "spend": ("spending", "A spending limit was passed."),
    "information": ("for information", "Master Craftsman left you a note."),
}
RAISED_BY_RULE = {                       # {who} is one of the platform's agent names, {n} a number
    "rights": ("rights", "{who} reported on a request that belongs to another agent. It was refused."),
    "no_answer": ("work stopped", "{who} has not answered after {n} follow-ups."),
    "plan_waiting": ("work stopped", "A plan has waited over {n} minutes for Master Craftsman."),
    "workshop_offline": ("workshop offline", "The Mac has not been heard from for {n} minutes and requests wait."),
    "recovered": ("recovered", "{who} answered after a follow-up."),
    "run_finished": ("run finished", "A chain of {n} steps ended with nothing left waiting."),
}
CHANGED = {"level": ", level changed", "acknowledged": ", Master Craftsman is on it", "resolved": ", settled"}
_REF = re.compile(r"T-[0-9a-f]{8}")


def on(environ=None) -> bool:
    return (os.environ if environ is None else environ).get(SWITCH) == "1"


def levels(environ=None) -> tuple:
    """The levels that go to the phone: down to the one the setting names. Unset or not a level means all of them, so a
    typing error never silences anything."""
    lowest = ((os.environ if environ is None else environ).get(MIN_LEVEL) or "S3").strip().upper()
    if lowest not in LEVELS:
        LOG.warning("%s is not one of %s: every level is sent", MIN_LEVEL, ", ".join(LEVELS))
        lowest = "S3"
    return LEVELS[:LEVELS.index(lowest) + 1]


def label(kind) -> str:
    return (RAISED_BY_LEAD.get(kind) or RAISED_BY_RULE.get(kind) or ("other",))[0]


def reference(no) -> str:
    return f"E-{int(no)}"


def phone(e) -> str:
    """The one line for the owner's phone. ``e`` is a row of the record; its ``words`` are never used."""
    ref = e.get("ref")
    on_thread = f" on {ref}" if isinstance(ref, str) and _REF.fullmatch(ref) else ""
    where = "More in MiniMoi" if e["severity"] == "S3" or e["state"] == "resolved" else "Answer in MiniMoi"
    return f"{e['severity']} · {label(e['kind'])}{on_thread}{CHANGED.get(e['change'], '')}: {e['line']} {where} ({reference(e['no'])})."
