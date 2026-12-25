"""Intent, outbox, timer, work-order and limit helpers shared by the evaluator, timers, notifier and commands."""
import json

from . import common

LIVE = ("Unacknowledged", "Acknowledged")
TOLD = ("Accepted", "Uncertain", "Delivered")     # the provider took it (or may have)
SENT = TOLD + ("In flight",)                      # a message that left, or is leaving, for the recipient


def create_intent(conn, now, case_id, occ, purpose, step, recipient, priority="critical", trigger_wall=None,
                  facts=None, combined=False):
    iid = common.intent_id(case_id, occ, purpose, step, recipient)
    row = conn.execute(
        "INSERT INTO intents (intent_id, case_id, occurrence, purpose, step, recipient, channel, priority,"
        " status, created_at, trigger_wall, facts, combined) VALUES (%s,%s,%s,%s,%s,%s,'text',%s,'Pending',%s,%s,%s,%s)"
        " ON CONFLICT (case_id, occurrence, purpose, step, recipient) DO NOTHING RETURNING intent_id",
        (iid, case_id, occ, purpose, step, recipient, priority, now, trigger_wall,
         json.dumps(facts or {}, default=str), combined)).fetchone()
    if row:
        conn.execute("INSERT INTO outbox (intent_id) VALUES (%s) ON CONFLICT DO NOTHING", (iid,))
        common.trail(conn, now, "intent_created", case_id, purpose=purpose, step=step, recipient=recipient,
                     intent_id=str(iid), combined=combined)
    return iid


def cancel_pending(conn, now, case_id, reason, timer_kinds=None):
    """Withdraw what has not left yet: intents that are Pending, Held, or claimed by the notifier but not yet handed to
    the provider. A message the provider may already have cannot be recalled and is left alone.
    timer_kinds limits which timers are cancelled (acknowledging keeps the standing-alarm timer). A summary timer
    and its outgoing message belong to the recipient, even after the timer fires.
    The notifier checks the remaining members at handoff."""
    rows = conn.execute(
        "SELECT intent_id, purpose, step, recipient, status FROM intents WHERE case_id=%s AND purpose <> 'summary' AND"
        " (status IN ('Pending','Held') OR (status='In flight' AND NOT handed_off)) FOR UPDATE", (case_id,)).fetchall()
    for r in rows:
        conn.execute("UPDATE intents SET status='Cancelled', cancel_reason=%s WHERE intent_id=%s", (reason, r["intent_id"]))
        # Withdrawn before it was published is "cancelled", never "published": a cancelled row went nowhere.
        conn.execute("UPDATE outbox SET cancelled = NOT published WHERE intent_id=%s", (r["intent_id"],))
        conn.execute("UPDATE attempts SET status='Cancelled', answer_wall=clock_timestamp() WHERE intent_id=%s AND status='In flight'",
                     (r["intent_id"],))
        common.trail(conn, now, "intent_cancelled", case_id, purpose=r["purpose"], step=r["step"],
                     recipient=r["recipient"], reason=reason, was=r["status"])
    sql = "UPDATE timers SET status='cancelled', note=%s WHERE case_id=%s AND status='pending' AND kind <> 'summary'"
    args = [reason, case_id]
    if timer_kinds:
        sql += " AND kind = ANY(%s)"
        args.append(list(timer_kinds))
    for t in conn.execute(sql + " RETURNING kind, due_at", args).fetchall():
        common.trail(conn, now, "timer_cancelled", case_id, kind=t["kind"], due=t["due_at"], reason=reason)


def schedule(conn, now, case, kind, due, recipient=None):
    row = conn.execute(
        "INSERT INTO timers (case_id, occurrence, revision, kind, due_at, recipient) VALUES (%s,%s,%s,%s,%s,%s)"
        " ON CONFLICT DO NOTHING RETURNING timer_id",
        (case["case_id"], case["occurrence"], case["revision"], kind, due, recipient)).fetchone()
    if row:
        common.trail(conn, now, "timer_scheduled", case["case_id"], case["machine_id"], kind=kind, due=due)
    return row


def limit_reached(conn, at, name, case_id=None, **detail):
    """Reaching a cap is never silent: it goes to the case history (and the ledger's `limits`)."""
    common.trail(conn, at, "limit_reached", case_id, None, limit=name, **detail)


def ensure_work_order(conn, now, case, reason, occurrences):
    """One work order per machine and fault while one is open; later occurrences are added to it."""
    wo = conn.execute(
        "SELECT * FROM work_orders WHERE machine_id=%s AND controller=%s AND spn=%s AND fmi=%s AND status='Open' FOR UPDATE",
        (case["machine_id"], case["controller"], case["spn"], case["fmi"])).fetchone()
    if wo:
        return wo["wo_id"], False
    row = conn.execute(
        "INSERT INTO work_orders (machine_id, controller, spn, fmi, case_id, reason, opened_at, occurrences)"
        " VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING wo_id",
        (case["machine_id"], case["controller"], case["spn"], case["fmi"], case["case_id"], reason, now, occurrences)).fetchone()
    common.trail(conn, now, "work_order_opened", case["case_id"], case["machine_id"], work_order=row["wo_id"],
                 reason=reason, occurrences=occurrences)
    return row["wo_id"], True


def add_occurrence_to_work_order(conn, now, case):
    wo = conn.execute(
        "UPDATE work_orders SET occurrences=occurrences+1 WHERE machine_id=%s AND controller=%s AND spn=%s AND fmi=%s"
        " AND status='Open' RETURNING wo_id, occurrences",
        (case["machine_id"], case["controller"], case["spn"], case["fmi"])).fetchone()
    if wo:
        common.trail(conn, now, "work_order_updated", case["case_id"], case["machine_id"], work_order=wo["wo_id"],
                     occurrences=wo["occurrences"])
    return wo
