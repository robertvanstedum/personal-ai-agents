"""The occurrences record in Postgres: what arrives, what each partner was handed, what it opened.

Startup connection lifetime follows specs/partner-startup-p2.md.
Recall follows specs/partner-recall-p2.md. Related exchanges follow specs/partner-request-evidence-p2.md.
Guarantees:
* An occurrence is written once. The same thing arriving twice (same source, id and revision) is one row.
* Nothing is edited. A fuller copy of an exchange is a new row that names the row it replaces.
* A partner's place moves only by ``hand``: rows it was handed on a turn it answered. Opening is recorded apart.
* Every read filters on ``readers`` in the query, so a row a partner may not see never leaves the database for it.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from . import READERS

WINDOW_DAYS = 14                 # news older than this is not counted as waiting; it stays openable
FIRST_CONNECTION = timedelta(hours=24)

_FIELDS = ("no, source, source_id, revision, sort, author, recipient, happened_at, arrived_at, body_chars, "
           "body_sha256, whole, pointer, relations")
_WAITING = """FROM guild.occurrences o WHERE NOT o.baseline AND %(reader)s = ANY(o.readers)
    AND COALESCE(o.happened_at, o.arrived_at) > %(from_at)s
    AND o.arrived_at > clock_timestamp() - make_interval(days => %(days)s)
    AND NOT EXISTS (SELECT 1 FROM guild.occurrence_handed h WHERE h.reader = %(reader)s AND h.no = o.no)"""


def _reader(reader):
    if reader not in READERS:
        raise ValueError("reader")
    return reader


class Occurrences:
    def __init__(self, connect):
        self.connect = connect

    def _run(self, fn, *, serves=False):
        """One transaction. ``serves``: what it reads goes to a partner, so a restored database must first be trusted."""
        conn = self.connect()
        try:
            return self._transaction(conn, fn, serves)
        finally:
            conn.close()

    @staticmethod
    def _transaction(conn, fn, serves):
        # Each briefing read must independently check restore state even on a reused connection.
        from psycopg2.extras import RealDictCursor
        conn.autocommit = False
        with conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                if serves:
                    from core import restore
                    restore.require(cur)
                return fn(cur)

    def ready(self) -> bool:
        """True once migration 001 is applied here. Before that every caller does nothing."""
        def q(cur):
            cur.execute("SELECT to_regclass('guild.occurrences') IS NOT NULL AND "
                        "to_regclass('guild.occurrence_handed') IS NOT NULL AS present")
            return bool(cur.fetchone()["present"])
        return self._run(q)

    def callers_ready(self) -> bool:
        """True once migration 002 is applied here."""
        def q(cur):
            cur.execute("SELECT to_regclass('guild.occurrence_callers') IS NOT NULL AND "
                        "to_regclass('guild.intake_refused') IS NOT NULL AS present")
            return bool(cur.fetchone()["present"])
        return self._run(q)

    def producers_ready(self) -> bool:
        """True once migration 003 is applied here."""
        def q(cur):
            cur.execute("SELECT to_regclass('guild.intake_held') IS NOT NULL AND "
                        "to_regclass('guild.expected_sources') IS NOT NULL AS present")
            return bool(cur.fetchone()["present"])
        return self._run(q)

    def effects_ready(self) -> bool:
        """True once migration 009 is applied here."""
        def q(cur):
            cur.execute("SELECT to_regclass('guild.effect_readings') IS NOT NULL AS present")
            return bool(cur.fetchone()["present"])
        return self._run(q)

    def effects_read(self, system, complete, unconfirmed, oldest_at) -> None:
        def q(cur):
            cur.execute("""INSERT INTO guild.effect_readings (system, read_at, complete, unconfirmed, oldest_at)
                VALUES (%s, clock_timestamp(), %s, %s, %s) ON CONFLICT (system) DO UPDATE SET read_at = EXCLUDED.read_at,
                    complete = EXCLUDED.complete, unconfirmed = EXCLUDED.unconfirmed, oldest_at = EXCLUDED.oldest_at""",
                        (system, complete, unconfirmed, oldest_at))
        self._run(q)

    # ---- one item, any source -----------------------------------------------------------------------------------
    def has(self, source, source_id, revision="") -> bool:
        def q(cur):
            cur.execute("SELECT EXISTS (SELECT 1 FROM guild.occurrences WHERE source = %s AND source_id = %s "
                        "AND revision = %s) AS held", (source, source_id, revision))
            return bool(cur.fetchone()["held"])
        return self._run(q)

    def latest(self, source, prefix="") -> dict:
        """{source_id: relations} of the newest revision of each item of this source whose id starts so."""
        def q(cur):
            cur.execute("""SELECT DISTINCT ON (source_id) source_id, relations FROM guild.occurrences
                WHERE source = %s AND starts_with(source_id, %s) ORDER BY source_id, no DESC""", (source, prefix))
            return {r["source_id"]: r["relations"] for r in cur.fetchall()}
        return self._run(q)

    def ingest(self, source, source_id, revision, sort, *, author="", recipient="", happened_at=None, body="", pointer="",
               relations=None, readers=READERS, baseline=False) -> dict:
        """One item, whole or not at all. The receipt, given only once the row is committed:
        {state, no, source, source_id, revision, body_sha256, arrived_at}, where ``state`` is
          recorded   a new row
          same       exactly this item is already here; the receipt is that row's
          held       it is already here and differs in its words, author, recipient, time, links or readers: the first
                     stays as it is, so a replay never widens who may read it, and what differs is kept in intake_held
        A source's first item that happened more than a day ago is history, as for the other sources."""
        from hashlib import sha256
        digest, readers = sha256(body.encode("utf-8")).hexdigest(), sorted(_reader(r) for r in readers)

        def item(row):
            at = row["happened_at"]
            return {"sort": row["sort"], "author": row["author"], "recipient": row["recipient"], "body_sha256": row["body_sha256"],
                    "happened_at": at and at.astimezone(timezone.utc).isoformat(), "pointer": row["pointer"],
                    "relations": row["relations"], "readers": sorted(row["readers"])}
        mine = item({"sort": sort, "author": author, "recipient": recipient, "body_sha256": digest, "happened_at": happened_at,
                     "pointer": pointer, "relations": relations or {}, "readers": readers})

        def q(cur):
            old = happened_at is not None and datetime.now(timezone.utc) - happened_at > FIRST_CONNECTION
            history = baseline or (old and self._first(cur, source))
            cur.execute("""INSERT INTO guild.occurrences (source, source_id, revision, sort, author, recipient, happened_at,
                    body, body_chars, body_sha256, pointer, relations, readers, baseline)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (source, source_id, revision) DO NOTHING RETURNING no""",
                        (source, source_id, revision, sort, author, recipient, happened_at, body, len(body), digest, pointer,
                         json.dumps(relations or {}), readers, history))
            new = cur.fetchone() is not None
            cur.execute(f"SELECT {_FIELDS}, readers FROM guild.occurrences WHERE source = %s AND source_id = %s AND revision = %s",
                        (source, source_id, revision))
            row = cur.fetchone()
            first = item(row)
            differs = [] if new else [k for k in mine if mine[k] != first[k]]
            if differs:
                self._hold(cur, source, source_id, revision, first, mine, differs)
            return {**{k: row[k] for k in ("no", "source", "source_id", "revision", "body_sha256", "arrived_at")},
                    "state": "recorded" if new else "held" if differs else "same"}
        return self._run(q)

    def readers_of(self, source, readers) -> int:
        """Exactly these partners may read this source's entries from now on. For a source whose reading is granted elsewhere; the
        database numbers each change (012), so a restored copy cannot give a withdrawn read back."""
        readers = sorted(_reader(r) for r in readers)

        def q(cur):
            cur.execute("UPDATE guild.occurrences SET readers = %s::text[] WHERE source = %s AND NOT (readers @> %s::text[] AND readers <@ %s::text[])",
                        (readers, source, readers, readers))
            return cur.rowcount
        return self._run(q)

    # ---- sources ------------------------------------------------------------------------------------------------
    def heard(self, source, at=None):
        """This source was heard from at ``at`` (now when None). Never moves backwards."""
        def q(cur):
            cur.execute("""INSERT INTO guild.occurrence_sources (source, heard_at)
                VALUES (%s, COALESCE(%s, clock_timestamp()))
                ON CONFLICT (source) DO UPDATE SET heard_at = GREATEST(guild.occurrence_sources.heard_at, EXCLUDED.heard_at)""",
                        (source, at))
        self._run(q)

    def sources(self) -> dict:
        def q(cur):
            cur.execute("SELECT source, heard_at, clock_timestamp() AS now FROM guild.occurrence_sources")
            return {r["source"]: r for r in cur.fetchall()}
        return self._run(q)

    @staticmethod
    def _first(cur, source) -> bool:
        cur.execute("SELECT NOT EXISTS (SELECT 1 FROM guild.occurrences WHERE source = %s) AS first", (source,))
        return bool(cur.fetchone()["first"])

    def ingest_exchanges(self, judge=None) -> int:
        """Every exchange the Mac's sync has stored and this record does not hold yet becomes an occurrence, in the
        order it arrived. A row stored whole after an earlier 600-character cut is a new occurrence that replaces it.
        ``judge(row) -> Verdict`` as for notes: a refused exchange is not taken in. One that is here with the same words but
        another writer, recipient, time or request is held (``_hold``)."""
        def changed(cur):
            if not self._can_hold(cur):
                return
            sides = {"first": "o.author, o.recipient, o.happened_at, o.relations->>'request', o.relations->>'entry'",
                     "mine": "e.actor, e.recipient, e.at, e.request_id, e.kind"}
            cur.execute(f"""SELECT e.event_key, o.revision, jsonb_build_array({sides['first']}) AS first, jsonb_build_array({sides['mine']}) AS mine
                FROM guild.supervision_exchanges e JOIN guild.occurrences o ON o.source = 'exchange' AND o.source_id = e.event_key
                    AND o.revision = COALESCE(e.sha256, '')
                WHERE e.received_at > clock_timestamp() - make_interval(days => %s)
                  AND ({sides['first']}) IS DISTINCT FROM ({sides['mine']})""", (WINDOW_DAYS * 4,))
            for r in cur.fetchall():
                first, mine = (dict(zip(("author", "recipient", "happened_at", "request", "entry"), r[k])) for k in ("first", "mine"))
                self._hold(cur, "exchange", r["event_key"], r["revision"], first, mine, [k for k in mine if mine[k] != first[k]])

        def q(cur):
            cur.execute("SELECT to_regclass('guild.supervision_exchanges') IS NOT NULL AS present")
            if not cur.fetchone()["present"]:
                return 0
            cur.execute("""SELECT count(*) AS n FROM information_schema.columns WHERE table_schema = 'guild'
                AND table_name = 'supervision_exchanges' AND column_name IN ('chars', 'sha256', 'cut', 'rel')""")
            if cur.fetchone()["n"] != 4:
                return 0                                   # migration 005 not applied: exchanges are still cut
            changed(cur)
            first, args = self._first(cur, "exchange"), {"days": WINDOW_DAYS * 4, "accepted": None}
            new = """FROM guild.supervision_exchanges e
                WHERE e.received_at > clock_timestamp() - make_interval(days => %(days)s)
                  AND NOT EXISTS (SELECT 1 FROM guild.occurrences o WHERE o.source = 'exchange'
                                  AND o.source_id = e.event_key AND o.revision = COALESCE(e.sha256, ''))
                  AND (%(accepted)s::text[] IS NULL OR e.event_key = ANY(%(accepted)s))"""
            verdicts = {}
            if judge is not None:                          # held until this is done: only what was judged goes in, as it was judged
                cur.execute("SELECT e.event_key, e.request_id, e.kind, e.actor, e.recipient, e.at, e.text, e.sha256, e.cut, e.rel "
                            f"{new} FOR SHARE OF e", args)
                rows, args["accepted"] = cur.fetchall(), []
                for row in rows:
                    verdict = verdicts[row["event_key"]] = judge(row)
                    if verdict.state == "refused":
                        self._refuse(cur, "exchange", row["event_key"], row["sha256"] or "", verdict)
                    else:
                        args["accepted"].append(row["event_key"])
            cur.execute(f"""INSERT INTO guild.occurrences (source, source_id, revision, sort, author, recipient, happened_at,
                    arrived_at, body, body_chars, body_sha256, whole, pointer, relations, baseline)
                SELECT 'exchange', e.event_key, COALESCE(e.sha256, ''), 'message', e.actor, e.recipient, e.at, e.received_at,
                    e.text, COALESCE(e.chars, length(e.text)), e.sha256,
                    CASE WHEN e.sha256 IS NULL THEN length(e.text) < 600 ELSE NOT COALESCE(e.cut, false) END,
                    'the request ledger on the owner''s Mac, request ' || e.request_id,
                    jsonb_strip_nulls(jsonb_build_object('request', e.request_id, 'entry', e.kind,
                        'reply_to', CASE WHEN e.kind <> 'ask' THEN e.request_id || ':ask' END,
                        'replaces', (SELECT p.no FROM guild.occurrences p WHERE p.source = 'exchange'
                                     AND p.source_id = e.event_key AND p.revision = '' AND e.sha256 IS NOT NULL)))
                        || COALESCE(e.rel - 'seal', '{{}}'::jsonb),
                    %(first)s AND e.at < clock_timestamp() - %(day)s
                {new}
                ORDER BY e.id
                ON CONFLICT (source, source_id, revision) DO NOTHING RETURNING no, source_id""",
                        dict(args, first=first, day=FIRST_CONNECTION))
            rows = cur.fetchall()
            for row in rows:
                if row["source_id"] in verdicts:
                    self._wrote(cur, row["no"], verdicts[row["source_id"]])
            return len(rows)
        return self._run(q)

    @staticmethod
    def _hold(cur, source, source_id, revision, first, mine, differs) -> None:
        """It is here already and came again saying something else: the first stays, and what differs is kept."""
        from hashlib import sha256

        from core.canonical_json import canonical_bytes
        cur.execute("""INSERT INTO guild.intake_held (source, source_id, revision, first_sha256, new_sha256, differs)
            VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING""",
                    (source, source_id, revision, sha256(canonical_bytes(first)).hexdigest(),
                     sha256(canonical_bytes(mine)).hexdigest(), sorted(differs)))

    @staticmethod
    def _can_hold(cur) -> bool:
        cur.execute("SELECT to_regclass('guild.intake_held') IS NOT NULL AS there")
        return bool(cur.fetchone()["there"])

    @staticmethod
    def _refuse(cur, source, source_id, revision, verdict) -> None:
        cur.execute("""INSERT INTO guild.intake_refused (source, source_id, revision, reason, caller) VALUES (%s, %s, %s, %s, %s)
            ON CONFLICT (source, source_id, revision) DO UPDATE SET reason = EXCLUDED.reason,
                caller = EXCLUDED.caller, last_at = clock_timestamp(), times = guild.intake_refused.times + 1""",
                    (source, source_id, revision, verdict.reason, verdict.caller))

    @staticmethod
    def _wrote(cur, no, verdict) -> None:
        cur.execute("INSERT INTO guild.occurrence_callers (no, state, caller, kid) VALUES (%s, %s, %s, %s)",
                    (no, verdict.state, verdict.caller, verdict.kid))

    @staticmethod
    def _with_writer(cur, rows) -> list:
        """Each row with ``wrote``: what the seal check said of its writer, {state, caller}, or None when none was made."""
        cur.execute("SELECT to_regclass('guild.occurrence_callers') IS NOT NULL AS there")
        found = {}
        if rows and cur.fetchone()["there"]:
            cur.execute("SELECT no, state, caller FROM guild.occurrence_callers WHERE no = ANY(%s)", ([r["no"] for r in rows],))
            found = {r["no"]: {"state": r["state"], "caller": r["caller"]} for r in cur.fetchall()}
        for r in rows:
            r["wrote"] = found.get(r["no"])
        return rows

    def ingest_notes(self, notes, judge=None) -> int:
        """``notes``: the register's notes as it reads them (core/mc_notes/register.all_notes). Each is one occurrence;
        a note is never revised, so its id is enough. One that comes again saying anything else is held (``ingest``), not
        skipped. The note's own fields travel as they are.
        ``judge(note) -> Verdict`` (core/caller_identity) says who wrote it: a refused note is not taken in and is kept as
        a refusal, and what it said of the others is kept beside the row. Without a judge nothing is checked or kept."""
        from hashlib import sha256

        def q(cur):
            first = self._first(cur, "note")
            cur.execute("SELECT source_id, author, happened_at, body_sha256, relations FROM guild.occurrences WHERE source = 'note'")
            here, can_hold = {r["source_id"]: r for r in cur.fetchall()}, self._can_hold(cur)

            def said(author, at, digest, relations):
                return {"author": author, "happened_at": at and at.astimezone(timezone.utc).isoformat(), "body_sha256": digest,
                        "relations": relations}
            now, added = datetime.now(timezone.utc), 0
            for n in notes:
                before = here.get(n["id"])
                if before is not None and not can_hold:
                    continue
                text = str(n.get("text") or "")
                try:
                    at = datetime.strptime(str(n.get("at")), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
                except ValueError:
                    at = None
                own = {k: n[k] for k in ("said_by", "for", "topic", "ref", "host", "kind", "outcome_of") if isinstance(n.get(k), str) and n[k]}
                for key, name in (("replaces", "replaces_notes"), ("grounds", "grounds")):
                    if isinstance(n.get(key), list) and n[key]:
                        own[name] = [str(i)[:64 if key == "grounds" else 40] for i in n[key][:20]]
                author, digest = str(n.get("by") or "")[:64], sha256(text.encode("utf-8", "replace")).hexdigest()
                if before is not None:
                    first_said = said(before["author"], before["happened_at"], before["body_sha256"], before["relations"])
                    mine = said(author, at, digest, own)
                    if mine != first_said:
                        self._hold(cur, "note", n["id"], "", first_said, mine, [k for k in mine if mine[k] != first_said[k]])
                    continue
                verdict = judge(n) if judge is not None else None
                if verdict is not None and verdict.state == "refused":
                    self._refuse(cur, "note", n["id"], "", verdict)
                    continue
                cur.execute("""INSERT INTO guild.occurrences (source, source_id, sort, author, happened_at, body, body_chars,
                        body_sha256, whole, pointer, relations, baseline)
                    VALUES ('note', %s, 'note', %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (source, source_id, revision) DO NOTHING RETURNING no""",
                            (n["id"], author, at, text[:64000], len(text), digest, len(text) <= 64000,
                             "the agents' note register, note " + n["id"], json.dumps(own),
                             first and (at is None or now - at > FIRST_CONNECTION)))
                row = cur.fetchone()
                added += row is not None
                if row is not None and verdict is not None:
                    self._wrote(cur, row["no"], verdict)
            return added
        return self._run(q)

    def ingest_files(self, rows, checked=None) -> int:
        """``rows``: the working-files index rows ({path, rev, size, hash, ref, modified, client_modified}). A file at a
        revision this record has not seen is one occurrence. The file itself stays where it is: the pointer is its
        path, and the working-files lookup opens it under that lookup's own grant check."""
        def q(cur):
            first = self._first(cur, "file")
            cur.execute("SELECT source_id, revision, relations->>'hash' AS hash FROM guild.occurrences WHERE source = 'file'")
            here, can_hold = {(r["source_id"], r["revision"]): r["hash"] for r in cur.fetchall()}, self._can_hold(cur)
            added = 0
            for f in rows:
                path, rev = f.get("path"), f.get("rev")
                if can_hold and here.get((path, rev)) and f.get("hash") and here[path, rev] != f["hash"]:
                    self._hold(cur, "file", path, rev, {"hash": here[path, rev]}, {"hash": f["hash"]}, ["hash"])
                if not isinstance(path, str) or not isinstance(rev, str) or f.get("held") or (path, rev) in here \
                        or not 0 < len(path) <= 600 or len(rev) > 128:
                    continue
                own = {"ref": f.get("ref"), "hash": f.get("hash"), "bytes": f.get("size")}
                cur.execute("""INSERT INTO guild.occurrences (source, source_id, revision, sort, happened_at, body_chars,
                        whole, pointer, relations, baseline)
                    VALUES ('file', %s, %s, 'file revision', %s, 0, true, %s, %s, %s)
                    ON CONFLICT (source, source_id, revision) DO NOTHING""",
                            (path, rev, f.get("client_modified") or f.get("modified"), "working files: " + path,
                             json.dumps({k: v for k, v in own.items() if v is not None}), first))
                added += cur.rowcount
            if checked is not None:
                cur.execute("""INSERT INTO guild.occurrence_sources (source, heard_at) VALUES ('working-files', to_timestamp(%s))
                    ON CONFLICT (source) DO UPDATE SET heard_at = GREATEST(guild.occurrence_sources.heard_at, EXCLUDED.heard_at)""",
                            (checked,))
            return added
        return self._run(q)

    # ---- a partner's place --------------------------------------------------------------------------------------
    @staticmethod
    def _from(cur, reader):
        """When this partner started. A partner seen for the first time starts a day back, not at the beginning: what
        happened before that is history for it, also when a source brings it late."""
        cur.execute("INSERT INTO guild.occurrence_readers (reader) VALUES (%s) ON CONFLICT (reader) DO NOTHING", (reader,))
        cur.execute("SELECT from_at FROM guild.occurrence_readers WHERE reader = %s", (reader,))
        return cur.fetchone()["from_at"]

    def waiting(self, reader, limit=300) -> dict:
        """What arrived for this partner and was never handed to it: the ``limit`` rows that happened most recently,
        with a body excerpt, how many there are in all, and the oldest arrival among them. By when a thing happened,
        not when it arrived, so a backlog brought late does not stand in front of what was just written. Reads only;
        moves nothing."""
        _reader(reader)

        def q(cur):
            args = {"reader": reader, "from_at": self._from(cur, reader), "days": WINDOW_DAYS}
            cur.execute(f"SELECT count(*) AS n, min(o.arrived_at) AS oldest {_WAITING}", args)
            total = cur.fetchone()
            cur.execute(f"SELECT {_FIELDS}, left(o.body, 700) AS excerpt {_WAITING} "
                        "ORDER BY COALESCE(o.happened_at, o.arrived_at) DESC, o.no DESC LIMIT %(limit)s", dict(args, limit=limit))
            return {"rows": self._with_writer(cur, cur.fetchall()), "total": total["n"], "oldest": total["oldest"]}
        return self._run(q, serves=True)

    def hand(self, reader, numbers) -> int:
        """These rows were handed to this partner on a turn it answered."""
        _reader(reader)
        numbers = sorted({int(n) for n in numbers})
        if not numbers:
            return 0

        def q(cur):
            cur.execute("""INSERT INTO guild.occurrence_handed (reader, no)
                SELECT %s, o.no FROM guild.occurrences o WHERE o.no = ANY(%s) AND %s = ANY(o.readers)
                ON CONFLICT (reader, no) DO NOTHING""", (reader, numbers, reader))
            return cur.rowcount
        return self._run(q)

    def recall(self, reader, phrase, start=0):
        """Find visible exchanges and notes including older material. No opening, delivery or receipt is recorded.

        Match one literal fragment. Collapse copies only after checking readers, before pagination. Retain
        independently authored notes even when a later one replaces them. A matching old rationale still matters.
        """
        _reader(reader)
        if (not isinstance(phrase, str) or len(phrase) > 33 or type(start) is not int
                or not 0 <= start <= 999999):
            raise ValueError("invalid recall request")

        def q(cur):
            # Match on the preferred visible copy, never on a stale preview or on a hidden revision.
            cur.execute("""WITH editions AS (
                SELECT DISTINCT ON (source, source_id) source, source_id, no
                FROM guild.occurrences WHERE source IN ('exchange','note','handoff') AND %(reader)s = ANY(readers)
                ORDER BY source, source_id, whole DESC, no DESC
            ), matches AS (
                SELECT o.no, o.source, o.source_id, o.author, o.recipient, o.happened_at, o.arrived_at,
                       o.whole, o.relations->>'entry' AS entry, o.relations->>'request' AS request,
                       o.relations->>'topic' AS topic, o.relations->>'said_by' AS said_by,
                       strpos(lower(o.body), lower(%(phrase)s)) AS pos
                FROM editions e JOIN guild.occurrences o ON o.no=e.no
                WHERE %(reader)s = ANY(o.readers) AND (%(phrase)s = '' OR
                    strpos(lower(o.body), lower(%(phrase)s)) > 0 OR
                    strpos(lower(o.source_id), lower(%(phrase)s)) > 0 OR
                    strpos(lower(o.author), lower(%(phrase)s)) > 0 OR
                    strpos(lower(o.recipient), lower(%(phrase)s)) > 0 OR
                    strpos(lower(o.relations->>'topic'), lower(%(phrase)s)) > 0 OR
                    strpos(lower(o.relations->>'ref'), lower(%(phrase)s)) > 0)
                ORDER BY COALESCE(o.happened_at,o.arrived_at) DESC, o.no DESC LIMIT 9 OFFSET %(start)s
            )
            SELECT m.*, substring(o.body FROM greatest(1,m.pos-80) FOR 280) AS excerpt
            FROM matches m JOIN guild.occurrences o ON o.no=m.no
            WHERE %(reader)s = ANY(o.readers)
            ORDER BY COALESCE(m.happened_at,m.arrived_at) DESC, m.no DESC""",
                        dict(reader=reader, phrase=phrase, start=start))
            return cur.fetchall()
        return self._run(q, serves=True)

    def follow(self, reader, anchor, start=0):
        """Page through one visible request without opening its messages. See specs/partner-follow-through-p2.md."""
        _reader(reader)
        if (type(anchor) is not int or not 1 <= anchor < 10**12 or type(start) is not int
                or not 0 <= start <= 999999):
            raise ValueError("invalid request position")

        def q(cur):
            # Resolve the anchor and its siblings under the same snapshot. An invisible anchor cannot be
            # used to infer whether any visible sibling exists. Only then prefer the fullest visible edition.
            cur.execute("""WITH anchor AS (
                SELECT relations->>'request' AS rid FROM guild.occurrences
                WHERE source = 'exchange' AND no = %(anchor)s AND %(reader)s = ANY(readers)
                  AND length(relations->>'request') > 0 AND starts_with(source_id, (relations->>'request') || ':')
            ), visible AS (
                SELECT DISTINCT ON (o.source_id) o.no, o.source_id, coalesce(o.happened_at, o.arrived_at) AS at
                FROM anchor a JOIN guild.occurrences o ON o.relations->>'request' = a.rid
                WHERE o.source = 'exchange' AND %(reader)s = ANY(o.readers)
                  AND starts_with(o.source_id, a.rid || ':')
                ORDER BY o.source_id, o.whole DESC, o.no DESC
            ), page AS (
                SELECT no, at FROM visible ORDER BY at DESC, no DESC LIMIT 9 OFFSET %(start)s
            )
            SELECT o.no, o.source, o.author, o.recipient, o.happened_at, o.arrived_at, o.whole,
                   o.relations->>'entry' AS entry, o.relations->>'request' AS request,
                   left(o.body, 280) AS excerpt, length(o.body) > 280 AS clipped
            FROM page p JOIN guild.occurrences o ON o.no = p.no
            WHERE %(reader)s = ANY(o.readers) ORDER BY p.at DESC, p.no DESC""",
                        dict(anchor=anchor, reader=reader, start=start))
            return cur.fetchall()
        return self._run(q, serves=True)

    def pending(self, reader, start=0):
        """Preview possible follow-ups within current access. Missing evidence never establishes that work is due."""
        _reader(reader)
        if type(start) is not int or not 0 <= start <= 999999:
            raise ValueError("invalid review position")

        def q(cur):
            # One snapshot, visibility before grouping. A hidden reply must not change the visible queue.
            # Only an event time can establish a change after a result. See partner-follow-up-review-p2.md.
            cur.execute("""WITH visible AS (
                SELECT DISTINCT ON (source_id) no, relations->>'request' AS rid,
                    relations->>'entry' AS kind, happened_at, arrived_at
                FROM guild.occurrences
                WHERE source='exchange' AND %(reader)s=ANY(readers)
                  AND length(relations->>'request')>0
                  AND starts_with(source_id, (relations->>'request') || ':')
                ORDER BY source_id, whole DESC, no DESC
            ), history AS (
                SELECT rid, bool_or(kind='cancel') AS cancelled,
                       count(*) FILTER (WHERE kind='result') AS results,
                       max(happened_at) FILTER (WHERE kind='result') AS reported,
                       bool_or(kind='result' AND happened_at IS NULL) AS undated
                FROM visible GROUP BY rid
            ), candidates AS (
                SELECT DISTINCT ON (v.rid) v.rid, v.no, h.results>0 AS changed,
                       CASE v.kind WHEN 'needs_you' THEN 0 WHEN 'progress' THEN 1
                                   WHEN 'receipt' THEN 2 ELSE 3 END AS priority,
                       coalesce(v.happened_at,v.arrived_at) AS at
                FROM visible v JOIN history h USING(rid)
                WHERE NOT h.cancelled AND v.kind IN ('ask','receipt','progress','needs_you')
                  AND (h.results=0 OR (NOT h.undated AND v.kind IN ('progress','needs_you')
                                       AND v.happened_at>h.reported))
                ORDER BY v.rid, priority, at DESC, v.no DESC
            ), page AS (
                SELECT * FROM candidates ORDER BY priority, at DESC, no DESC LIMIT 9 OFFSET %(start)s
            )
            SELECT o.no, o.source, o.author, o.recipient, o.happened_at, o.arrived_at, o.whole,
                   o.relations->>'entry' AS entry, p.rid AS request, p.changed,
                   left(o.body,280) AS excerpt, length(o.body)>280 AS clipped
            FROM page p JOIN guild.occurrences o ON o.no=p.no
            WHERE %(reader)s=ANY(o.readers) ORDER BY p.priority,p.at DESC,p.no DESC""",
                        dict(reader=reader, start=start))
            return cur.fetchall()
        return self._run(q, serves=True)

    @staticmethod
    def _note_links(cur, reader, row):
        # A replacement can omit the original search words. Show which records to open in either direction.
        # The predecessor ids in raw relations are writer-supplied and cannot authorize a read.
        previous = row["relations"].pop("replaces_notes", [])
        cur.execute("""SELECT no, source_id, CASE WHEN source_id = ANY(%(previous)s) THEN 'earlier'
                       ELSE 'replacement' END AS direction
                       FROM guild.occurrences WHERE source = 'note' AND %(reader)s = ANY(readers)
                       AND no <> %(number)s AND (source_id = ANY(%(previous)s)
                            OR (relations->'replaces_notes') ? %(id)s)
                       ORDER BY CASE WHEN (relations->'replaces_notes') ? %(id)s THEN 0 ELSE 1 END,
                                COALESCE(happened_at, arrived_at) DESC, no DESC LIMIT 9""",
                    dict(previous=previous, reader=reader, number=row["no"], id=row["source_id"]))
        rows = cur.fetchall()
        row["note_links"] = rows[:8]
        row["more_note_links"] = len(rows) > 8

    def one(self, reader, no, page=1) -> dict | None:
        """One occurrence whole, for a partner allowed to see it, and the fact that it opened it. None: not there, or
        not this partner's to see; the partner is not told which, and guild.read_audit is (where migration 006 is)."""
        _reader(reader)

        def q(cur):
            cur.execute(f"SELECT {_FIELDS}, body FROM guild.occurrences o WHERE o.no = %s AND %s = ANY(o.readers)",
                        (no, reader))
            row = cur.fetchone()
            if row is not None:
                if row["source"] == "note":
                    self._note_links(cur, reader, row)
                if row["source"] == "exchange" and row["relations"].get("replaces"):
                    # A fuller copy and its predecessor can have different readers.
                    cur.execute("""SELECT 1 FROM guild.occurrences WHERE no = %s AND source = 'exchange'
                                   AND source_id = %s AND %s = ANY(readers)""",
                                (row["relations"]["replaces"], row["source_id"], reader))
                    if cur.fetchone() is None:
                        row["relations"].pop("replaces")
                if row["source"] == "exchange" and row["relations"].get("request"):
                    # Filter before choosing a revision or counting. A private reply must leave no hint.
                    # Match the complete ledger key, never the shortened label displayed on a turn.
                    cur.execute("""WITH visible AS (
                        SELECT DISTINCT ON (source_id) source_id, no, relations->>'entry' AS entry,
                            COALESCE(happened_at, arrived_at) AS at, whole
                        FROM guild.occurrences
                        WHERE source = 'exchange' AND %s = ANY(readers)
                            AND source_id LIKE %s AND relations->>'request' = %s
                        ORDER BY source_id, whole DESC, no DESC
                    )
                    SELECT no, entry, at, whole FROM visible WHERE no <> %s
                    ORDER BY CASE WHEN entry = 'ask' THEN 0
                                  WHEN entry IN ('result','cancel','needs_you') THEN 1 ELSE 2 END,
                             at DESC, no DESC LIMIT 9""", (reader, row["relations"]["request"] + ":%", row["relations"]["request"], no))
                    links = cur.fetchall()
                    row["related"] = links[:8]
                    row["more_related"] = len(links) > 8
                cur.execute("INSERT INTO guild.occurrence_opened (reader, no) VALUES (%s, %s)", (reader, no))
                self._with_writer(cur, [row])
            cur.execute("SELECT to_regclass('guild.read_audit') IS NOT NULL AS there")
            if cur.fetchone()["there"]:              # in the same transaction: nothing is served that is not on record
                cur.execute("""INSERT INTO guild.read_audit (reader, ref, page, outcome) VALUES (%(r)s, 'o-' || %(no)s, %(page)s,
                    CASE WHEN %(got)s THEN 'served' WHEN EXISTS (SELECT 1 FROM guild.occurrences WHERE no = %(no)s)
                         THEN 'denied' ELSE 'absent' END)""", {"r": reader, "no": no, "page": page, "got": row is not None})
            return row
        return self._run(q, serves=True)
