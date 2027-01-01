"""Sorts a line the owner sent to Master Craftsman into a platform command or conversation, without running anything.

Serves specs/in-flight-notes.md, section 5 (step A of SPEC_CONFER_INFLIGHT_NOTES v0.8): held conversation lines are
answered together, and a platform command goes alone. For that the platform must know a command when it sees one
before it acts on it. Each of Master Craftsman's platform commands has one recogniser here, built on the parser that
command itself uses, so the two cannot drift apart silently.

A recogniser is deliberately wider than its command. It answers "does this line have the shape of my command?" and
ignores whether the feature is on or anything is waiting. A line wrongly called a command goes alone and is handled
exactly as it is today. A command wrongly called conversation would be hidden from the platform inside a joined
message; that is the error this module exists to prevent. A recogniser that raises counts as "command" for the same
reason. Nothing here reads a store, writes anything or calls a model.
"""
from __future__ import annotations

import re

COMMAND, CONVERSATION = "command", "conversation"

# A short answer that reads as a yes or a no. On Master Craftsman these answer his proposals, cards and decisions and
# are platform commands while something waits; they are never joined with conversation (v0.7 section 4, item 2).
_ANSWER = re.compile(r"^(?:yes|yep|yeah|ja|no|nope|nein|ok|okay|approved?|approve (?:it|both|them|all)|confirm(?:ed)?|"
                     r"cancel|send it|go ahead|do it|drop(?: it)?|stop(?: it)?)\b[\s\S]{0,40}$", re.I)


def _register(text):
    from .. import mc_registers
    return mc_registers.ADD.fullmatch(text) is not None


def _library(text):
    from .. import mc_library
    try:
        return mc_library.parse(text) is not None
    except ValueError:
        return True                                   # a malformed save is still the library's to refuse


def _board(text):
    from .. import board_commands
    return board_commands.parse(text) is not None


def _action(text):
    from .. import owner_actions
    return owner_actions.parse(text, None) is not None


def _guest(text):
    from core.mc_domain_actions import guest_commands
    return guest_commands.parse(text) is not None


def _lesson(text):
    from core.mc_lessons import commands
    return commands.parse(text) is not None


def _send_card(text):
    from .. import api, card_context, send_cards
    from ..handoff_continuity import NAVIGATION
    t = text.strip()
    return bool(api._BARE_CARD_REPLY.match(t) or NAVIGATION.fullmatch(text) or card_context.candidate(text)
                or send_cards.parse_reply(text)       # yes S-n, no S-n, edit S-n: words
                or send_cards._IT.match(t) or send_cards._PER.match(t) or send_cards.propose(text, ()))


def _tool_proposal(text):
    from core.mc_tools.proposals import parse, spoken_named
    return parse(text) is not None or parse(spoken_named(text)) is not None


def _decision(text):
    from .. import supervision
    return supervision.parse(text) is not None


def _waiting(text):
    from .. import action_waiting
    return len(text) <= 60 and action_waiting._COMMAND.match(text.strip()) is not None


def _job(text):
    from .. import jobs, jobs_api
    return jobs.interpret(text) is not None or jobs_api._DELEGATE.match(text.strip()) is not None


# One recogniser per platform command, under the name of the function that carries the command out (api.py
# PLATFORM_COMMANDS, and jobs_api.job_command). A test holds that the two lists name the same commands.
def _assurance(text):
    from core import assurance_commands as sa
    return sa.active() and sa.parse(text) is not None


def _model(text):
    from core.model_routes import ask
    return ask.claims(text, "mc")


RECOGNISERS = {
    "_owner_model_command": _model,
    "_owner_assurance_command": _assurance,
    "_owner_register_command": _register, "_owner_library_command": _library, "_owner_board_command": _board,
    "_owner_action_command": _action, "_owner_guest_command": _guest, "_owner_lesson_command": _lesson,
    "_owner_send_card_command": _send_card, "_owner_tool_proposal_command": _tool_proposal,
    "_owner_decision_command": _decision, "_owner_waiting_command": _waiting, "job_command": _job,
}


def claimed_by(text) -> str | None:
    """The name of the first command whose shape this line has, else None. Callers must not read None as "the
    platform will not act on it": use kind(), which also counts short answers and slash lines."""
    if not isinstance(text, str):
        return "not_text"
    for name, mine in RECOGNISERS.items():
        try:
            if mine(text):
                return name
        except Exception:
            return name                                # unsure is a command: it goes alone, as today
    return None


def command(text) -> bool:
    """True when the platform itself would act on this line: it has the shape of one of the platform commands, or
    starts with "/". This is the sort applied before the button the owner chose (SPEC_CONFER_INFLIGHT_NOTES v0.8
    section 4, items 2 and 3): with Send now such a line is held first and carried out by the platform when the
    reply ends, and is never handed to the model. A bare yes or no that names nothing is not a command here: it
    answers nothing by itself, grants nothing, and with Send now it is conversation."""
    if not isinstance(text, str) or not text.strip():
        return False
    return text.strip().startswith("/") or claimed_by(text) is not None


def alone(text) -> bool:
    """True for a conversation line the platform still treats in a way of its own when it is sent by itself: a
    request to deliver a file, which is answered as a checked delivery. Such a line is never joined with others,
    so the joined words are never read to decide that."""
    try:
        from .. import mc_deliveries
        return bool(mc_deliveries.requested(text))
    except Exception:
        return True


def kind(text) -> str:
    """COMMAND or CONVERSATION for one line of the owner's. Guarantees only this: a line it calls CONVERSATION has the
    shape of no platform command, so it may be joined with other conversation lines. It never says a command will
    succeed, and it never looks at files, topic items or what is waiting."""
    if not isinstance(text, str) or not text.strip():
        return COMMAND
    t = text.strip()
    if t.startswith("/") or _ANSWER.match(t) or claimed_by(text) is not None:
        return COMMAND
    return CONVERSATION
