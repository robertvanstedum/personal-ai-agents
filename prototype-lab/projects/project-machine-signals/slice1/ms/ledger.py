"""Build the actual ledger from the database and the provider's own ledger, and compare to an expected one."""
import json

from . import common


def case_events(conn, case_id):
    """The events this case owns (bound when they changed or repeated it), never another case's."""
    r = conn.execute("SELECT count(*) AS n, (array_agg(event_id ORDER BY seq))[1] AS first,"
                     " (array_agg(event_id ORDER BY seq DESC))[1] AS last FROM case_events WHERE case_id=%s", (case_id,)).fetchone()
    return {"count": r["n"], "first": r["first"], "last": r["last"]}


def build(conn):
    fleet = common.load_fleet()
    t = lambda dt: common.tstr(dt, fleet)
    q = lambda sql, *a: conn.execute(sql, a).fetchall()
    ev = {"applied": 0, "repeat": 0, "stale": 0, "duplicate": 0, "replay_skipped": 0}
    for r in q("SELECT disposition, count(*) AS n FROM progress GROUP BY disposition"):
        if r["disposition"] != "pending":
            ev[r["disposition"]] = r["n"]
    ev["replay_skipped"] = q("SELECT count(*) AS n FROM trail WHERE kind='replay_skipped'")[0]["n"]
    return {
        "scenario": q("SELECT scenario FROM run")[0]["scenario"],
        "clock": t(common.get_clock(conn)),
        "events": ev,
        "conditions": [dict(machine=r["machine_id"], controller=r["controller"], fault=f"{r['spn']}/{r['fmi']}", status=r["status"])
                       for r in q("SELECT * FROM conditions ORDER BY machine_id, controller, spn, fmi")],
        "cases": [dict(case=r["case_id"], machine=r["machine_id"], controller=r["controller"], fault=f"{r['spn']}/{r['fmi']}",
                       status=r["status"], candidate=r["candidate"], acknowledged_by=r["acknowledged_by"],
                       acknowledged=t(r["acknowledged_at"]), exhausted=r["exhausted"], fleeting=r["fleeting"],
                       repeats=r["repeat_count"], occ=r["occurrence"], decided=t(r["decided_at"]), cleared=t(r["cleared_at"]),
                       closed=t(r["closed_at"]), events=case_events(conn, r["case_id"]))
                  for r in q("SELECT * FROM cases ORDER BY case_id")],
        "intents": [dict(case=r["case_id"], occ=r["occurrence"], purpose=r["purpose"], step=r["step"],
                         recipient=r["recipient"], status=r["status"], combined=r["combined"],
                         outbox="cancelled" if r["cancelled"] else "published" if r["published"] else "unpublished")
                    for r in q("SELECT i.*, o.published, o.cancelled FROM intents i JOIN outbox o USING (intent_id) ORDER BY i.seq")],
        "timers": [dict(case=r["case_id"], occ=r["occurrence"], kind=r["kind"], due=t(r["due_at"]), status=r["status"])
                   for r in q("SELECT * FROM timers ORDER BY timer_id")],
        "actions": [dict(case=r["case_id"], kind=r["kind"], actor=r["actor"], result=r["result"], at=t(r["at"]),
                         reason=r["reason"]) for r in q("SELECT * FROM actions ORDER BY at, action_id")],
        "provider": [dict(recipient=r["recipient"], channel=r["channel"], body=r["body"], duplicate=r["duplicate"])
                     for r in q("SELECT * FROM provider.messages ORDER BY id")],
        "work_orders": [dict(id=r["wo_id"], machine=r["machine_id"], fault=f"{r['spn']}/{r['fmi']}",
                             title=f"Inspect {r['machine_id']}, {common.fault_info(fleet, r['spn'], r['fmi'])['label']}",
                             reason=r["reason"], status=r["status"], opened=t(r["opened_at"]), case=r["case_id"],
                             occurrences=r["occurrences"], completed_by=r["completed_by"], completed=t(r["completed_at"]),
                             note=r["note"]) for r in q("SELECT * FROM work_orders ORDER BY wo_id")],
        "limits": [dict(limit=r["detail"]["limit"], case=r["case_id"], at=t(r["at"]))
                   for r in q("SELECT * FROM trail WHERE kind='limit_reached' ORDER BY seq")],
        "rejected": q("SELECT count(*) AS n FROM gateway_rejections")[0]["n"],
    }


def diff(expected, actual, path=""):
    out = []
    if isinstance(expected, dict) and isinstance(actual, dict):
        for k in sorted(set(expected) | set(actual)):
            if k not in actual:
                out.append((f"{path}/{k}", expected[k], "<missing>"))
            elif k not in expected:
                out.append((f"{path}/{k}", "<missing>", actual[k]))
            else:
                out += diff(expected[k], actual[k], f"{path}/{k}")
    elif isinstance(expected, list) and isinstance(actual, list):
        for i in range(max(len(expected), len(actual))):
            e = expected[i] if i < len(expected) else "<missing>"
            a = actual[i] if i < len(actual) else "<missing>"
            out += diff(e, a, f"{path}[{i}]")
    elif expected != actual:
        out.append((path or "/", expected, actual))
    return out


def report(name, differences):
    if not differences:
        return f"# Difference report: {name}\n\nExpected and actual ledgers are equal. No differences.\n"
    lines = [f"# Difference report: {name}", "", f"{len(differences)} difference(s).", "", "| Where | Expected | Actual |", "|---|---|---|"]
    for p, e, a in differences:
        lines.append(f"| `{p}` | `{json.dumps(e)}` | `{json.dumps(a)}` |")
    return "\n".join(lines) + "\n"
