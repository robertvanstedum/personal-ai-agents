"""Commands from people: acknowledge, assign, complete a work order.

Each is logged. A command id belongs to exactly one request, by digest: the same request again returns its
earlier result and does nothing twice; anything different under the same id is refused and recorded.
"""
import hashlib
import json

from . import common
from .intents import SENT, TOLD, cancel_pending, create_intent

# What counts as an alert having been sent to the person: the provider has taken it.
CONFIRMED = ("Accepted", "Delivered")
NOT_YET = ("Pending", "In flight", "Held", "Uncertain")


def _digest(kind, case_id, actor, **extra):
    body = json.dumps({"kind": kind, "case": case_id, "actor": actor, **extra}, sort_keys=True, default=str)
    return hashlib.sha256(body.encode()).hexdigest()


def _log(conn, command_id, digest, case_id, kind, actor, result, reason, at):
    conn.execute("INSERT INTO actions (command_id, digest, case_id, kind, actor, result, reason, at)"
                 " VALUES (%s,%s,%s,%s,%s,%s,%s,%s)", (command_id, digest, case_id, kind, actor, result, reason, at))
    common.trail(conn, at, "command", case_id, None, kind=kind, actor=actor, result=result, reason=reason)


def _refuse(conn, command_id, digest, case_id, kind, actor, reason, at):
    _log(conn, command_id, digest, case_id, kind, actor, "refused", reason, at)
    return {"result": "refused", "reason": reason}


def _prior(conn, command_id, digest, case_id, kind, actor, at):
    """None for a new command; the earlier result for an exact replay; a recorded refusal for a different request."""
    r = conn.execute("SELECT * FROM actions WHERE command_id=%s ORDER BY action_id LIMIT 1", (command_id,)).fetchone()
    if not r:
        return None
    if r["digest"] == digest:
        common.trail(conn, at, "command_replayed", case_id, None, command_id=command_id, kind=kind, actor=actor)
        return {"result": r["result"], "reason": r["reason"], "replayed": True}
    why = "command id reused with a different request"
    common.trail(conn, at, "command_conflict", case_id, None, command_id=command_id, kind=kind, actor=actor)
    return _refuse(conn, command_id, digest, case_id, kind, actor, why, at)


def acknowledge(conn, command_id, case_id, actor, at=None):
    with conn.transaction():
        at = at or common.get_clock(conn)
        digest = _digest("acknowledge", case_id, actor)
        if (p := _prior(conn, command_id, digest, case_id, "acknowledge", actor, at)):
            return p
        case = conn.execute("SELECT * FROM cases WHERE case_id=%s FOR UPDATE", (case_id,)).fetchone()
        if not case:
            return _refuse(conn, command_id, digest, case_id, "acknowledge", actor, "no such case", at)
        if case["status"] != "Unacknowledged":
            return _refuse(conn, command_id, digest, case_id, "acknowledge", actor,
                           f"case is {case['status']}, not waiting for acknowledgement", at)
        rows = conn.execute(
            "SELECT status FROM intents WHERE case_id=%s AND occurrence=%s AND recipient=%s"
            " AND purpose IN ('initial','escalation','assigned') AND status <> 'Cancelled'",
            (case_id, case["occurrence"], actor)).fetchall()
        states = {r["status"] for r in rows}
        if not states:
            return _refuse(conn, command_id, digest, case_id, "acknowledge", actor, "not asked about this case", at)
        if not states & set(CONFIRMED):
            return _refuse(conn, command_id, digest, case_id, "acknowledge", actor, "alert not yet confirmed as sent", at)
        conn.execute("UPDATE cases SET status='Acknowledged', acknowledged_by=%s, acknowledged_at=%s, exhausted=false,"
                     " revision=revision+1 WHERE case_id=%s", (actor, at, case_id))
        # The standing-alarm timer stays: a fault that never clears still reaches maintenance.
        cancel_pending(conn, at, case_id, "case acknowledged", timer_kinds=("step1", "step2"))
        common.trail(conn, at, "case_state", case_id, case["machine_id"], frm="Unacknowledged", to="Acknowledged",
                     reason=f"acknowledged by {actor}")
        _log(conn, command_id, digest, case_id, "acknowledge", actor, "done", None, at)
        return {"result": "done"}


def assign(conn, command_id, case_id, to, by, at=None):
    with conn.transaction():
        at = at or common.get_clock(conn)
        digest = _digest("assign", case_id, by, to=to)
        if (p := _prior(conn, command_id, digest, case_id, "assign", by, at)):
            return p
        case = conn.execute("SELECT * FROM cases WHERE case_id=%s FOR UPDATE", (case_id,)).fetchone()
        if not case:
            return _refuse(conn, command_id, digest, case_id, "assign", by, "no such case", at)
        fleet = common.load_fleet()
        if by != fleet["sites"][case["site"]]["duty_manager"]:
            return _refuse(conn, command_id, digest, case_id, "assign", by, "only the duty manager can assign", at)
        if not (case["status"] == "Unacknowledged" and case["exhausted"]):
            return _refuse(conn, command_id, digest, case_id, "assign", by,
                           f"case is {case['status']}, escalation is not exhausted", at)
        conn.execute("UPDATE cases SET candidate=%s, revision=revision+1 WHERE case_id=%s", (to, case_id))
        create_intent(conn, at, case_id, case["occurrence"], "assigned", 0, to, facts={"by": by})
        common.trail(conn, at, "case_assigned", case_id, case["machine_id"], candidate=to, by=by)
        _log(conn, command_id, digest, case_id, "assign", by, "done", None, at)
        return {"result": "done"}


def complete_work_order(conn, command_id, wo_id, actor, note, at=None):
    with conn.transaction():
        at = at or common.get_clock(conn)
        wo = conn.execute("SELECT * FROM work_orders WHERE wo_id=%s FOR UPDATE", (wo_id,)).fetchone()
        case_id = wo["case_id"] if wo else 0
        digest = _digest("complete_work_order", case_id, actor, work_order=wo_id, note=note)
        if (p := _prior(conn, command_id, digest, case_id, "complete_work_order", actor, at)):
            return p
        if not wo:
            return _refuse(conn, command_id, digest, case_id, "complete_work_order", actor, "no such work order", at)
        case = conn.execute("SELECT site FROM cases WHERE case_id=%s", (case_id,)).fetchone()
        if actor != common.load_fleet()["sites"][case["site"]]["planner"]:
            return _refuse(conn, command_id, digest, case_id, "complete_work_order", actor,
                           "only the maintenance planner can complete a work order", at)
        if wo["status"] != "Open":
            return _refuse(conn, command_id, digest, case_id, "complete_work_order", actor, "work order is already completed", at)
        conn.execute("UPDATE work_orders SET status='Completed', completed_by=%s, completed_at=%s, note=%s WHERE wo_id=%s",
                     (actor, at, note, wo_id))
        common.trail(conn, at, "work_order_completed", case_id, wo["machine_id"], work_order=wo_id, by=actor, note=note)
        _log(conn, command_id, digest, case_id, "complete_work_order", actor, "done", None, at)
        return {"result": "done"}
