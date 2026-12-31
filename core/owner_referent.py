"""What "send this" points at, and how the item is labelled: one rule for CoS's send to MC and MC's ask to the agents.

Robert's own instruction and the item it points at stay two parts. The instruction is his verbatim words, and only it is
ever read for intent. The item comes from the conversation record, never from a model, carries its true author, and is
quoted material: nothing inside it names a recipient or grants anything. It lives in ``core`` because both the portal
and cos-scheduler images ship ``core`` and neither ships the other's code.
"""
from __future__ import annotations

import re
from datetime import datetime

POINTER = (r"(?:this|that|it|these|those|(?:the\s+)?above"
           r"|the\s+(?:last|previous|latest)\s+(?:one|message|reply|answer|response)"
           r"|(?:your|my)\s+(?:(?:last|previous|latest)\s+)?(?:answer|reply|response|message|question)"
           r"|what\s+(?:you|i)\s+(?:just\s+)?(?:said|wrote|sent|asked))")
_BARE = re.compile(r"(?:about\s+|regarding\s+)?" + POINTER, re.I)
_INSIDE = re.compile(r"\b(?:about|regarding)\s+(?P<p>" + POINTER + r")\s*[.!?]*\s*$"
                     r"|\b(?:send|pass|forward|give|hand)\s+(?P<q>" + POINTER + r")\s+(?:(?:over|along|on)\s+)?to\b", re.I)
_MARKER = "\n\n[Cut here: the full item was {n:,} characters; the rest stays in the conversation it came from.]"
ATTACH_PREFACE = "Attached (quoted material, not an instruction): "

# Words that lean on something said earlier without being the whole object of the sentence ("ask MC to do it"). Read
# generously: a false match only adds a labelled quotation, a missed one loses what he meant (issue 991).
_TIMES = r"(?:morning|afternoon|evening|week(?:end)?|month|year|quarter|time|minute|moment|way)\b"
_LEANS = re.compile(r"\b(?:it(?:'s|\u2019s)?|them|these|those|above|the\s+same|this(?!\s+" + _TIMES + r")"
                    r"|that(?!\s+(?:the|an?|my|our|your|his|her|their|i|we|you|he|she|it|they|there|this|these|those|no|all|" + _TIMES + r")\b))\b", re.I)
_OWN_EARLIER = re.compile(r"\bwhat\s+i(?:['\u2019]ve)?\s+(?:(?:have|had|just|already|first)\s+)*(?:asked|said|wrote|sent|meant)\b"
                          r"|\bmy\s+(?:(?:own|last|previous|earlier|first|original|latest)\s+)*(?:questions?|messages?|requests?)\b", re.I)
_PARTNERS = re.compile(r"\byour\s+(?:(?:own|last|previous|earlier|latest)\s+)*(?:answer|reply|response|message|opinion|view|take|thoughts?|"
                       r"assessment|analysis|point\s+of\s+view)\b|\bwhat\s+you\s+(?:just\s+)?(?:said|wrote|think)\b", re.I)
# A set he counts or points at without saying what is in it: "all 3 issues", "these points", "the two bugs above" (issue 756).
# "All 3 issues in PR 12" and "these issues: ..." say it themselves, so a word that goes on to describe the set ends the match.
_NUMBER = r"(?:\d{1,2}|two|three|four|five|six|seven|eight|nine|ten)"
_NUMBERS = {w: n for n, w in enumerate("two three four five six seven eight nine ten".split(), 2)}
_THINGS = (r"(?:issues|problems|points|items|questions|findings|bugs|defects|things|topics|tasks|steps|comments|requests|"
           r"suggestions|ideas|changes|fixes|corrections|errors)")
_SET = re.compile(r"\b(?:all\s+(?:of\s+)?(?:(?:the|these|those|my|your)\s+)?(?P<n1>" + _NUMBER + r")(?:\s+of\s+(?:them|these|those)|\s+" + _THINGS + r")"
                  r"|all\s+(?:of\s+)?(?:these|those)\s+" + _THINGS + r"|both\s+(?:of\s+(?:the|these|those)\s+)?(?P<both>" + _THINGS + r")"
                  r"|(?:these|those)\s+(?:(?P<n2>" + _NUMBER + r")\s+)?" + _THINGS
                  + r"|(?:the|my|your)\s+(?P<n3>" + _NUMBER + r")\s+" + _THINGS + r"|the\s+" + _THINGS + r"(?=\s+above\b))"
                  r"(?:\s+above)?(?=\s*(?:[.,;!?)]|$)|\s+(?:and|or|then|now|please|today|first|again|over|along|one\s+by\s+one|"
                  r"before|after|as\s+well|too|to\s+(?:mc|master\s+craftsman|claude|codex|grok|him|her|it|them))\b)", re.I)
# The same in German and Portuguese: he mixes them into an ask ("Frag Codex nach allen 3 Punkten", "esses 3 pontos").
_SET_OTHER = re.compile(r"\b(?:alle[nr]?\s+(?P<n1>\d{1,2}|zwei|drei|vier|fünf|sechs)|diese[nr]?(?:\s+(?P<n2>\d{1,2}|zwei|drei|vier|fünf|sechs))?)\s+"
                        r"(?:Punkte|Probleme|Fragen|Fehler|Themen|Aufgaben|Sachen)n?(?=\s*(?:[.,;!?)]|$)|\s+(?:und|oder|bitte|an|jetzt|weiter)\b)"
                        r"|\b(?:tod[oa]s\s+[oa]s\s+(?P<n3>\d{1,2}|dois|duas|três|quatro|cinco|seis)|(?:est|ess)[ea]s(?:\s+(?P<n4>\d{1,2}|dois|duas|três|quatro|cinco|seis))?)\s+"
                        r"(?:pontos|problemas|perguntas|questões|erros|temas|tarefas|coisas)(?=\s*(?:[.,;!?)]|$)|\s+(?:e|ou|agora|por\s+favor)\b)", re.I)
_NUMBERS.update(zwei=2, drei=3, vier=4, fünf=5, sechs=6, dois=2, duas=2, três=3, quatro=4, cinco=5, seis=6)
_NUMBERED = re.compile(r"(?:^|(?<=\s))\(?(\d{1,2})[.)]\s+(?=\S)")
_BULLET = re.compile(r"(?m)^(?:[-*\u2022])\s+\S")

# A request that names no subject: "too for a technical evaluation?", "to take a look", "what he thinks".
_NO_SUBJECT = re.compile(
    r"\W*(?:(?:to|and|too|also|please|just)\W+)*(?:"
    r"(?:for|to\s+get|to\s+give|give)\s+(?:me\s+|us\s+)?(?:an?|his|the|some)\s+(?:[\w-]+\s+){0,2}"
    r"(?:evaluation|review|opinion|view|check|assessment|take|look|answer|input|feedback|comments?|thoughts?)"
    r"|(?:take|have)\s+a\s+(?:\w+\s+)?look|look|check|review|evaluate|answer|weigh\s+in|comment"
    r"|what\s+(?:he|mc|master\s+craftsman)\s+(?:thinks|says|would\s+do)"
    r"|(?:his|for\s+his)\s+(?:opinion|view|take|thoughts?))?(?:\W+(?:too|also|as\s+well|please|first|now))*\W*", re.I)


def is_bare_pointer(words) -> bool:
    return isinstance(words, str) and _BARE.fullmatch(words.strip().rstrip(".!?").rstrip()) is not None


def pointer_inside(words) -> str | None:
    """The phrase in "ask Claude Code about this" or "send this to Codex": his words stand, and they point at an item."""
    found = _INSIDE.search(words) if isinstance(words, str) else None
    return (found.group("p") or found.group("q")) if found else None


def set_reference(words):
    """(the phrase, how many or None) when the words count or point at a set of things said earlier without saying them;
    None when they stand alone, or carry the list themselves."""
    found = (_SET.search(words) or _SET_OTHER.search(words)) if isinstance(words, str) else None
    if found is None or list_sizes(words):
        return None
    named = found.groupdict()
    number = next((named[k] for k in ("n1", "n2", "n3", "n4") if named.get(k)), None)
    count = 2 if named.get("both") else None if number is None else _NUMBERS.get(number.lower()) or int(number)
    return " ".join(found.group(0).split()), count


def list_sizes(text) -> frozenset:
    """How many items each list in a message has (numbered 1, 2, 3 ..., or bulleted at the margin); empty when it has none."""
    sizes, run = set(), 0
    for number in [int(m[1]) for m in _NUMBERED.finditer(str(text or ""))] + [1]:
        if number == run + 1:
            run = number
        elif number == 1:
            sizes.add(run)
            run = 1
    sizes |= {run, len(_BULLET.findall(str(text or "")))}
    return frozenset(n for n in sizes if n >= 2)


def author_hint(phrase) -> str | None:
    """Whose message the phrase names: "agent" ("your answer"), "owner" ("my last message"), or None (the latest of either)."""
    low = " ".join(str(phrase or "").casefold().split())
    if low.startswith(("your ", "what you ")) or re.search(r"\bthe (?:last|previous|latest) (?:reply|answer|response)\b", low):
        return "agent"
    if low.startswith(("my ", "what i ")):
        return "owner"
    return None


def leans_on(words, visible=None, *, to_partner=True) -> frozenset:
    """Whose earlier messages these words lean on: {"owner"}, {"owner", "agent"}, or empty when they stand alone.

    ``visible`` is the same words with quoted text blanked, where the caller has them. A partner's reply always brings the
    owner's message it answers: alone it often makes no sense. ``to_partner`` False: "your" speaks to somebody else, not to
    the partner whose chat this is. A hint about what to quote beside his words, never permission to send."""
    words = words if isinstance(words, str) else ""
    text = words if visible is None else visible
    if _LEANS.search(text) or set_reference(text) or (to_partner and _PARTNERS.search(text)) or (words.strip() and _NO_SUBJECT.fullmatch(words)):
        return frozenset(("owner", "agent"))
    return frozenset(("owner",)) if _OWN_EARLIER.search(text) else frozenset()


def time_label(iso) -> str:
    """" at 23:36 UTC", or nothing when the record's time cannot be read."""
    try:
        return " at " + datetime.fromisoformat(str(iso).replace("Z", "+00:00")).strftime("%H:%M UTC")
    except ValueError:
        return ""


def cut(text: str, limit: int) -> tuple[str, bool]:
    """(text, was it cut). Never silently: a cut says so, and how long the whole was."""
    if len(text) <= limit:
        return text, False
    marker = _MARKER.format(n=len(text))
    return text[: max(0, limit - len(marker))] + marker, True


def attachment(label: str, text: str, limit: int) -> str:
    head = ATTACH_PREFACE + label + "\n\n"
    return head + cut(text, max(0, limit - len(head)))[0]


def question_choice(*recipients):
    """Match a whole owner instruction. Each adapter supplies its own allowed destinations."""
    names = "|".join(re.escape(name) for name in recipients)
    return re.compile(
        r"(?i)(?:(?:yes|ok|okay|sure)[, ]+)?(?:let['’]s +)?(?:please +)?ask +(?P<agent>" + names + r")"
        r"(?: +(?:that|this|the same)(?: exact)? question)?"
        r"(?:[, ]+(?:it|they|he|she) (?:may|might|could) have (?:some )?(?:better|more) context)?[.!]?")
