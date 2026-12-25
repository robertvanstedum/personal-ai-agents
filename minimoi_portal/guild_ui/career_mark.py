"""What the owner says to mark a work thread as a career thread, or to take the mark off (specs/mm13-path2.md section 12).

It reads one thing: whether his own words say it, in one of a few plain sentences. It never looks at what a thread or a
message is about, so "Ask Codex to review my résumé" says nothing here. Callers must pass only a message the owner wrote
and the platform kept: a partner's, an agent's or a model's words must never reach ``read`` (work_threads.owner_marks is
the only caller that acts on it). When a sentence is unclear the answer is no mark, and the thread's record shows that."""
from __future__ import annotations

import re
from typing import NamedTuple


class Mark(NamedTuple):
    on: bool                     # True: a career thread. False: take the mark off
    ref: str | None = None       # the thread he named, or None for this conversation's own


# For Master Craftsman to give the owner. tests/mc_tools/test_career_mark.py checks that each one works.
SAY_OPEN, SAY_MARK, SAY_OFF = ("Start a thread on career.", "Mark this thread as career.",
                               "Take the career mark off this thread.")

_REF = r"(?P<ref>t-[0-9a-f]{8})"
_THREAD = r"(?:work\s+)?thread"
# What may stand before the sentence: a greeting, a name, politeness. Never a condition, a report or somebody else's name.
_LEAD = (r"\s*(?:[-*•]\s+)?(?:(?:hi|hey|hello|good\s+morning|ok|okay|yes|so|now|also|and|then|please|just|mc|master\s+craftsman|"
         r"let(?:'|’)?s|go\s+ahead\s+and|i(?:'d|’d|\s+would)\s+like\s+(?:you\s+)?to|i\s+(?:want|need)\s+(?:you\s+)?to|"
         r"(?P<asks>(?:can|could|would|will)\s+you))\b[\s,]*)*(?:(?:tell|ask)\s+(?:mc|master\s+craftsman)\s*(?:[:,]|\bto\b)?\s*)?")
_OPEN = r"(?:start|open|create|begin|set\s+up)\s+(?:me\s+)?(?:a|an|another|my)\s+(?:new\s+)?(?:separate\s+)?"
_OBJECT = rf"(?:(?:this|the|our)\s+{_THREAD}|(?:{_THREAD}\s+)?{_REF})"
_SAYS = r"(?:mark|label|flag|tag|treat|make|set)"
# Ends in "career thread": nothing else can be meant, so words may follow.
_ON_WHOLE = tuple(re.compile(_LEAD + p + r"\b(?P<tail>.*)", re.I | re.S) for p in (
    rf"{_OPEN}career\s+{_THREAD}",
    rf"{_SAYS}\s+(?:{_OBJECT}|this|it)\s+(?:as\s+|into\s+|to\s+be\s+)?a\s+career\s+{_THREAD}",
    rf"(?P<states>(?:{_OBJECT}|this|it)(?:\s+is|'s|’s)\s+(?:now\s+)?a\s+career\s+{_THREAD})"))
# Ends in "career": "career pages" or "career-related" is a subject, not a mark, so little may follow.
_ON_SHORT = tuple(re.compile(_LEAD + p + r"(?P<tail>(?![\w-]).*)", re.I | re.S) for p in (
    rf"{_OPEN}{_THREAD}\s+(?:on|about|for)\s+(?:my\s+)?career",
    rf"{_SAYS}\s+{_OBJECT}\s+(?:as\s+)?career",
    rf"(?P<states>{_OBJECT}(?:\s+is|'s|’s)\s+(?:now\s+)?(?:on\s+|about\s+|for\s+)?(?:my\s+)?career)"))
_OFF = tuple(re.compile(_LEAD + p + r"(?P<tail>(?![\w-]).*)", re.I | re.S) for p in (
    rf"(?:take|remove|drop|clear)\s+the\s+career\s+(?:mark|label|flag|tag)(?:\s+(?:off|from)(?:\s+of)?\s+{_OBJECT}|\s+off)?",
    rf"unmark\s+{_OBJECT}\s+as\s+(?:a\s+)?career(?:\s+{_THREAD})?",
    rf"(?P<states>(?:{_OBJECT}|this)\s+is\s+no\s+longer\s+(?:a\s+)?career(?:\s+{_THREAD})?)"))
_NEXT = r"and\s+(?:then\s+)?(?:ask|tell|have|get|send|hand|give|put|keep|mark|call|start|let|use|show|say)\b"
_TAIL_WHOLE = re.compile(r"\s*$|\s*[,:(]|\s+[-–—]\s|\s+(?:and|with|about|on|for|to|please|now|too|here|from|so|called|named)\b", re.I)
_TAIL_SHORT = re.compile(rf"\s*$|\s*:|\s+[-–—]\s|\s*,?\s*(?:please|now|too|here|{_NEXT}|"
                         r"with\s+(?:claude|codex|grok|both|you|master\s+craftsman|mc)\b)", re.I)
# "… if Codex agrees", "… but not yet": not said now. Looked for only up to the next instruction.
_HELD = re.compile(r"\b(?:if|unless|once|when|whenever|after|before|until|should|might|maybe|perhaps|not|never|don(?:'|’)?t|"
                   r"later|tomorrow|tonight|soon|example)\b", re.I)


def _one(clause: str, end: str) -> Mark | None:
    """The mark one sentence makes, or None. ``end`` is the character that closed it."""
    for patterns, on, tails in ((_ON_WHOLE, True, _TAIL_WHOLE), (_ON_SHORT, True, _TAIL_SHORT), (_OFF, False, _TAIL_SHORT)):
        for pattern in patterns:
            m = pattern.fullmatch(clause)
            if not m or not tails.match(m["tail"]):
                continue
            said = m.groupdict()
            if end == "?" and (said.get("states") or not said.get("asks")):      # he asks whether, he does not say so
                continue
            if _HELD.search(re.split(r":|\band\b", m["tail"], maxsplit=1, flags=re.I)[0]):
                continue
            ref = said.get("ref")
            return Mark(on, "T-" + ref[2:].lower() if ref else None)
    return None


def read(text) -> list[Mark]:
    """The marks the owner's own message makes, at most one for each thread. Quoted, fenced and block-quoted text is left
    out, and so is everything after a line that ends with a colon: there he usually passes on what somebody else wrote.
    Two sentences that contradict each other about a thread make no mark on it."""
    from .agent_ask import _owner_visible
    visible = _owner_visible(text) if isinstance(text, str) else None
    found: dict = {}
    for m in re.finditer(r"([^.!?;\n]*)([.!?;\n]|$)", visible or ""):
        mark = _one(m[1], m[2])
        if mark:
            found.setdefault(mark.ref, set()).add(mark.on)
        if m[2] in ("\n", "") and m[1].rstrip().endswith(":"):
            break
    return [Mark(on.pop(), ref) for ref, on in found.items() if len(on) == 1]


def after(prefix: str) -> str:
    """The words before an instruction without a leading "Start a career thread and": what is left is judged as before
    (agent_ask.owner_ask_proposal). Anything else in the prefix is returned unchanged."""
    m = re.fullmatch(r"(.*?)\s*,?\s*\band(?:\s+then)?\s*", prefix, re.I | re.S)
    return "" if m and _one(m[1], "") else prefix
