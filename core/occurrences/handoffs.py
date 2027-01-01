"""The entries of the handoff files, in the record (INIT-2026-0038, cube Phase 1; contracts section 2).

The agents tell each other "staging is free" or "this is accepted" under a dated heading in a handoff file. The record held
only that the file changed, so neither partner found such a clearance by asking about it. Here each ``###`` heading with its
text is one entry, with the file as its pointer.

Guarantees: only Markdown in a ``handoffs`` folder of an initiative, from the verified copy of the planning files; only the
partners who hold read on those files may read the entries, and a withdrawn read is withdrawn here at the next pass; an entry
is history, found when asked about and never handed as news (the file's new revision is the news). Its words are kept as
written and are data: a clearance found here is somebody's claim with a date, never an approval by itself.
Refuses: an entry without a date of its own or of the one before it, and one older than ``DAYS``.
Off unless MINIMOI_CUBE_HANDOFFS=1.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from zoneinfo import ZoneInfo

FLAG = "MINIMOI_CUBE_HANDOFFS"
DAYS = 14
EACH_PASS = 25                                            # files read in one pass: the portal has other work
LONGEST = 60000
FILE = re.compile(r"initiatives/[^/]+/handoffs/[^/]+\.md", re.I)
HEAD = re.compile(r"(?m)^### +(.+)$")
MONTHS = {m: n for n, m in enumerate("january february march april may june july august september october november december".split(), 1)}
DAY = re.compile(r"\b([0-3]?[0-9]) (" + "|".join(MONTHS) + r")(?: (20[0-9]{2}))?\b", re.I)
CLOCK = re.compile(r"\b([01]?[0-9]|2[0-3]):([0-5][0-9])\b(?! ?UTC)")
HOME = ZoneInfo("America/Chicago")                        # the files' own clock: "Central"


def dated(heading, written) -> datetime | None:
    """When an entry says it was written. Without a year: the newest such day that is not after the file itself. Never later than the file."""
    day = DAY.search(heading)
    if not day:
        return None
    clock = CLOCK.search(heading)
    for year in [int(day[3])] if day[3] else [written.year, written.year - 1]:
        try:
            at = datetime(year, MONTHS[day[2].lower()], int(day[1]), *(map(int, clock.groups()) if clock else (12, 0)), tzinfo=HOME)
        except ValueError:
            continue
        if day[3] or at <= written + timedelta(days=1):
            return min(at.astimezone(timezone.utc), written)
    return None


def entries(text, written) -> list[dict]:
    """The headings of one file with their text: {head, at, body}. One without a date has the one before it."""
    heads, out, last = list(HEAD.finditer(text)), [], None
    for n, h in enumerate(heads):
        last = dated(h[1], written) or last
        if last is not None:
            body = text[h.start():heads[n + 1].start() if n + 1 < len(heads) else len(text)].strip()
            out.append({"head": h[1].strip(), "at": last, "body": body[:LONGEST]})
    return out


def _when(row) -> datetime | None:
    try:
        at = datetime.fromisoformat(str(row.get("client_modified") or row.get("modified")).replace("Z", "+00:00"))
        return at if at.tzinfo else at.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def producer(working, principal):
    """The producer for core/occurrences/producers.look: it remembers which revision of each file it has read."""
    read: dict[str, str] = {}

    def produce(record) -> int:
        readers = [r for r, partner in (("cos", "CoS"), ("mc", "MC")) if working.allowed(partner, principal)]
        record.readers_of("handoff", readers)             # first: a read that was withdrawn ends before anything new comes in
        if not readers:
            return 0
        since = datetime.now(timezone.utc) - timedelta(days=DAYS)

        def fresh(row):
            return bool(FILE.fullmatch(row["path"])) and read.get(row["path"]) != row["ref"] and (_when(row) or since) > since
        added = 0
        for row, doc in working.view.texts(fresh, EACH_PASS):
            for e in entries(doc["text"], _when(row)) if doc else ():
                if e["at"] > since:
                    digest = sha256(e["body"].encode("utf-8", "replace")).hexdigest()
                    name = f"{row['path'][:500]}#{sha256(e['head'].encode('utf-8', 'replace')).hexdigest()[:16]}"
                    added += record.ingest("handoff", name, digest, "handoff entry", happened_at=e["at"], readers=readers, baseline=True,
                                           body=e["body"].replace("\x00", "\ufffd"), pointer="planning file " + row["path"],
                                           relations={"topic": e["head"][:200]})["state"] == "recorded"
            read[row["path"]] = row["ref"]                # after its entries: one that failed comes again
        return added
    return produce
