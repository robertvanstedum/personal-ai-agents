"""Whether an utterance is a message to an agent, judged on the parsed subject.

The verb and the agent may sit anywhere after "could you", "can you", "please",
or "I want you to". A short subject is empty. A longer one is saved and shown.
A ticket, a specification, or any other change is not decided here: that line
keeps the spoken yes the direct path already uses.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

VERBS = (
    "tell", "ask", "message", "contact", "notify", "ping",
)
_AGENT = r"(?:claude\s+code|claude|codex|grok)"
_POLITE = re.compile(r"^(?:(?:please|could you|can you|i want you to)\s+)+", re.I)
_ADDRESS = re.compile(
    rf"\b(?P<verb>{'|'.join(VERBS)})\s+(?P<who>{_AGENT})\b[,:]?\s*(?P<body>.*)$",
    re.I,
)
# "Loop in Codex on ...", and "Lupin Codex", which is how the transcriber wrote it (issue 779).
_LOOP_IN = re.compile(rf"\b(?:(?:loop[\s-]?in|lupin)\s+(?P<a>{_AGENT})|loop\s+(?P<b>{_AGENT})\s+in)\b[,:]?\s*(?P<body>.*)$", re.I)
# Words that ask for something to be put to an agent, from the start of the line. "What did Codex say?", "I told Codex
# yesterday" and "ask MC whether Codex is done" are not: they ask about an agent, and stay a lookup or talk.
_SAID_FIRST = (r"\A\W*(?:(?:so|ok|okay|well|and|hey|hi|right|alright|now|then|please|just|also|go\s+ahead\s+and|let'?s"
               r"|(?:can|could|would|will)\s+you|i(?:\s+(?:want|need)|\s+would\s+like|['\u2019]d\s+like)\s+you\s+to"
               r"|(?:ask|tell)\s+(?:mc|master\s+craftsman|cos|chief\s+of\s+staff)\s+to|mc|master\s+craftsman|cos|chief\s+of\s+staff)\W+)*")
_ASKS_AGENT = re.compile(_SAID_FIRST + rf"(?:(?:{'|'.join(VERBS)}|loop[\s-]?in|lupin)\s+{_AGENT}\b(?!['\u2019]s\b)|loop\s+{_AGENT}\s+in\b)", re.I)
_DE_LEAD = r"\A\W*(?:(?:so|ok|okay|also|und|hey|dann|jetzt|bitte|mal|mc|cos)\W+)*"
_PT_LEAD = r"\A\W*(?:(?:ok|okay|e|então|agora|por\s+favor|mc|cos)\W+)*"
_ASKS_AGENT_OTHER = re.compile(
    _DE_LEAD + rf"(?:(?:frage?|sage?|bitte|informiere?|kontaktiere?)\s+(?:(?:bitte|mal|doch)\s+)*(?:(?:den|dem)\s+)?{_AGENT}\b"
    rf"|hole?\s+(?:(?:bitte|mal)\s+)?(?:den\s+)?{_AGENT}\s+(?:dazu|ins\s+boot)\b"
    rf"|(?:kannst|könntest|würdest)\s+du\s+(?:(?:bitte|mal)\s+)*(?:(?:den|dem)\s+)?{_AGENT}\b[^?]*\b(?:fragen|sagen|bitten|informieren|dazuholen|einbinden)\b"
    rf"|ich\s+(?:möchte|will),?\s+dass\s+du\s+(?:(?:den|dem)\s+)?{_AGENT}\b[^?]*\b(?:fragst|sagst|bittest|informierst|dazuholst|einbindest)\b)"
    r"|" + _PT_LEAD + r"(?:(?:(?:você\s+)?pode|podes|quero\s+que\s+(?:você|tu))\s+)?"
    rf"(?:pergunt(?:a|e|ar|es)|di(?:z|ga|zer|gas)|fal(?:a|e|ar|es)|pe(?:de|ça|dir|ças)|avis(?:a|e|ar|es)|cham(?:a|e|ar|es)|inclu(?:i|a|ir|as))\s+(?:ao?|com|o|para\s+o)\s+{_AGENT}\b",
    re.I)
SAY_IT_IN_ENGLISH = ("I heard a request for {who}. A request to an agent is only taken in English, so say it in English and I will "
                     "have it ready for your yes. Nothing was sent.")
_LEAD = re.compile(r"^(?:of|about|to|for)\b[,:]?\s*", re.I)
_ARTICLES = frozenset({"a", "an", "the"})
_PRONOUNS = frozenset({"it", "that", "this", "them", "him", "her", "those", "these"})
# After a leading article, this many words or fewer, and no verb, is empty.
EMPTY_WORDS = 3
# A claim of what to say. "stop" and "offers" are in here so the six test lines agree
# with the rule: an article and a noun phrase, with no verb, is empty.
_VERB_TOKENS = frozenset({
    "stop", "stops", "stopped", "stopping",
    "offer", "offers", "offered", "offering",
    "write", "writes", "wrote", "written", "writing",
    "make", "makes", "made", "making",
    "open", "opens", "opened", "opening",
    "create", "creates", "created", "creating",
    "fix", "fixes", "fixed", "fixing",
    "send", "sends", "sent", "sending",
    "check", "checks", "checked", "checking",
    "deploy", "deploys", "deployed", "deploying",
    "is", "are", "was", "were", "be", "been", "being",
    "do", "does", "did", "done", "doing",
    "change", "changes", "changed", "changing",
    "add", "adds", "added", "adding",
    "update", "updates", "updated", "updating",
    "close", "closes", "closed", "closing",
    "file", "files", "filed", "filing",
    "save", "saves", "saved", "saving",
    "put", "puts", "putting",
    "run", "runs", "ran", "running",
    "build", "builds", "built", "building",
    "draft", "drafts", "drafted", "drafting",
    "tell", "tells", "told", "telling",
    "ask", "asks", "asked", "asking",
    "say", "says", "said", "saying",
    "need", "needs", "needed",
    "want", "wants", "wanted",
})
_WORD = re.compile(r"[a-z']+")

_NAMES = {
    "claude code": "Claude Code",
    "claude": "Claude Code",
    "codex": "Codex",
    "grok": "Grok",
}
_NAMED = re.compile(r"\b(claude\s+code|claude|codex|grok)\b", re.I)
# A line that is a ticket, a specification, or a note stays on the path it already has.
_NOT_A_MESSAGE = re.compile(r"\b(?:note|post-?it|ticket|issue|spec|specification)\b", re.I)


@dataclass(frozen=True)
class Reading:
    """``kind`` is ``send``, ``draft``, or ``empty``. ``empty`` is a refused send."""

    kind: str
    addressee: str | None = None
    text: str = ""


def _tokens(text: str) -> list[str]:
    return _WORD.findall(text.casefold())


def subject_empty(body: str) -> bool:
    """No words, a lone pronoun, or a short subject with no verb.

    A verb, including a short imperative such as "stop", is saved. Otherwise the
    words after one leading article are counted, and three or fewer is empty.
    """
    subject = _LEAD.sub("", " ".join((body or "").split())).strip(" .!?")
    subject = _LEAD.sub("", subject).strip(" .!?")
    words = _tokens(subject)
    if not words:
        return True
    if len(words) == 1 and words[0] in _PRONOUNS:
        return True
    if any(word in _VERB_TOKENS for word in words):
        return False
    counted = words[1:] if words[0] in _ARTICLES else words
    return len(counted) <= EMPTY_WORDS


_DEV = re.compile(r"\bdev\b", re.I)


def as_command(body: str) -> str:
    """The task, not his sentence to the partner.

    "to check the voice on dev?" becomes "Check the voice on Dev."
    """
    subject = _LEAD.sub("", " ".join((body or "").split())).strip()
    subject = _LEAD.sub("", subject).strip(" .!?")
    subject = _DEV.sub("Dev", subject)
    if not subject:
        return ""
    command = subject[0].upper() + subject[1:]
    if command[-1] not in ".!?":
        command += "."
    return command


def saved_line(addressee: str, command: str) -> str:
    """What he hears and what approval is bound to. The first word of the command is not capitalised again."""
    words = (command or "").strip()
    if words:
        words = words[0].lower() + words[1:]
    return f"Saved for your approval: to {addressee}, {words}"


def bound_text(addressee: str | None, command: str) -> str:
    """The hash covers the recipient and the command when a recipient is named."""
    if addressee:
        return saved_line(addressee, command)
    return command or ""


def named_agent(text: str) -> str | None:
    """The agent named in the line, or None."""
    found = _NAMED.search(" ".join((text or "").split()))
    if found is None:
        return None
    return _NAMES[found.group(1).casefold()]


def asks_agent(text: str) -> bool:
    """Whether the words ask for something to be put to a named agent (ask, tell, loop in ...), in English, German or
    Portuguese. Such words are a request for his yes, never a read-only lookup, whatever a model heard in them (issue 779)."""
    line = " ".join((text or "").split())
    return _ASKS_AGENT.match(line) is not None or _ASKS_AGENT_OTHER.match(line) is not None


def not_english_line(text: str) -> str | None:
    """What to say to a German or Portuguese ask for an agent: only an English command may become an action (issue 776), and
    silence would leave him thinking it went. None for anything else."""
    line = " ".join((text or "").split())
    return SAY_IT_IN_ENGLISH.format(who=named_agent(line)) if _ASKS_AGENT_OTHER.match(line) else None


def unrecognised_send(text: str) -> Reading | None:
    """A line the send grammar missed that still names an agent.

    His words are saved and shown. One spoken yes must not send them unseen.
    A question, a note, a ticket, or a specification is not taken here.
    """
    line = " ".join((text or "").split())
    if not line or line.endswith("?") or _NOT_A_MESSAGE.search(line):
        return None
    who = named_agent(line)
    if who is None:
        return None
    if subject_empty(line):
        return Reading("empty", who, line)
    return Reading("send", who, line)


def classify(text: str) -> Reading | None:
    """A message to an agent, or None when this line is not one.

    None includes ordinary talk, a ticket, a specification, and any other change.
    Those keep the path they already have.
    """
    line = " ".join((text or "").split())
    if not line:
        return None
    stripped = _POLITE.sub("", line).strip()
    looped = _LOOP_IN.search(stripped)
    if looped is not None and _ASKS_AGENT.match(line) and not _ADDRESS.search(stripped[:looped.start()]):
        who = _NAMES[" ".join((looped.group("a") or looped.group("b")).casefold().split())]
        if subject_empty(looped.group("body")):
            return Reading("empty", who, line)
        return Reading("send", who, as_command(f"Loop in {who} {looped.group('body')}"))
    addressed = _ADDRESS.search(stripped)
    if addressed is None:
        return None
    who = _NAMES[addressed.group("who").casefold()]
    body = addressed.group("body").strip()
    if subject_empty(body):
        return Reading("empty", who, line)
    return Reading("send", who, as_command(body))
