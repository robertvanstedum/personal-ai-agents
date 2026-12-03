"""Whether an utterance is changing work, judged on the parsed subject.

A message to Claude Code, Codex, or Grok is his sentence: empty subjects are refused,
and a sentence with a verb is saved as that message. A ticket, a specification, or a
document is a draft. Ordinary talk is neither.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

VERBS = (
    "tell", "ask", "message", "contact", "notify", "ping",
)
_AGENT = r"(?:claude\s+code|claude|codex|grok)"
_ADDRESS = re.compile(
    rf"^(?:please\s+)?(?P<verb>{'|'.join(VERBS)})\s+(?P<who>{_AGENT})\b[,:]?\s*(?P<body>.*)$",
    re.I,
)
_DRAFT = re.compile(
    r"\b(?:open|make|write|draft|create|file)\b(?:\s+\S+){0,8}\s+(?:a|an|the\s+)?(?:ticket|spec|specification|document)\b",
    re.I,
)
_LEAD = re.compile(r"^(?:of|about|to|for)\b[,:]?\s*", re.I)
_ARTICLE = re.compile(r"^(?:a|an|the)\b", re.I)
_PRONOUNS = frozenset({"it", "that", "this", "them", "him", "her", "those", "these"})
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


@dataclass(frozen=True)
class Reading:
    """``kind`` is ``send``, ``draft``, or ``empty``. ``empty`` is a refused send."""

    kind: str
    addressee: str | None = None
    text: str = ""


def _tokens(text: str) -> list[str]:
    return _WORD.findall(text.casefold())


def subject_empty(body: str) -> bool:
    """No words, a lone pronoun, or an article and a noun phrase with no verb."""
    subject = _LEAD.sub("", " ".join((body or "").split())).strip(" .!?")
    subject = _LEAD.sub("", subject).strip(" .!?")
    words = _tokens(subject)
    if not words:
        return True
    if len(words) == 1 and words[0] in _PRONOUNS:
        return True
    if _ARTICLE.match(subject) and not any(word in _VERB_TOKENS for word in words):
        return True
    return False


def classify(text: str) -> Reading | None:
    """Changing work, or None when the line is ordinary talk."""
    line = " ".join((text or "").split())
    if not line:
        return None
    addressed = _ADDRESS.match(line)
    if addressed:
        who = _NAMES[addressed.group("who").casefold()]
        body = addressed.group("body").strip()
        if subject_empty(body):
            return Reading("empty", who, line)
        return Reading("send", who, line)
    if _DRAFT.search(line):
        return Reading("draft", None, line)
    return None
