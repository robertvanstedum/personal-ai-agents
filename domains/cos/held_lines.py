"""Held lines: what the owner sent while a reply was running, answered together when it ends.

Serves the in-flight notes build spec (specs/in-flight-notes.md, sections 3 and 4),
which implements SPEC_CONFER_INFLIGHT_NOTES v0.8 section 4, items 1, 2 and 7 for Chief of Staff. The record of a batched turn is
History.begin(lines=...); this module only decides which waiting lines may join one turn and words the note the
partner reads. It reads no store and sends nothing.
"""
from __future__ import annotations

import os
import re

SWITCH = "MINIMOI_COS_HELD_LINES_TOGETHER"   # "1" turns it on for this lead; anything else: one reply per held line
# A short line that reads as an answer to a pending action. The page sends such a line to the approval path at once
# and never holds it while an action waits; one typed with nothing waiting is still never joined with conversation
# (v0.7 section 4, item 2). The same words as PENDING_WORDS in cos_ui.html, and a plain no.
ANSWER = re.compile(r"^(?:yes|yep|yeah|no|nope|approved|approve it|send it|approve both|approve them both|approve all|"
                    r"drop|drop it|cancel|approve the one to\s+\S.*|change it:\s*\S.*|yes[, ]+[A-Za-z]-[A-Za-z0-9]{4})[.! ]*$", re.I)
MAX_TEXT = 20_000            # the turn contract's limit on user_text, which holds every line of the batch
MAX_LINES = 5                # the turn contract's limit on lines; the queue holds no more than this either


def enabled(environ=None) -> bool:
    """Whether held conversation lines are answered together here. Off unless the switch is exactly "1"; then each
    held line is sent by itself, in order, as before this work."""
    return (os.environ if environ is None else environ).get(SWITCH) == "1"


def words(text: str, names: list) -> str:
    """What the record shows for one line: his words, or the files' names when he sent files alone."""
    return text or " ".join(f"[attached: {name}]" for name in names) or "[attachment]"


def followers(after: list, offered, lead_words: str, names_of, compose) -> list[dict]:
    """The held lines to answer with the first one, in order, or [] for an ordinary single turn.

    ``after`` are the held lines that follow the first in the queue, as the queue has them; ``offered`` is what
    the page asked to send along. Guarantees: only lines of ``after``, from its front and in its order, each one
    ruled conversation when it was held (``plain``); the page's offer can end the list early and can never add,
    reorder or reword a line; the joined words fit the turn contract. Refuses nothing: the first line that does not
    qualify ends the list, and it and every line after it stay held. The caller must not assume these lines are
    still held: History.begin checks each against the queue under its lock.

    ``names_of(ids)`` and ``compose(text, ids)`` are the files service's own; a file that cannot be read ends the
    list the same way.
    """
    if not isinstance(offered, list) or not offered:
        return []
    asked = [raw.get("request_id") if isinstance(raw, dict) else None for raw in offered[:MAX_LINES - 1]]
    out, total = [], len(lead_words)
    for item, wanted in zip(after, asked):
        if item["request_id"] != wanted or item.get("plain") is not True:
            break
        text, ids = item["text"], [f["file_id"] for f in item["attachments"]]
        try:
            names = names_of(ids) if ids else []
            composed = compose(text, ids) if ids else text
        except Exception:
            break                                   # an unreadable file: this line goes alone and says so there
        line_words = words(text, names)
        total += 2 + len(line_words)
        if total > MAX_TEXT:
            break
        out.append({"request_id": item["request_id"], "text": text, "words": line_words, "file_ids": ids,
                    "names": names, "composed": composed})
    return out


def context(count: int) -> str:
    """The note the partner reads beside a batched message. It travels as quoted context, never as the owner's words."""
    return (f"The owner's message below is {count} separate messages, in the order he sent them. He sent them while "
            "your previous reply was still being written, so that reply did not take them into account. Answer each "
            "of them, in order. One reply may cover them all. None of them is an approval of a pending action.")
