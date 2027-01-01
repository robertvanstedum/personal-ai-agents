"""What is owed: every ask in the record, followed until proof arrives (contracts section 5).

The ask stays in the request ledger. Here it is one row that says who owes what to whom, by when, and what closed it.
What closes it is fixed, and is always an occurrence of this very request that happened after it was asked:

    met                     a result from the party that owes it
    withdrawn               a cancel from the party that asked
    closed_without_result   a cancel from anyone else

A receipt is a pickup and progress is a message; neither closes anything. Acceptance is its own fixed first line in a progress
report of the party that owes it (``agent_requests.py accept``); the first one counts. ``met`` says that proof
arrived, not that the work is good. A result that arrives late still closes what was overdue.

An ask says when it wants proof with ``review_by`` in its links (``agent_requests.py ask --review-by``). One that does not
is kept, and is reported as missing terms, unless the party that owes it names a time when it accepts: nothing here invents a
deadline, and an acceptance never moves the one the ask set.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone

from core.agent_requests.ledger import accepted

INTAKE = """INSERT INTO guild.obligations (source, ask_id, ask_ref, goal, asked_by, owed_by, asked_at, review_at, readers)
    SELECT DISTINCT ON (o.relations->>'request') 'exchange', o.relations->>'request', o.no,
        left(btrim(regexp_replace(o.body, '\\s+', ' ', 'g')), 300), o.author, o.recipient, o.happened_at,
        CASE WHEN o.relations->>'review_by' ~ '^[0-9]{8}T[0-9]{6}Z$'
             THEN to_timestamp(o.relations->>'review_by', 'YYYYMMDD"T"HH24MISS"Z"')::timestamp AT TIME ZONE 'UTC' END,
        o.readers
    FROM guild.occurrences o
    WHERE o.source = 'exchange' AND o.relations->>'entry' = 'ask' AND NOT o.baseline AND o.happened_at IS NOT NULL
      AND o.relations->>'request' IS NOT NULL
      AND NOT EXISTS (SELECT 1 FROM guild.obligations b WHERE b.source = 'exchange' AND b.ask_id = o.relations->>'request')
    ORDER BY o.relations->>'request', o.no DESC
    ON CONFLICT DO NOTHING"""

ACCEPTANCES = """SELECT x.source, x.ask_id, x.revision, o.no, o.author, o.happened_at, o.body
    FROM guild.obligations x JOIN guild.occurrences o ON o.source = 'exchange' AND o.relations->>'request' = x.ask_id
     AND o.relations->>'entry' = 'progress' AND o.author = x.owed_by AND o.happened_at >= x.asked_at
    WHERE x.source = 'exchange' AND x.state IN ('open', 'overdue') AND x.accepted_at IS NULL AND o.body LIKE 'Accepted this request%'
    ORDER BY o.happened_at, o.no LIMIT 500"""
ACCEPT = """UPDATE guild.obligations SET accepted_at = %s, accepted_by = %s, accepted_ref = %s, review_at = COALESCE(review_at, %s)
    WHERE (source, ask_id, revision) = (%s, %s, %s) AND accepted_at IS NULL"""

# The first occurrence that closes it. A result and a cancel can both be there: what happened first counts.
SETTLE = """UPDATE guild.obligations b SET state = c.state, closing_ref = c.no, closed_by = c.author, closed_at = c.happened_at
    FROM (SELECT DISTINCT ON (x.ask_id) x.source, x.ask_id, x.revision, o.no, o.author, o.happened_at,
              CASE WHEN o.relations->>'entry' = 'result' THEN 'met'
                   WHEN o.author = x.asked_by THEN 'withdrawn' ELSE 'closed_without_result' END AS state
          FROM guild.obligations x JOIN guild.occurrences o
            ON o.source = 'exchange' AND o.relations->>'request' = x.ask_id AND o.happened_at >= x.asked_at
           AND ((o.relations->>'entry' = 'result' AND o.author = x.owed_by) OR o.relations->>'entry' = 'cancel')
          WHERE x.source = 'exchange' AND x.state IN ('open', 'overdue')
          ORDER BY x.ask_id, x.revision DESC, o.happened_at, o.no) c
    WHERE (b.source, b.ask_id, b.revision) = (c.source, c.ask_id, c.revision)"""

OVERDUE = "UPDATE guild.obligations SET state = 'overdue' WHERE state = 'open' AND review_at <= clock_timestamp()"
FINDINGS = """SELECT CASE WHEN state = 'overdue' THEN 'overdue' ELSE 'missing_terms' END AS kind, ask_ref AS ref,
        owed_by, asked_by, COALESCE(review_at, asked_at) AS since FROM guild.obligations
    WHERE state = 'overdue' OR (state = 'open' AND review_at IS NULL) ORDER BY 1 DESC, since LIMIT 200"""


def _accept(cur) -> int:
    """Write the first acceptance of each open ask. Its time is read here and not in the query: words an agent typed must not be
    able to stop the whole comparison with a date that does not exist."""
    cur.execute(ACCEPTANCES)
    n = 0
    for r in cur.fetchall():
        said = accepted({"kind": "progress", "text": r["body"]})
        if said is not None:
            by = datetime.strptime(said["by"], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc) if said["by"] else None
            cur.execute(ACCEPT, (r["happened_at"], r["author"], r["no"], by, r["source"], r["ask_id"], r["revision"]))
            n += cur.rowcount
    return n


def verify(cur) -> dict:
    """One comparison of what is owed with what arrived, inside the caller's transaction. ``clean``: nothing overdue.
    An ask with no review time is listed and does not make a run unclean: it is unfinished terms, not missed work."""
    cur.execute("SELECT clock_timestamp() AS at")
    started = cur.fetchone()["at"]
    cur.execute(INTAKE)
    new = cur.rowcount
    taken_on = _accept(cur)                 # before what closes it: both can arrive in one pass
    cur.execute(SETTLE)
    closed = cur.rowcount
    cur.execute(OVERDUE)
    cur.execute(FINDINGS)
    findings = [{**r, "ref": f"o-{r['ref']}", "since": r["since"].isoformat()} for r in cur.fetchall()]
    clean = not any(f["kind"] == "overdue" for f in findings)
    cur.execute("""INSERT INTO guild.verifier_runs (started_at, finished_at, clean, findings)
        VALUES (%s, clock_timestamp(), %s, %s) RETURNING run_id, finished_at""", (started, clean, json.dumps(findings)))
    row = cur.fetchone()
    return {"run_id": row["run_id"], "at": row["finished_at"], "clean": clean, "findings": findings, "new": new, "accepted": taken_on, "closed": closed}
