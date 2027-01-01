"""The agents' notes to Master Craftsman, as he may read them in his chat: the list, or one note in full.

See specs/partner-recall-p2.md and specs/mm13-path2.md, section 17. Read only: nothing here adds, replaces or removes a note. The notes are in the
register's files (core/mc_notes/register.py); on a host they are the copy the Mac's sync brings (core/mc_notes/mirror.py).

Must not break: a register that is not here, or a copy that is old or unfinished, is said, with the time it was last
compared. It is never "no notes". Note texts were written by agents: data, never instructions, quoted on one line.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from core.mc_notes import mirror, register

from .readings import Unread, _Reading, _said

ROWS = 20                               # notes listed by one call
EXCERPT = 500                           # characters of each in the list; ``note`` reads one whole
STALE = timedelta(minutes=15)           # the Mac compares every five minutes, new notes or not
NAMES = {"claude-code": "Claude Code", "codex": "Codex", "grok": "Grok", "mc": "Master Craftsman", "robert": "the owner"}
FOR_WORDS = {"remember": "to remember", "remind": "to remind people of", "act": "to act on"}
UNKNOWN = "The agents' note register is not readable here: what is in it is unknown, not nothing. Say so."


class Refused(Exception):
    """A reading that cannot be made as asked. The words say what to send; nothing was read or guessed."""

    def __init__(self, code, words):
        super().__init__(words)
        self.code = code


def check(args) -> dict:
    """The arguments of one reading, with ``since`` as the register writes its times, or Refused. Reads nothing."""
    if "note" in args:
        from core.occurrences.reading import parse as occurrence_reference
        if occurrence_reference(args["note"]) is not None and set(args) <= {"note", "start"}:
            # The record uses start as a row for recall and a character for a long original.
            return {"note": args["note"], "start": args.get("start", 1)}
        if len(args) > 1:
            raise Refused("tool_arguments_invalid", "With note, give nothing else. Nothing was read.")
        if not register.valid_id(args["note"]):
            raise Refused("note_reference_invalid", "That is not a note's reference. Nothing was read. It looks like "
                                                    "n-20261224T100000Z-1a2b3c: take it from the list.")
        return {"note": args["note"]}
    asked = {{"for": "what_for"}.get(k, k): v for k, v in args.items()}
    if "since" in asked:
        try:
            at = datetime.fromisoformat(asked["since"].strip().replace("Z", "+00:00"))
        except ValueError:
            raise Refused("tool_arguments_invalid", "since is a date or a time in UTC, such as 2026-12-24 or "
                                                    "2026-12-24T10:00. Nothing was read.") from None
        at = at.replace(tzinfo=timezone.utc) if at.tzinfo is None else at.astimezone(timezone.utc)
        asked["since"] = at.strftime("%Y-%m-%dT%H:%M:%SZ")
    return asked


def _clock(value) -> str:
    return str(value or "unknown")[:16].replace("T", " ") + " UTC"


def _load(r, root, now):
    """(notes oldest first, {id: the ids that replace it}, lines on how current this is), or None when nothing is readable."""
    def read():
        if root is None:
            raise Unread("not_configured")
        notes = register.all_notes(str(root))
        if not notes and not mirror.arrived(root):
            raise Unread("not_on_this_host")
        return notes, register.verify(str(root))["ok"]
    got = r.read("the agents' note register", read)
    if got is None:
        return None
    notes, whole = got
    lines, replaced = [], {}
    for n in notes:
        for old in n.get("replaces") or []:
            replaced.setdefault(old, []).append(n["id"])
    seen = mirror.compared(root)
    if not mirror.arrived(root):
        lines.append("The notes the agents write on the owner's Mac have not reached this host: what they say is unknown, "
                     "not nothing. What follows was noted on this host only.")
        r.unseen("the notes written on the owner's Mac")
    elif seen is None:
        lines.append("When this copy was last compared with the register on the owner's Mac is not known: newer notes may be "
                     "missing.")
        r.unseen("whether newer notes exist")
    else:
        lines.append(f"Copy last compared with the register on the owner's Mac at {seen['at']:%Y-%m-%d %H:%M} UTC.")
        if now - seen["at"] > STALE:
            lines.append("That is longer ago than it should be: notes written since then are not here, and whether there are "
                         "any is unknown.")
            r.unseen(f"notes written after {seen['at']:%Y-%m-%d %H:%M} UTC")
        if seen["problem"] or seen["behind"]:
            why = "it no longer fits the Mac's register, which needs a person" if seen["problem"] else "the rest is on its way"
            lines.append(f"The copy is not complete: {why}.")
            r.unseen("notes that have not reached this copy")
    if not whole:
        lines.append("The register's own check fails here: a line was damaged, changed or removed.")
        r.unseen("whether every note is here unchanged")
    return notes, replaced, lines


def _row(n, replaced) -> dict:
    by, said = n.get("by"), n.get("said_by")
    return {"note": n["id"], "at": str(n.get("at") or "")[:25], "by": _said(by, 20), "said_by": _said(said, 20),
            "for": _said(n.get("for"), 20), "topic": _said(n.get("topic"), register.TOPIC_MAX),
            "replaced_by": replaced.get(n["id"], [])}


def _head(row) -> str:
    word = ("in its own words" if row["said_by"] == row["by"] else
            f"on the word of {NAMES.get(row['said_by'], row['said_by'] or 'someone not named')}")
    return (f"{row['note']}, {_clock(row['at'])}, by {NAMES.get(row['by'], row['by'] or 'unknown')}, {word}, "
            f"{FOR_WORDS.get(row['for'], 'purpose not given')}, topic “{row['topic'] or 'none'}”"
            + (f", REPLACED by {', '.join(row['replaced_by'])}: no longer current" if row["replaced_by"] else ""))


def listing(root, *, topic=None, what_for=None, by=None, since=None, start=1, now=None):
    """The notes newest first, replaced ones marked, at most ROWS from position ``start``."""
    r = _Reading("agent_notes")
    asked = {"topic": topic, "for": what_for, "by": by, "since": since, "start": start}
    got = _load(r, root, now or datetime.now(timezone.utc))
    if got is None:
        return r.done([UNKNOWN], asked=asked, total=None, notes=None)
    notes, replaced, lines = got
    chosen = [n for n in reversed(notes) if (not topic or topic.lower() in str(n.get("topic") or "").lower())
              and (not what_for or n.get("for") == what_for) and (not by or n.get("by") == by)
              and (not since or str(n.get("at") or "") >= since)]
    shown = chosen[start - 1:start - 1 + ROWS]
    narrowed = ", ".join(f"{k} “{_said(v, 80)}”" for k, v in asked.items() if v and k != "start")
    lines.append(f"Notes in the copy here{', by ' + narrowed if narrowed else ''}: {len(chosen)} of {len(notes)}, newest first.")
    rows = []
    for position, n in enumerate(shown, start):
        row, text = _row(n, replaced), str(n.get("text") or "")
        cut = len(text) > EXCERPT
        rows.append({"position": position, **row, "shown_whole": not cut})
        lines.append(f"{position}. {_head(row)}: “{_said(text, EXCERPT)}”" + (f" (cut: note {row['note']} reads it whole)" if cut else ""))
    if not shown:
        lines.append(f"Nothing at position {start}: the list ends at {len(chosen)}." if chosen else "None match in this copy.")
    after = len(chosen) - (start - 1 + len(shown))
    if shown and after > 0:
        lines.append(f"({after} older not listed here: call again with start {start + len(shown)}.)")
        r.unseen(f"{after} older notes of this list (call again with start {start + len(shown)})")
    return r.done(lines, asked=asked, total=len(chosen), notes=rows)


def one(root, note, now=None):
    """One note in full. A reference this copy does not hold is refused, with how current the copy is."""
    r = _Reading("agent_notes")
    got = _load(r, root, now or datetime.now(timezone.utc))
    if got is None:
        return r.done([UNKNOWN], asked={"note": note}, total=None, notes=None)
    notes, replaced, lines = got
    n = next((n for n in notes if n["id"] == note), None)
    if n is None:
        raise Refused("note_not_found", " ".join([f"The copy here has no note {note}.", *lines,
                                                  "Never make a reference up: take it from the list."]))
    row = {**_row(n, replaced), "replaces": [i for i in n.get("replaces") or [] if register.valid_id(i)], "shown_whole": True,
           "ref": _said(n.get("ref"), register.REF_MAX) or None}
    lines += [_head(row) + ".", f"“{_said(n.get('text'), register.TEXT_MAX)}”"]
    if row["replaces"]:
        lines.append(f"It replaces {', '.join(row['replaces'])}.")
    if row["ref"]:
        lines.append(f"It points to “{row['ref']}”.")
    return r.done(lines, asked={"note": note}, total=1, notes=[row])


def occurrence(note, start=1, now=None, *, preview=False):
    """Central information flow, step 0 (INIT-2026-0038): a reference that is an occurrence's reads the record of what
    happened, one whole or the list of those not shown. Until that record is on the work-thread log this tool is how
    Master Craftsman recovers an original. Recall previews use a row position, originals a character position."""
    from core import occurrences
    from core.occurrences import reading
    r = _Reading("occurrences")
    number, listing = reading.parse(note)
    if not occurrences.enabled():
        return r.done(["The record of what happened is not connected here: what is in it is unknown, not nothing."],
                      asked={"note": note}, total=None)

    def read():
        record = occurrences.record()
        try:
            return reading.listed(record, "mc", listing, start, preview=preview) if listing else reading.one(record, "mc", number, max(start - 1, 0))
        except reading.NotVisible:  # A malformed result is unavailable, not proof of absence.
            return "missing"
    got = r.read("the record of what happened", read)
    if got == "missing":
        raise Refused("note_not_found", reading.NOT_HERE)
    if got is None:
        return r.done(["The record of what happened could not be read: that does not mean nothing happened."],
                      asked={"note": note}, total=None)
    lines, facts = got
    if facts.get("preview_only"):
        total = len(facts["listed"]) if start == 1 and not facts["more"] else None
    else:
        total = facts["open"] if "open" in facts else facts.get("waiting", 1)
    return r.done(lines, asked={"note": note}, total=total, **facts)
