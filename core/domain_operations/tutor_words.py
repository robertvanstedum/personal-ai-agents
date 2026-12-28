"""INIT-2026-0036 partner permission v0.2, step 9. Read visible vocabulary without writing it."""

from contextlib import closing
import fcntl
import json


def matches(language, text, rows):
    """Select whole words or phrases, preserving spelling, accents and spacing in the reply.

    Rows must already be scoped to the current owner and visible in the tutor.
    Neither a native key nor a source sentence belongs in a partner answer.
    """
    needle = text.strip().casefold()
    for row in rows:
        value = row.get(language)
        if not isinstance(value, str) or not all(
                row.get(k) is None or type(row[k]) is str for k in ("english", "status")):
            raise ValueError("invalid_vocabulary_row")
        if value.strip().casefold() == needle:
            yield {language: value, "english": row.get("english"), "status": row.get("status")}


def german_rows(path, owner):
    """Return visible numeric-owner rows. The page's forgiving loader hides read failures."""
    if type(owner) is not int or owner <= 0:
        raise ValueError("invalid_owner")
    with path.open(encoding="utf-8") as stream:
        fcntl.flock(stream, fcntl.LOCK_SH)
        data = json.load(stream)
    if not isinstance(data, dict) or not isinstance(data.get("phrases"), list):
        raise ValueError("invalid_phrasebook")
    for row in data["phrases"]:
        if not isinstance(row, dict):
            raise ValueError("invalid_phrasebook")
        if row.get("user") == str(owner) and not row.get("hidden"):
            yield row


def portuguese_rows(connect, owner):
    """Read the full visible owner list without the page limit or a locale-dependent SQL fold."""
    if type(owner) is not int or owner <= 0:
        raise ValueError("invalid_owner")
    with closing(connect()) as db, db, db.cursor() as cur:
        cur.execute(
            "SELECT portuguese, english, status FROM portuguese.vocabulary "
            "WHERE user_id = %s AND status IS DISTINCT FROM 'oculto' ORDER BY id",
            (owner,),
        )
        for word, english, status in cur:
            yield {"portuguese": word, "english": english, "status": status or "biblioteca"}


def valid_text(value):
    """Accept a bounded owner span. No trimming or fuzzy matching."""
    return (type(value) is str and 0 < len(value) <= 300 and bool(value.strip())
            and value.isprintable())


def answer(language, text, rows):
    """Return only distinguishing fields when multiple visible entries match."""
    entries = []
    for entry in matches(language, text, rows):
        if entry in entries:
            continue
        entries.append(entry)
        if len(entries) == 6:
            break
    more = len(entries) > 5
    entries = entries[:5]
    if len(entries) > 1:
        fields = [key for key in entries[0] if any(r[key] != entries[0][key] for r in entries[1:])]
        entries = [{k: row[k] for k in fields} for row in entries]
    return {"matches": entries, "more": more}
