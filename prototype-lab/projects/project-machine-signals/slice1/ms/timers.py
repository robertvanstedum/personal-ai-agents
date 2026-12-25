"""Timers on the virtual business clock. Every step is rechecked against the case before acting."""
from . import common
from .intents import (LIVE, create_intent, ensure_work_order, limit_reached, schedule)


def advance_to(conn, target):
    """Move the virtual clock to `target`, firing due timers in order. The clock never goes back."""
    fleet = common.load_fleet()
    while True:
        t = conn.execute("SELECT timer_id FROM timers WHERE status='pending' AND due_at <= %s"
                         " ORDER BY due_at, timer_id LIMIT 1", (target,)).fetchone()
        if not t:
            break
        fire(conn, t["timer_id"], fleet)
    with conn.transaction():
        common.set_clock(conn, max(common.get_clock(conn), target))


def fire(conn, timer_id, fleet):
    with conn.transaction():
        t = conn.execute("SELECT * FROM timers WHERE timer_id=%s FOR UPDATE", (timer_id,)).fetchone()
        if t["status"] != "pending":
            return
        now = max(common.get_clock(conn), t["due_at"])
        common.set_clock(conn, now)
        case = conn.execute("SELECT * FROM cases WHERE case_id=%s FOR UPDATE", (t["case_id"],)).fetchone()
        cond = conn.execute("SELECT status FROM conditions WHERE machine_id=%s AND controller=%s AND spn=%s AND fmi=%s",
                            (case["machine_id"], case["controller"], case["spn"], case["fmi"])).fetchone()
        active = cond is not None and cond["status"] == "Confirmed active"
        same = case["occurrence"] == t["occurrence"]
        site = fleet["sites"][case["site"]]
        policy = common.load_policy(conn)
        m, cid = case["machine_id"], case["case_id"]
        reason = None
        recheck = "case still unacknowledged and condition still active"
        if t["kind"] in ("step1", "step2"):
            step = 1 if t["kind"] == "step1" else 2
            waiting = same and active and case["status"] == "Unacknowledged" and case["escalation_level"] < step
            if not waiting:
                reason = f"recheck failed: case {case['status']}, condition {'active' if active else 'not active'}"
            else:
                to = site["alternate"] if step == 1 else site["duty_manager"]
                conn.execute("UPDATE cases SET escalation_level=%s, exhausted=%s, revision=revision+1 WHERE case_id=%s",
                             (step, step >= policy["max_escalation_steps"], cid))
                create_intent(conn, now, cid, t["occurrence"], "escalation", step, to,
                              facts={"decided_at": case["decided_at"]})
                common.trail(conn, now, "case_escalated", cid, m, step=step, to=to,
                             reason="no acknowledgement" + ("; escalation exhausted" if step >= policy["max_escalation_steps"] else ""))
                if step >= policy["max_escalation_steps"]:
                    limit_reached(conn, now, "max_escalation_steps", cid)
        elif t["kind"] == "close_check":
            recheck = "quiet interval over, no return"
            if not (same and case["status"] == "Returned to normal" and not active):
                reason = f"recheck failed: case {case['status']}"
            else:
                conn.execute("UPDATE cases SET status='Closed', closed_at=%s, revision=revision+1 WHERE case_id=%s",
                             (t["due_at"], cid))
                common.trail(conn, now, "case_state", cid, m, frm="Returned to normal", to="Closed",
                             reason="quiet interval over with no return: closed by itself")
        elif t["kind"] == "standing":
            recheck = "fault still active"
            if not (same and active and case["status"] in LIVE):
                reason = f"recheck failed: case {case['status']}, condition {'active' if active else 'not active'}"
            else:
                _, created = ensure_work_order(conn, now, case, "standing", 1)
                if not created:
                    common.trail(conn, now, "work_order_kept", cid, m, reason="a work order is already open for this fault")
        elif t["kind"] == "summary":
            recheck = "held alarms still unsummarised"
            # Requeue deferred clears with their original identity and facts.
            # They consume real slots and must never inflate a new-alarm count.
            clears = conn.execute(
                "UPDATE intents SET status='Pending' WHERE recipient=%s AND status='Held'"
                " AND purpose='cleared' AND NOT handed_off RETURNING intent_id, case_id",
                (t["recipient"],)).fetchall()
            for clear in clears:
                conn.execute("UPDATE outbox SET published=false, published_wall=NULL WHERE intent_id=%s",
                             (clear["intent_id"],))
                common.trail(conn, now, "clear_requeued", clear["case_id"], recipient=t["recipient"],
                             intent_id=str(clear["intent_id"]))
            held = conn.execute("SELECT intent_id FROM intents WHERE recipient=%s AND status='Held' AND NOT summarised"
                                " AND purpose IN ('initial','escalation','assigned')"
                                " ORDER BY seq", (t["recipient"],)).fetchall()
            if not held:
                reason = None if clears else "nothing held"
            else:
                first = conn.execute("SELECT case_id, occurrence FROM intents WHERE intent_id=%s", (held[0]["intent_id"],)).fetchone()
                n_prior = conn.execute("SELECT count(*) AS n FROM intents WHERE recipient=%s AND purpose='summary'",
                                       (t["recipient"],)).fetchone()["n"]
                create_intent(conn, now, first["case_id"], first["occurrence"], "summary", n_prior + 1, t["recipient"],
                              priority="routine", facts={"count": len(held), "site": case["site"]})
                # Coverage is recorded only when the notifier hands off the summary.
        if reason:
            conn.execute("UPDATE timers SET status='cancelled', note=%s WHERE timer_id=%s", (reason, timer_id))
            common.trail(conn, now, "timer_cancelled", cid, m, kind=t["kind"], reason=reason)
        else:
            conn.execute("UPDATE timers SET status='fired' WHERE timer_id=%s", (timer_id,))
            common.trail(conn, now, "timer_fired", cid, m, kind=t["kind"], recheck=recheck, due=t["due_at"])
