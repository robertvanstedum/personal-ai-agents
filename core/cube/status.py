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
SKEW = timedelta(minutes=2)            # two clocks may differ this much; anything dated later than that proves nothing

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


LATE = "{} asks are past their review time without a result"


def _there(cur, table) -> bool:
    cur.execute("SELECT to_regclass(%s) IS NOT NULL AS there", (table,))
    return cur.fetchone()["there"]


def _fresh(at, now, bound):
    return at is not None and -SKEW <= now - at <= bound


def _verifier(cur, now):
    cur.execute("SELECT finished_at, clean, findings FROM guild.verifier_runs ORDER BY run_id DESC LIMIT 1")
    row = cur.fetchone()
    if row is None or not _fresh(row["finished_at"], now, VERIFIER_FRESH):
        return {"ok": None, "at": row and row["finished_at"], "why": "what is owed has not been checked in the last 15 minutes"}
    count = {k: sum(f["kind"] == k for f in row["findings"]) for k in ("overdue", "missing_terms")}
    return {"ok": row["clean"], "at": row["finished_at"], **count,
            "why": "" if row["clean"] else LATE.format(count["overdue"])}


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
    oldest_task, known = _task_service(cur, now)
    if oldest_task is not None:
        oldest["task service"] = oldest_task
    if not known:
        not_read.append("task service")
    since = {name: at.isoformat() for name, at in sorted(oldest.items())}
    why = _effects_why(since, not_read)
    return {"ok": False if oldest else None if not_read else True, "oldest_unconfirmed": min(oldest.values(), default=None),
            "unconfirmed": sorted(oldest), "since": since, "not_read": not_read, "why": why}


def _task_service(cur, now):
    """(when its oldest effect without a confirmed result was last touched, whether it is known to have no other). Its record
    is in a store this process has no login for: the portal asks it once a minute (producers.tasks) and this reads the answer."""
    if not _there(cur, "guild.effect_readings"):
        return None, False
    cur.execute("SELECT read_at, complete, oldest_at FROM guild.effect_readings WHERE system = 'task service'")
    row = cur.fetchone()
    if row is None or not _fresh(row["read_at"], now, UNCONFIRMED_AFTER):
        return None, False
    late = row["oldest_at"] is not None and now - row["oldest_at"] >= UNCONFIRMED_AFTER
    return row["oldest_at"] if late else None, row["complete"]


def _effects_why(since, not_read):
    """``since``: {approval system: when its oldest was last heard of}, so an old leftover does not read as new trouble."""
    said = [f"{name} (since {str(at)[:10]})" if at else name for name, at in since.items()]
    return "no confirmed result: " + ", ".join(said) if said else "not read: " + ", ".join(not_read) if not_read else ""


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
    failing = [r["source_id"] for r in cur.fetchall() if r["relations"].get("needs_action")]
    cur.execute("SELECT max(happened_at) AS at FROM guild.occurrences WHERE source = 'backup' AND starts_with(source_id, %s)",
                (host + ":",))
    at = cur.fetchone()["at"]
    fresh = _fresh(at, now, BACKUP_FRESH)
    return {"ok": False if failing else True if fresh else None, "at": at, "failing": failing,
            "why": _failing_why(failing) if failing else "" if fresh else "no completed backup is on record for the last 36 hours"}


def _failing_why(source_ids):
    return "failing: " + ", ".join(s.split(":", 1)[1] for s in source_ids)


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


NOT_SHOWN = "this part cannot be said in full here"
LATE_SEEN = """SELECT count(*) AS n FROM guild.obligations b JOIN guild.occurrences o ON o.no = b.ask_ref
    WHERE b.state = 'overdue' AND %(reader)s = ANY(b.readers) AND %(reader)s = ANY(o.readers)"""
NEWEST_SEEN = """SELECT source_id FROM (SELECT DISTINCT ON (source_id) source_id, readers, relations FROM guild.occurrences
    WHERE source = %(source)s ORDER BY source_id, no DESC) x WHERE %(reader)s = ANY(readers)"""


def for_reader(cur, reader, inputs, now) -> tuple[bool | None, list[str]]:
    """The stored inputs as this partner may hear them: ``(well, reasons)``.

    The pass looks at everything, also at rows a partner may not see. So each input that rests on such rows is judged again
    over what this one may see. A failure they may not see becomes "cannot be said", without a number or a name, and never
    a pass. The comparison of what is owed is dated on its own: a fresh status over an old comparison does not vouch for it."""
    if not isinstance(inputs, dict) or not all(isinstance(i, dict) and "ok" in i for i in inputs.values()):
        return None, [NOT_SHOWN]
    out = {name: {"ok": i["ok"], "why": i.get("why") or ""} for name, i in inputs.items()}
    unsaid = {"ok": None, "why": NOT_SHOWN}
    if "verifier" in inputs:
        run = _verifier(cur, now)
        cur.execute(LATE_SEEN, {"reader": reader})
        late = cur.fetchone()["n"]
        out["verifier"] = ({"ok": None, "why": run["why"]} if run["ok"] is None else {"ok": False, "why": LATE.format(late)} if late
                           else out["verifier"] if inputs["verifier"]["ok"] is not False and run["ok"] else unsaid)
    if inputs.get("effects", {}).get("ok") is False:
        effects = inputs["effects"]
        names = list(effects.get("unconfirmed") or [])
        if "work threads" in names:
            cur.execute(NEWEST_SEEN + " AND relations->>'state' = 'held' LIMIT 1", {"reader": reader, "source": "guard"})
            if cur.fetchone() is None:
                names.remove("work threads")
        out["effects"] = {"ok": False, "why": _effects_why({n: (effects.get("since") or {}).get(n) for n in names}, [])} if names else unsaid
    if inputs.get("backup", {}).get("ok") is False:
        failing = list(inputs["backup"].get("failing") or [])
        cur.execute(NEWEST_SEEN + " AND source_id = ANY(%(ids)s)", {"reader": reader, "source": "job", "ids": failing})
        seen = {r["source_id"] for r in cur.fetchall()}
        failing = [s for s in failing if s in seen]
        out["backup"] = {"ok": False, "why": _failing_why(failing)} if failing else unsaid
    return judge(out)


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
