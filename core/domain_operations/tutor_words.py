"""INIT-2026-0036 partner permission v0.2, step 9. Read visible vocabulary without writing it."""

from contextlib import closing
import fcntl
import json
from types import SimpleNamespace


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


PARTNERS = {"cos": "Chief of Staff", "mc": "Master Craftsman"}


def portuguese_word_list(connect):
    """Add and remove in the owner's Portuguese list. ``source`` carries the partner and the operation."""
    def mark(partner, operation):
        return f"partner:{partner}:{operation}"

    def add(owner, word, meaning, example, partner, operation):
        import psycopg2
        if type(owner) is not int or owner <= 0:
            raise ValueError("invalid_owner")
        try:
            db = connect()
        except Exception:
            raise WordListUnavailable() from None
        with closing(db):
            try:
                with db.cursor() as cur:
                    # The tutor waits here with the partner's rights held, so it never waits long.
                    cur.execute("SET LOCAL statement_timeout = '1500ms'")
                    # Two spellings that differ only in case are one word here and two in the table's own rule.
                    cur.execute("SELECT pg_advisory_xact_lock(hashtext('portuguese.vocabulary'), %s)", (owner,))
                    cur.execute("SELECT portuguese, source FROM portuguese.vocabulary "
                                "WHERE user_id = %s AND status IS DISTINCT FROM 'oculto'", (owner,))
                    for known, source in cur.fetchall():
                        if known.strip().casefold() == word.casefold():
                            return "added" if source == mark(partner, operation) else "already_there"
                    # A word he hid keeps its row, and the table allows one row for each spelling.
                    cur.execute(
                        "INSERT INTO portuguese.vocabulary (user_id, portuguese, english, source, source_sentence, status) "
                        "VALUES (%s, %s, %s, %s, %s, 'biblioteca') ON CONFLICT (user_id, portuguese) DO UPDATE SET "
                        "english = EXCLUDED.english, source = EXCLUDED.source, source_sentence = EXCLUDED.source_sentence, "
                        "status = 'biblioteca', added_at = NOW() WHERE portuguese.vocabulary.status = 'oculto' RETURNING id",
                        (owner, word, meaning, mark(partner, operation), example))
                    outcome = "added" if cur.fetchone() else "already_there"
            except psycopg2.Error:
                raise WordListUnavailable() from None
            try:
                db.commit()
            except psycopg2.Error:
                raise OSError("commit unconfirmed") from None
            return outcome

    def remove(owner, operation):
        import psycopg2
        try:
            with closing(connect()) as db, db, db.cursor() as cur:
                cur.execute("UPDATE portuguese.vocabulary SET status = 'oculto' WHERE user_id = %s AND source = ANY(%s)",
                            (owner, [mark(partner, operation) for partner in PARTNERS]))
        except psycopg2.Error:
            raise OSError("word list unavailable") from None

    return SimpleNamespace(add=add, remove=remove)


def source_name(source):
    """What the Portuguese page shows as an entry's source. A partner's word names the partner, not the operation."""
    parts = (source or "").split(":")
    return PARTNERS.get(parts[1], source) if len(parts) == 3 and parts[0] == "partner" else source


class WordListUnavailable(Exception):
    """The list could not be changed, and it is known that nothing was."""


def check_word(word, meaning, example):
    """One word or phrase, its short meaning and an optional example, each on one line."""
    if word is None:
        if meaning is not None or example is not None:
            raise ValueError("a meaning needs its word")
        return
    if not (valid_text(word) and len(word) <= 100 and valid_text(meaning) and len(meaning) <= 200
            and (example is None or valid_text(example)) and all(v is None or v == v.strip() for v in (word, meaning, example))):
        raise ValueError("invalid_word")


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
