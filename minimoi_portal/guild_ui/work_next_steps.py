"""Next steps without the owner (specs/mm13-path2.md, section 5): a step named on an assignment is queued by rule.

Off unless MINIMOI_THREAD_NEXT_STEPS=1. With it off nothing here runs and work threads behave as before.

The steps are fixed when Master Craftsman makes the assignment, and held in the thread record (threads_step13.sql). In each
pass of the Mac's sync, ``advance`` reads how a finished step ended and the record posts the step named for that outcome.
Only the report's last line is read, and only for one of three words. Nothing a report says goes into the next ask. Any
report without a clear word stops the plan, and it then waits for Master Craftsman."""
from __future__ import annotations

import logging
import os
import re

LOG = logging.getLogger(__name__)
OUTCOME = re.compile(r"[`*]*OUTCOME: (done|defect|blocked)[`*]*")
OUTDATED = "[Outdated answer to #"          # on answers from before section 14.1; now a line of its own says it (LATER)
TOLD = ("\nThis is a step of an assignment with named next steps. End your report with one line, exactly one of these:\n"
        "OUTCOME: done (you did what was asked)\nOUTCOME: defect (you found a fault in what you were asked to check)\n"
        "OUTCOME: blocked (you could not do it, you disagree, or something other than the named step should come next)\n"
        "Without that line, or with a PROPOSE line in its place, nothing further is queued and Master Craftsman decides.")
WHY = {"blocked": "the agent is blocked or disagrees", "defect": "the agent found a defect and no step was named for that",
       "done": "the next agent is no longer on the work", "unclear": "the report does not say clearly how the step ended",
       "superseded": "the ask was corrected", "cancelled": "the ask was called off",
       "cancel_requested": "the ask was called off", "revoked": "the agent is no longer on the work"}


def on():
    return os.environ.get("MINIMOI_THREAD_NEXT_STEPS") == "1"


def outcome_in(report):
    """done, defect or blocked when the last line that has words says exactly that; otherwise unclear."""
    from .work_threads import _last_line
    found = OUTCOME.fullmatch(_last_line(report))
    return found[1] if found and not report.startswith(OUTDATED) else "unclear"


def advance(store, blocked=()):
    """Settle every finished step once. A step that cannot be settled now (its work was stopped, the database is away)
    stays due and is looked at again in the next pass. ``blocked``: conversations with owner words not yet on the thread."""
    from . import work_delegation, work_threads as wt
    done = []
    for due in store.steps_due(wt.LEAD):
        if due["source_key"] in blocked:
            continue
        try:
            # The owner typed more while the agent worked: Master Craftsman reads it before anything follows.
            more = any(m["author"] == wt.LEAD and m["reply_no"] == due["no"] and m["body"].startswith(wt.LATER)
                       for m in wt._all(store, due["work"])[1])
            done.append(store.advance(due["work"], wt.LEAD, due["no"], "unclear" if more else outcome_in(due["body"]),
                                      work_delegation.PICKUP_S))
        except Exception as exc:
            LOG.warning("a next step was not settled (%s)", getattr(exc, "code", type(exc).__name__))
    return done


def plans(store, work, reader):
    """The plans on a work as ``reader`` sees them; none while the switch is off."""
    return store.plans(work, reader) if on() else []


def known(store, work, reader):
    """``plans`` where the caller goes on without them: the page, and the hand-over of an ask. An ask handed over without
    its outcome line only means that its step ends as unclear and goes to Master Craftsman."""
    try:
        return plans(store, work, reader)
    except Exception as exc:
        LOG.warning("next steps could not be read (%s)", type(exc).__name__)
        return []


def part_of(found, no):
    """Whether the ask at this number is a step of one of these plans."""
    return any(no == p["assignment"] or no in [s["message"] for s in p["steps"]] for p in found)


def words(plan, names):
    """One line on where a plan stands. Fixed words, names and numbers only, never a report's text."""
    ended = {r["step"]: r for r in plan["results"]}
    name = lambda who: names.get(who, who)
    out = []
    for s in plan["steps"]:
        when = f"step {s['step']} to {name(s['to'])}" + (", which may change files," if s["kind"] == "work" else "")
        if s["message"]:
            out.append(f"{when} queued by rule as message {s['message']}")
        elif s["after"] in ended:
            out.append(f"{when} not queued")
        else:
            out.append(f"{when} waits for step {s['after']} to end in “{s['on']}”")
    wait = plan["for_lead"]
    return (f"Next steps of the assignment in message {plan['assignment']} to {name(plan['to'])}: " + "; ".join(out) + "."
            + (f" It waits for Master Craftsman: {waiting(plan)}." if wait else ""))


def waiting(plan):
    """Why this plan waits for Master Craftsman, or an empty string."""
    wait = plan["for_lead"]
    return f"{WHY.get(wait['why'], 'it stopped')} (step {wait['step']}, message {wait['message']})" if wait else ""
