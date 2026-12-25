"""Read-only HTML case trail for the current run. One static file; opens from disk, no server."""
import html
import json
from pathlib import Path

from . import common

CSS = """
body{font:15px/1.45 -apple-system,system-ui,sans-serif;margin:2rem auto;max-width:980px;padding:0 1rem;color:#1b1f23}
h1{font-size:1.4rem;margin-bottom:.2rem}h2{margin-top:2.2rem;font-size:1.15rem}
.meta{color:#57606a;font-size:.9rem}
table{border-collapse:collapse;width:100%;margin:.6rem 0}
td,th{border-bottom:1px solid #d8dee4;padding:.35rem .5rem;text-align:left;vertical-align:top}
th{font-size:.8rem;color:#57606a;text-transform:uppercase;letter-spacing:.03em}
td.t{white-space:nowrap;font-variant-numeric:tabular-nums;width:6.5rem}
td.k{white-space:nowrap;width:9.5rem;font-size:.85rem;color:#57606a}
tr.msg td.d{background:#f1f8ff}tr.state td.d{background:#fff8e6}tr.bad td.d{background:#fff0f0}
.pill{display:inline-block;padding:.05rem .5rem;border-radius:1rem;background:#ddf4ff;font-size:.85rem}
.foot{margin-top:2.5rem;color:#57606a;font-size:.85rem}
"""

LABEL = {
    "event_applied": "Event", "event_duplicate": "Event", "event_stale": "Event", "event_ignored": "Event",
    "replay_skipped": "Replay", "repeat": "Repeat", "condition_changed": "Condition", "case_opened": "Case",
    "case_reopened": "Case", "case_state": "Case", "case_assigned": "Case", "timer_scheduled": "Timer",
    "timer_fired": "Timer", "timer_cancelled": "Timer", "intent_created": "Message planned",
    "intent_cancelled": "Message cancelled", "attempt_stored": "Attempt stored", "delivery_accepted": "Message accepted",
    "send_skipped": "Send skipped", "command": "Command", "command_replayed": "Command", "command_conflict": "Command",
    "case_escalated": "Escalation", "limit_reached": "Limit", "work_order_opened": "Work order",
    "work_order_updated": "Work order", "work_order_kept": "Work order", "work_order_completed": "Work order",
    "intent_held": "Message held", "platform_alarm": "Platform", "relay_unconfirmed": "Relay",
}
CLASS = {"limit_reached": "bad", "command_conflict": "bad", "relay_unconfirmed": "bad", "intent_held": "bad",
         "work_order_opened": "state", "work_order_completed": "state", "delivery_accepted": "msg", "case_state": "state", "case_opened": "state", "case_reopened": "state",
         "intent_cancelled": "bad", "timer_cancelled": "bad", "event_duplicate": "bad", "event_stale": "bad"}


def describe(r, fleet):
    d = r["detail"]
    t = lambda v: common.tstr(__import__("datetime").datetime.fromisoformat(v), fleet) if isinstance(v, str) else v
    k = r["kind"]
    if k == "event_applied":
        return f"{d['event_id']} stored by the gateway and applied. Faults reported: {', '.join(f'{s}/{f}' for s, f in d['faults']) or 'none (complete report, fault absent)'}. Observed {t(d['observed_at'])}."
    if k == "event_duplicate":
        return f"{d['event_id']} arrived again. Same event id: nothing changes."
    if k == "event_stale":
        return f"{d['event_id']} is not newer than what was applied (boot, sequence {d['got']} vs {d['newest']}). Ignored."
    if k == "event_ignored":
        return f"{d['event_id']}: {d['reason']}."
    if k == "replay_skipped":
        return f"Topic position {d['partition']}/{d['offset']} was already processed before a restart. Skipped."
    if k == "repeat":
        return f"{d['event_id']}: fault still reported. Counted, nothing sent."
    if k == "condition_changed":
        return f"Fault {d['fault']} on {d['controller']}: {d['frm']} → {d['to']}."
    if k == "case_opened":
        return f"Case opened, status {d['status']}. Candidate: {d['candidate']}. Nobody has acknowledged it yet."
    if k == "case_reopened":
        extra = " One combined message replaces the cleared notice." if d.get("combined") else ""
        return f"Fault returned inside the quiet interval. Same case, occurrence {d['occurrence']}, candidate {d['candidate']}.{extra}"
    if k == "case_state":
        return f"{d['frm']} → {d['to']} ({d['reason']})."
    if k == "case_assigned":
        return f"{d['by']} assigned the case to {d['candidate']}."
    if k == "case_escalated":
        return f"Escalation step {d['step']} to {d['to']}: {d['reason']}."
    if k == "limit_reached":
        extra = {x: y for x, y in d.items() if x != "limit"}
        return f"Limit {d['limit']} reached{(' ' + json.dumps(extra, default=str)) if extra else ''}."
    if k == "intent_held":
        return f"{d['purpose']} to {d['recipient']} held: {d['reason']}."
    if k == "platform_alarm":
        return f"Platform alarm: {d['reason']}."
    if k == "relay_unconfirmed":
        return f"{d['reason']}."
    if k in ("work_order_opened", "work_order_updated", "work_order_kept"):
        return f"Work order {d.get('work_order', '')}: {k.split('_', 2)[2]} ({d.get('reason') or str(d.get('occurrences')) + ' occurrence(s)'})."
    if k == "work_order_completed":
        return f"Work order {d['work_order']} completed by {d['by']}: “{html.escape(d['note'])}”."
    if k in ("command_replayed", "command_conflict"):
        return f"{d['actor']}: {d['kind']} with command id {d['command_id']} " + ("repeated; the earlier result stands." if k == "command_replayed" else "conflicts with an earlier request.")
    if k == "timer_scheduled":
        return f"{d['kind']} due {t(d['due'])}."
    if k == "timer_fired":
        return f"{d['kind']} fired. Rechecked: {d['recheck']}."
    if k == "timer_cancelled":
        return f"{d['kind']} cancelled: {d['reason']}."
    if k == "intent_created":
        return f"{d['purpose']} (step {d['step']}) to {d['recipient']}."
    if k == "intent_cancelled":
        return f"{d['purpose']} to {d['recipient']} was never sent: {d['reason']}."
    if k == "attempt_stored":
        return f"Attempt {d['attempt']} for {d['recipient']} stored before sending ({d['channel']})."
    if k == "delivery_accepted":
        return f"Provider accepted ({d['provider_ref']}). To {d['recipient']}: “{html.escape(d['body'])}”"
    if k == "send_skipped":
        return f"Skipped: {d['reason']}."
    if k == "command":
        why = f" ({d['reason']})" if d.get("reason") else ""
        return f"{d['actor']}: {d['kind']} → {d['result']}{why}."
    return json.dumps(d)


# Within one instant, show causes before effects: event, condition, command or timer, case, then messages.
RANK = {"event_applied": 0, "event_duplicate": 0, "event_stale": 0, "event_ignored": 0, "replay_skipped": 0,
        "condition_changed": 1, "repeat": 1, "command": 2, "timer_fired": 2, "case_opened": 3, "case_reopened": 3,
        "case_state": 4, "case_assigned": 4, "timer_scheduled": 5, "timer_cancelled": 5}


def rows_for(conn, case):
    """A case's history is its own rows plus case-less rows (duplicates, stale, ignored) for the same machine
    that fall inside the case's lifetime. Another case on the same machine never lends its events."""
    start = conn.execute("SELECT min(at) AS a FROM trail WHERE case_id=%s", (case["case_id"],)).fetchone()["a"]
    end = case["closed_at"]
    rows = conn.execute(
        "SELECT * FROM trail WHERE case_id=%s OR (case_id IS NULL AND machine_id=%s AND at >= %s AND (%s::timestamptz IS NULL OR at < %s))"
        " ORDER BY seq", (case["case_id"], case["machine_id"], start, end, end)).fetchall()
    return sorted(rows, key=lambda r: (r["at"], RANK.get(r["kind"], 6), r["seq"]))


def render_rows(rows, fleet):
    out, i = [], 0
    while i < len(rows):
        r = rows[i]
        if r["kind"] == "repeat":
            j = i
            while j + 1 < len(rows) and rows[j + 1]["kind"] == "repeat":
                j += 1
            n = j - i + 1
            first, last = common.tstr(rows[i]["at"], fleet), common.tstr(rows[j]["at"], fleet)
            out.append(f"<tr><td class=t>{first}–{last}</td><td class=k>Repeat</td><td class=d>The fault was reported again {n} time(s). Counted; nothing sent.</td></tr>")
            i = j + 1
            continue
        cls = CLASS.get(r["kind"], "")
        d = describe(r, fleet) if r["kind"] == "delivery_accepted" else html.escape(describe(r, fleet))
        out.append(f"<tr class='{cls}'><td class=t>{common.tstr(r['at'], fleet)}</td><td class=k>{LABEL.get(r['kind'], r['kind'])}</td><td class=d>{d}</td></tr>")
        i += 1
    return "\n".join(out)


def write(path):
    conn = common.connect()
    fleet = common.load_fleet()
    run = conn.execute("SELECT * FROM run").fetchone()
    cases = conn.execute("SELECT * FROM cases ORDER BY case_id").fetchall()
    parts = [f"<!doctype html><meta charset=utf-8><title>Case trail {html.escape(run['scenario'])}</title><style>{CSS}</style>",
             f"<h1>Case trail · {html.escape(run['scenario'])}</h1>",
             f"<div class=meta>Run {run['run_id']} · site time (Central) · virtual clock now {common.tstr(run['clock_now'], fleet)} · read-only, generated from the run's ledger. Invented machines and people.</div>"]
    for c in cases:
        parts.append(f"<h2>Case {c['case_id']} · {c['machine_id']} · <span class=pill>{c['status']}</span></h2>")
        ack = f"acknowledged by {c['acknowledged_by']} at {common.tstr(c['acknowledged_at'], fleet)}" if c["acknowledged_by"] else "not acknowledged"
        flags = " · fleeting" if c["fleeting"] else ""
        flags += " · escalation exhausted" if c["exhausted"] else ""
        parts.append(f"<div class=meta>Candidate {c['candidate']} · {ack} · repeats {c['repeat_count']} · occurrence {c['occurrence']}{flags}</div>")
        parts.append("<table><tr><th>Time</th><th>What</th><th>Detail</th></tr>" + render_rows(rows_for(conn, c), fleet) + "</table>")
    wos = conn.execute("SELECT * FROM work_orders ORDER BY wo_id").fetchall()
    if wos:
        parts.append("<h2>Work orders</h2><table><tr><th>#</th><th>Machine</th><th>Reason</th><th>Status</th><th>Opened</th><th>Occurrences</th><th>Note</th></tr>")
        for w in wos:
            parts.append(f"<tr><td>{w['wo_id']}</td><td>{w['machine_id']}</td><td>{w['reason']}</td><td>{w['status']}</td>"
                         f"<td>{common.tstr(w['opened_at'], fleet)}</td><td>{w['occurrences']}</td><td>{html.escape(w['note'] or '')}</td></tr>")
        parts.append("</table>")
    msgs = conn.execute("SELECT * FROM provider.messages ORDER BY id").fetchall()
    parts.append("<h2>The provider's own ledger</h2><table><tr><th>#</th><th>To</th><th>Channel</th><th>Message</th><th>Duplicate</th></tr>")
    for m in msgs:
        parts.append(f"<tr><td>{m['id']}</td><td>{m['recipient']}</td><td>{m['channel']}</td><td>{html.escape(m['body'])}</td><td>{'yes' if m['duplicate'] else 'no'}</td></tr>")
    parts.append("</table><div class=foot>Everything on this page comes from the run's database trail and the provider's separate ledger.</div>")
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(parts), encoding="utf-8")
    return path
