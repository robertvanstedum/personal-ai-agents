"""Which owner speech may become an action, a note, or an approval (#776).

Only an English command heard with confidence may. Speech in another language,
or speech the transcriber did not hear confidently, stays conversation: it is
not saved, sent, or approved. A read-only request (a lookup, a read-back, a
summary) is not gated here. The direct host applies this only to a note, a
send, or a yes or no.

A missing score still admits an English command. The page sends a score only
when the transcriber sent logprobs, and it does not invent one. A replay marks
a phantom with confidence 0.

English is the command words, checked before any letter rule, or enough
ordinary English function words. A name with an accent stays inside an English
command. A German word list is not used.
"""
from __future__ import annotations

import math
import re
import unicodedata

# Below this, a supplied score is not confident. One means certain.
CONFIDENT = 0.8

HEARD_AS_CONVERSATION = "I heard that as conversation. Nothing was saved or sent."

# Commands the owner required to be English (note n-20261204T161123Z-2c83a6).
# Bare "yes" and "no" are not in this pattern: Portuguese "no" means "on the"
# ("lembrete no quadro"), so a "no" inside a sentence must not make it English.
_COMMAND = re.compile(
    r"\b(?:ask|tell|loop\s+in|make\s+a\s+note|save\s+a\s+note|note\s+to\s+self|"
    r"approve(?:d| it)?|send it)\b",
    re.I,
)
_YESNO = re.compile(r"\b(?:yes|no)\b", re.I)
# Ordinary English, including words that are also German ("am"). "die" is not here:
# it is the German article, and an English sentence does not need it.
_FUNCTION = frozenset({
    "a", "about", "after", "am", "an", "and", "are", "as", "at", "be", "been",
    "before", "but", "by", "can", "could", "did", "for", "from", "he", "her", "his",
    "how", "i", "if", "in", "into", "is", "it", "just", "me", "my", "not", "of",
    "on", "or", "our", "over", "she", "should", "so", "than", "that", "the",
    "their", "them", "then", "there", "these", "they", "this", "those", "to",
    "too", "was", "we", "were", "what", "when", "where", "which", "who", "will",
    "with", "would", "you", "your",
})
# Ordinary German or Portuguese as well as English. They do not make a line English:
# "Ja, passt so", "a situação", "Me avisa", "Coloca as notas", "Ich will", "Am Montag in …".
_OVERLAP = frozenset({"a", "am", "an", "as", "in", "me", "so", "was", "will"})
_STRONG = _FUNCTION - _OVERLAP
# Closed English confirmations and the short commands the grammar already treats as English.
# A name or a garbled word is not in this set, so "Check hois maine" is not English.
_SHORT = frozenset({
    "absolutely", "ahead", "ah", "alright", "cancel", "check", "close", "confirm", "confirmed",
    "correct", "course", "do", "dont", "er", "erm", "exactly", "fine", "forget", "go",
    "good", "great", "hang", "hmm", "hold", "huh", "indeed", "item", "menu", "mhm", "mm", "mmhmm",
    "nah", "never", "nevermind", "nope", "now", "oh", "ok", "okay", "perfect", "please",
    "no", "proceed", "right", "sir", "sounds", "stop", "sure", "thank", "thanks", "thats",
    "uh", "um", "voice", "wait", "well", "yeah", "yes", "yep", "yup",
})
_TOKEN = re.compile(r"[^\W\d_]+(?:['’][^\W\d_]+)*", re.UNICODE)


def blocks(text: str, confidence: float | None = None) -> bool:
    """True when an acting utterance must stay conversation and must not be saved or sent."""
    if confidence is not None and confidence < CONFIDENT:
        return True
    return not _english(text or "")


def refusal_line(text: str) -> str | None:
    """What to say when an English command was blocked. Other languages stay ordinary conversation."""
    words = text or ""
    if _english(words) and (_COMMAND.search(words) or _YESNO.search(words)):
        return HEARD_AS_CONVERSATION
    return None


def score_from_logprobs(rows) -> float | None:
    """The transcriber's mean token probability, or None when it sent no logprobs."""
    if not isinstance(rows, list) or not rows:
        return None
    values = []
    for row in rows:
        if isinstance(row, dict) and isinstance(row.get("logprob"), (int, float)) and not isinstance(row.get("logprob"), bool):
            values.append(float(row["logprob"]))
    if not values:
        return None
    score = math.exp(sum(values) / len(values))
    if score != score:  # NaN
        return None
    return min(1.0, max(0.0, score))


def _fold(token: str) -> str:
    folded = unicodedata.normalize("NFKD", token).encode("ascii", "ignore").decode().casefold()
    return folded.replace("'", "")


def _english(text: str) -> bool:
    words = " ".join(text.split())
    if not words:
        return False
    # A command word wins before any letter rule, so "Tell Müller" stays English.
    if _COMMAND.search(words):
        return True
    tokens = [t for t in (_fold(raw) for raw in _TOKEN.findall(words)) if t]
    if not tokens:
        return False
    # Only strong English words count. "am" and "in" together are not English ("Am Montag in der Früh").
    hits = sum(1 for t in tokens if t in _STRONG)
    if hits >= 2 and hits / len(tokens) >= 0.34:
        return True
    # A short line with a strong English word ("Check voice menu on Dev", "the café").
    # "so" and "am" do not count: they are ordinary German.
    if len(tokens) <= 12 and any(t in _STRONG for t in tokens):
        return True
    # "yeah", "sounds good", "go ahead": English confirmations, with no German word in the set.
    return all(t in _FUNCTION or t in _SHORT for t in tokens)
