"""Is this installation well: yes, no, or cannot say (contracts section 6).

``well`` is True only when every input was read, is fresh and passes. A known failure makes it False, also when another
input cannot be read. No known failure and anything missing or old makes it None, said as "cannot say", never as well.
Every input says ``ok`` in the same three values and why; ``reasons`` lists whatever is not True.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

VERIFIER_FRESH = timedelta(minutes=15)
BACKUP_FRESH = timedelta(hours=36)
ROUTE_FRESH = timedelta(hours=26)
UNCONFIRMED_AFTER = timedelta(minutes=15)

# Actions that were started and whose result nobody confirmed, per approval system: (name, table, query for the oldest).
EFFECTS = (
    ("partner actions", "guild.mc_action_receipts",
     "SELECT min(updated_at) AS at FROM guild.mc_action_receipts WHERE state IN ('unknown', 'dispatched') AND updated_at < %s"),
    ("delegated jobs", "guild.mc_delegations",
     "SELECT min(COALESCE(heartbeat_at, started_at, created_at)) AS at FROM guild.mc_delegations "
     "WHERE state = 'unknown' AND COALESCE(heartbeat_at, started_at, created_at) < %s"),
    ("supervision decisions", "guild.supervision_decisions",
     "SELECT min(decided_at) AS at FROM guild.supervision_decisions WHERE state = 'approved' AND delivered_at IS NULL "
     "AND requester->>'agent' <> 'runtime' AND decided_at < %s"),
)
GUARD = """SELECT min(arrived_at) AS at FROM (SELECT DISTINCT ON (source_id) arrived_at, relations->>'state' AS state
    FROM guild.occurrences WHERE source = 'guard' ORDER BY source_id, no DESC) g WHERE state = 'held'"""


def _there(cur, table) -> bool:
    cur.execute("SELECT to_regclass(%s) IS NOT NULL AS there", (table,))
    return cur.fetchone()["there"]


def _fresh(at, now, bound):
    return at is not None and now - at <= bound


def _verifier(cur, now):
    cur.execute("SELECT finished_at, clean, findings FROM guild.verifier_runs ORDER BY run_id DESC LIMIT 1")
    row = cur.fetchone()
    if row is None or not _fresh(row["finished_at"], now, VERIFIER_FRESH):
        return {"ok": None, "at": row and row["finished_at"], "why": "what is owed has not been checked in the last 15 minutes"}
    count = {k: sum(f["kind"] == k for f in row["findings"]) for k in ("overdue", "missing_terms")}
    return {"ok": row["clean"], "at": row["finished_at"], **count,
            "why": "" if row["clean"] else f"{count['overdue']} asks are past their review time without a result"}


def _effects(cur, now):
    oldest, not_read = {}, []
    for name, table, query in EFFECTS:
        if not _there(cur, table):
            not_read.append(name)
            continue
        cur.execute(query, (now - UNCONFIRMED_AFTER,))
        at = cur.fetchone()["at"]
        if at is not None:
            oldest[name] = at
    cur.execute("SELECT heard_at FROM guild.occurrence_sources WHERE source = 'producer:guard'")
    heard = cur.fetchone()
    if heard is None or not _fresh(heard["heard_at"], now, UNCONFIRMED_AFTER):
        not_read.append("work threads")
    cur.execute(GUARD)
    held = cur.fetchone()["at"]
    if held is not None:
        oldest["work threads"] = held
    not_read.append("task service")                 # its record is in a database this process has no login for
    why = ("no confirmed result: " + ", ".join(sorted(oldest)) if oldest else "") or "not read: " + ", ".join(not_read)
    return {"ok": False if oldest else None if not_read else True, "oldest_unconfirmed": min(oldest.values(), default=None),
            "not_read": not_read, "why": why}


def _sources(cur, now):
    cur.execute("""SELECT e.source AS name, e.bound_s, e.required, s.heard_at FROM guild.expected_sources e
        LEFT JOIN guild.occurrence_sources s USING (source) ORDER BY 1""")
    rows = [dict(r, ok=True if _fresh(r["heard_at"], now, timedelta(seconds=r["bound_s"])) else None) for r in cur.fetchall()]
    silent = [r["name"] for r in rows if r["required"] and r["ok"] is None]
    return {"ok": None if silent or not rows else True, "each": rows,
            "why": "not heard from in time: " + ", ".join(silent) if silent else "" if rows else "no source is expected"}


def _backup(cur, now, host):
    cur.execute("""SELECT DISTINCT ON (source_id) source_id, relations FROM guild.occurrences
        WHERE source = 'job' AND starts_with(source_id, %s) AND position('backup' in source_id) > 0 ORDER BY source_id, no DESC""",
                (host + ":",))
    failing = [r["source_id"].split(":", 1)[1] for r in cur.fetchall() if r["relations"].get("needs_action")]
    cur.execute("SELECT max(happened_at) AS at FROM guild.occurrences WHERE source = 'backup' AND starts_with(source_id, %s)",
                (host + ":",))
    at = cur.fetchone()["at"]
    fresh = _fresh(at, now, BACKUP_FRESH)
    return {"ok": False if failing else True if fresh else None, "at": at,
            "why": "failing: " + ", ".join(failing) if failing else "" if fresh else "no completed backup is on record for the last 36 hours"}


def _owner_route(cur, now):
    if not _there(cur, "guild.owner_notices"):
        return {"ok": None, "at": None, "why": "the warning route to the owner is not tested here"}
    cur.execute("SELECT at, outcome FROM guild.owner_notices WHERE reason_code = 'route_test' ORDER BY id DESC LIMIT 1")
    row = cur.fetchone()
    if row is None or not _fresh(row["at"], now, ROUTE_FRESH):
        return {"ok": None, "at": row and row["at"], "why": "the warning route has not been tested in the last day"}
    return {"ok": {"sent": True, "refused": False}.get(row["outcome"]), "at": row["at"],
            "why": "" if row["outcome"] == "sent" else f"the last test of the warning route was {row['outcome']}"}


def judge(inputs) -> tuple[bool | None, list[str]]:
    """The rule above, over ``{name: {ok, why}}``."""
    states = [i["ok"] for i in inputs.values()]
    well = False if any(s is False for s in states) else True if states and all(s is True for s in states) else None
    order = sorted(inputs.items(), key=lambda kv: kv[1]["ok"] is None)          # known failures first
    return well, [f"{name}: {i['why']}" for name, i in order if i["ok"] is not True]


def compute(cur, now=None, host="dev") -> dict:
    """The status as of now. An input that raises is an input that could not be read; the others still count."""
    now, inputs = now or datetime.now(timezone.utc), {}
    for name, read in (("verifier", _verifier), ("effects", _effects), ("sources", _sources),
                       ("backup", lambda c, n: _backup(c, n, host)), ("owner_route", _owner_route)):
        cur.execute("SAVEPOINT one_input")
        try:
            inputs[name] = read(cur, now)
            cur.execute("RELEASE SAVEPOINT one_input")
        except Exception as exc:
            cur.execute("ROLLBACK TO SAVEPOINT one_input")
            inputs[name] = {"ok": None, "why": f"could not be read ({type(exc).__name__})"}
    well, reasons = judge(inputs)
    return {"as_of": now, "well": well, "inputs": inputs, "reasons": reasons}


def _plain(value):
    return value.isoformat() if isinstance(value, datetime) else str(value)


def keep(cur, doc) -> dict:
    """Store this pass; the document as anyone reads it, with its times as text."""
    out = json.loads(json.dumps(doc, default=_plain))
    cur.execute("INSERT INTO guild.status_passes (as_of, well, doc) VALUES (%s, %s, %s)", (doc["as_of"], doc["well"], json.dumps(out)))
    cur.execute("DELETE FROM guild.status_passes WHERE as_of < clock_timestamp() - interval '365 days'")
    return out


def words(doc) -> str:
    """The status in two lines a partner can repeat."""
    head = {True: "Well", False: "NOT well", None: "CANNOT SAY whether it is well"}[doc["well"]]
    return f"{head}, as of {str(doc['as_of'])[:16].replace('T', ' ')} UTC." + ("".join(f"\n- {r}" for r in doc["reasons"]))
