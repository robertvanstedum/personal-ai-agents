"""What was decided, judged or learned, what it rested on, and what came of it (build plan slice 8). No model: a note becomes
a judgment only because its writer marked it (``scripts/mc_notes.py add --kind``), never because of its words.

The agents' note register stays as it is. This reads the notes already in the record. A judgment has no words of its own: it
names the note, and a partner who may not read that note learns nothing of it. Who said it is the writer's claim.
"""
from __future__ import annotations

from datetime import datetime, timezone

from core.occurrences import told

JUDGMENTS = "MINIMOI_CUBE_JUDGMENTS"
LISTED = 10
ROOM = 260

BRING = ("""INSERT INTO guild.judgments (source, source_id, kind, said_by, recorded_by, happened_at, arrived_at, stated_in, replaces)
    SELECT 'note', o.source_id, o.relations->>'kind', left(COALESCE(o.relations->>'said_by', ''), 64), o.author, o.happened_at,
        o.arrived_at, o.no, CASE WHEN jsonb_typeof(o.relations->'replaces_notes') = 'array'
            THEN ARRAY(SELECT jsonb_array_elements_text(o.relations->'replaces_notes')) ELSE '{}' END
    FROM guild.occurrences o WHERE o.source = 'note' AND o.relations->>'kind' IN ('decision', 'assessment', 'lesson')
        AND NOT EXISTS (SELECT 1 FROM guild.judgments j WHERE j.stated_in = o.no)
    ORDER BY o.no ON CONFLICT DO NOTHING""",
         """INSERT INTO guild.judgment_grounds (judgment_id, ref)
    SELECT DISTINCT j.id, g.ref FROM guild.judgments j JOIN guild.occurrences o ON o.no = j.stated_in
        CROSS JOIN LATERAL jsonb_array_elements_text(CASE WHEN jsonb_typeof(o.relations->'grounds') = 'array'
            THEN o.relations->'grounds' ELSE '[]' END) AS g(ref)
    WHERE length(g.ref) BETWEEN 1 AND 64 ON CONFLICT DO NOTHING""",
         # A ground may arrive after what rests on it. A request is named by its ask.
         """UPDATE guild.judgment_grounds g SET occurrence_id = f.no FROM (
        SELECT DISTINCT ON (w.judgment_id, w.ref) w.judgment_id, w.ref, o.no FROM guild.judgment_grounds w JOIN guild.occurrences o
            ON (o.source = 'note' AND o.source_id = w.ref) OR (o.source = 'exchange' AND o.source_id = w.ref || ':ask')
        WHERE w.occurrence_id IS NULL ORDER BY w.judgment_id, w.ref, o.whole DESC, o.no DESC) f
    WHERE g.judgment_id = f.judgment_id AND g.ref = f.ref""",
         """INSERT INTO guild.outcomes (judgment_id, observed_at, arrived_at, occurrence_id)
    SELECT j.id, o.happened_at, o.arrived_at, o.no FROM guild.occurrences o
        JOIN guild.judgments j ON j.source = 'note' AND j.source_id = o.relations->>'outcome_of'
    WHERE o.source = 'note' AND o.relations ? 'outcome_of' AND j.stated_in <> o.no ORDER BY o.no ON CONFLICT DO NOTHING""")


def bring(cur) -> dict:
    """Every marked note that is not a judgment yet, its grounds, and what later notes say came of one: rows added by each."""
    return dict(zip(("judgments", "grounds", "grounds_found", "outcomes"),
                    [cur.execute(q) or max(cur.rowcount, 0) for q in BRING]))


# One this reader may see and that no note replaces. Where a replacement exists that they may not see, that is said without it.
STANDING = """FROM guild.judgments j JOIN guild.occurrences o ON o.no = j.stated_in
    WHERE %(reader)s = ANY(o.readers) AND NOT EXISTS (SELECT 1 FROM guild.occurrences r WHERE r.source = 'note'
        AND (r.relations->'replaces_notes') ? j.source_id AND %(reader)s = ANY(r.readers))"""
LIST = f"""SELECT j.id, j.kind, j.said_by, j.stated_in, o.no, o.author, o.happened_at, o.arrived_at, o.relations->>'topic' AS topic,
        left(o.body, 700) AS excerpt, o.body_chars, count(*) OVER () AS total,
        EXISTS (SELECT 1 FROM guild.occurrences r WHERE r.source = 'note' AND (r.relations->'replaces_notes') ? j.source_id) AS unsure
    {STANDING} ORDER BY COALESCE(j.happened_at, j.arrived_at) DESC, j.id DESC LIMIT %(limit)s OFFSET %(skip)s"""


def ready(cur) -> bool:
    cur.execute("SELECT to_regclass('guild.judgments') IS NOT NULL AS there")
    return bool(cur.fetchone()["there"])


def standing(record, reader) -> int:
    """How many this reader may see and nothing replaces. 0 also where the tables were never made."""
    def q(cur):
        if not ready(cur):
            return 0
        cur.execute("SELECT count(*) AS n " + STANDING, {"reader": reader})
        return cur.fetchone()["n"]
    return record._run(q)


def _links(cur, reader, ids):
    """{judgment id: {"grounds": [...], "outcomes": [...], "absent": n}}: only items this reader may see are named. One they
    may not see counts as not here, so it is not told apart from one that never arrived."""
    out = {i: {"grounds": [], "outcomes": [], "absent": 0} for i in ids}
    cur.execute("""SELECT g.judgment_id AS id, o.no FROM guild.judgment_grounds g LEFT JOIN guild.occurrences o
        ON o.no = g.occurrence_id AND %s = ANY(o.readers) WHERE g.judgment_id = ANY(%s) ORDER BY o.no""", (reader, ids))
    for r in cur.fetchall():
        if r["no"] is None:
            out[r["id"]]["absent"] += 1
        else:
            out[r["id"]]["grounds"].append(r["no"])
    cur.execute("""SELECT c.judgment_id AS id, o.no FROM guild.outcomes c JOIN guild.occurrences o ON o.no = c.occurrence_id
        WHERE %s = ANY(o.readers) AND c.judgment_id = ANY(%s) ORDER BY COALESCE(o.happened_at, o.arrived_at), o.no""", (reader, ids))
    for r in cur.fetchall():
        out[r["id"]]["outcomes"].append(r["no"])
    return out


def _tail(link) -> str:
    def named(numbers):
        return ", ".join(f"o-{n}" for n in numbers[:8]) + (f" and {len(numbers) - 8} more" if len(numbers) > 8 else "")
    rests = named(link["grounds"])
    if link["absent"]:
        rests += (" and " if rests else "") + f"{link['absent']} that cannot be opened here"
    return (f" Rests on {rests}." if rests else " What it rests on was not stated.") + (
        f" What came of it: {named(link['outcomes'])}." if link["outcomes"] else " No outcome is on record.")


def listed(record, reader, start=1, now=None) -> tuple[list[str], dict]:
    """``o-judgments``: what stands, newest first, ten at a time."""
    now, start = now or datetime.now(timezone.utc), max(start, 1)

    def q(cur):
        if not ready(cur):
            return None, {}
        cur.execute(LIST, {"reader": reader, "limit": LISTED, "skip": start - 1})
        rows = cur.fetchall()
        return record._with_writer(cur, rows), _links(cur, reader, [r["id"] for r in rows])
    rows, links = record._run(q, serves=True)
    if not rows:
        return ["Nothing at that position." if start > 1 else "No decision, assessment or lesson has been marked as one in this "
                "record. That does not mean none was made: search the notes."], {"judgments": 0 if start == 1 else None}
    total = rows[0]["total"]
    lines = [f"Decisions, assessments and lessons marked as such by their writer and not replaced: {total}, newest first. Who said "
             "it is the writer's claim, and none of it is an approval of anything new."]
    for r in rows:
        words, cut = told.said(r["excerpt"], ROOM)
        mark = told.writer(r)
        lines.append(f"- {told.clock(r['happened_at'] or r['arrived_at'], now)} {r['kind']} of {told.name(r['said_by'])}, noted by "
                     f"{told.name(r['author'])} (o-{r['no']}){f' [{mark}]' if mark else ''}"
                     + (f", topic “{told.said(r['topic'], 80)[0]}”" if r["topic"] else "")
                     + f": “{words}”{' (excerpt)' if cut or r['body_chars'] > len(r['excerpt']) else ''}."
                     + (" Whether it still stands cannot be said here." if r["unsure"] else "") + _tail(links[r["id"]]))
    left = total - (start - 1 + len(rows))
    if left > 0:
        lines.append(f"({left} more: open o-judgments again with {'start' if reader == 'mc' else 'offset'} {start + len(rows)}.)")
    return lines, {"judgments": total, "listed": [r["no"] for r in rows]}


def about(record, reader, no) -> str:
    """One line for a note that is a judgment, when it is opened whole. Empty for any other. The caller has checked access."""
    def q(cur):
        if not ready(cur):
            return ""
        cur.execute("SELECT id, kind FROM guild.judgments WHERE stated_in = %s", (no,))
        row = cur.fetchone()
        if row is None:
            return ""
        return (f"Its writer marked it as {'an' if row['kind'] == 'assessment' else 'a'} {row['kind']}."
                + _tail(_links(cur, reader, [row["id"]])[row["id"]]))
    return record._run(q, serves=True)
