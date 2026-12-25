"""Writes every scenario script and its EXPECTED ledger, from the stories in packet v0.4.

Rules for this file:
  * It never imports the application code. Every expected row is stated here as plain data,
    worked out by hand from the stories (docs: fault-to-notification-v0.4/03_USER_STORIES.md,
    08_TEST_PLAN_AND_UAT.md, CR-01) and the policy values of the REALISTIC profile.
  * It is run, and its output committed, BEFORE the code that must satisfy it is written.
  * The builder wrote it. CR-01 asks for independent expected results for S14 to S18; where an
    independent party supplies them they replace the matching entries here.

Usage:  python3 slice1/tools/gen_expected.py      (from the project folder)
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCEN, EXP = ROOT / "scenarios", ROOT / "expected"

SITE = "North Pit"
LABEL = "coolant fault"          # fault 110/0, critical
FAULT = "110/0"


# ---- message texts (plain strings, as the supervisor would read them) -------------------
def initial(m, cid, t):
    return f"{m}, {SITE} · Critical {LABEL} confirmed {t}. Contact the operator under site procedure. Acknowledge case {cid}."

def esc1(m, cid, since):
    return f"{m} · Case {cid} has not been acknowledged since {since}. Acknowledge it. Escalation step 1."

def esc2(m, cid, since):
    return (f"{m} · Case {cid} has not been acknowledged since {since}. Acknowledge or assign. "
            f"Escalation step 2: escalation exhausted.")

def assigned(m, cid, by):
    return f"{m} · Case {cid} is assigned to you by {by}. Acknowledge it."

def cleared(m, t):
    return f"{m} · Coolant fault no longer reported as of {t}. Nothing further needed."

def combined(m, cid, cl, rt):
    return f"{m}, {SITE} · Coolant fault cleared {cl} and returned {rt}. Active now. Acknowledge case {cid}."

def summary(n):
    return f"{SITE} · {n} more alarm{'s' if n != 1 else ''}, see the list."


# ---- ledger row builders -------------------------------------------------------------------
def ev(applied=0, repeat=0, stale=0, duplicate=0, replay_skipped=0, **more):
    return {"applied": applied, "repeat": repeat, "stale": stale, "duplicate": duplicate,
            "replay_skipped": replay_skipped, **more}

def cond(machine="M-17", status="Confirmed active", fault=FAULT):
    return {"machine": machine, "controller": "engine", "fault": fault, "status": status}

def case(n, machine="M-17", status="Unacknowledged", candidate="Dana", by=None, ack=None, exhausted=False,
         fleeting=False, repeats=0, occ=1, decided="14:02", cleared=None, closed=None, events=(1, "E-0001", "E-0001")):
    cnt, first, last = events
    return {"case": n, "machine": machine, "controller": "engine", "fault": FAULT, "status": status,
            "candidate": candidate, "acknowledged_by": by, "acknowledged": ack, "exhausted": exhausted,
            "fleeting": fleeting, "repeats": repeats, "occ": occ, "decided": decided, "cleared": cleared,
            "closed": closed, "events": {"count": cnt, "first": first, "last": last}}

def intent(n, purpose, recipient, status="Accepted", occ=1, step=0, combined=False, outbox="published"):
    """outbox: published (the broker confirmed it) | cancelled (withdrawn before it was ever published) | unpublished."""
    return {"case": n, "occ": occ, "purpose": purpose, "step": step, "recipient": recipient, "status": status,
            "combined": combined, "outbox": outbox}

def timer(n, kind, due, status, occ=1):
    return {"case": n, "occ": occ, "kind": kind, "due": due, "status": status}

def act(n, kind, actor, result, at, reason=None):
    return {"case": n, "kind": kind, "actor": actor, "result": result, "at": at, "reason": reason}

def msg(recipient, body):
    return {"recipient": recipient, "channel": "text", "body": body, "duplicate": False}

def wo(i, case_n, reason, opened, occurrences, status="Open", by=None, completed=None, note=None, machine="M-17"):
    return {"id": i, "machine": machine, "fault": FAULT, "title": f"Inspect {machine}, {LABEL}", "reason": reason,
            "status": status, "opened": opened, "case": case_n, "occurrences": occurrences,
            "completed_by": by, "completed": completed, "note": note}

def limit(name, case_n, at):
    return {"limit": name, "case": case_n, "at": at}

def standard_timers(n, s1, s2, st, s1s, s2s, sts, occ=1):
    return [timer(n, "step1", s1, s1s, occ), timer(n, "step2", s2, s2s, occ), timer(n, "standing", st, sts, occ)]

def ledger(name, clock, events, conditions, cases, intents, timers, actions, provider,
           work_orders=(), limits=(), rejected=0):
    return {"scenario": name, "clock": clock, "events": events, "conditions": conditions, "cases": cases,
            "intents": intents, "timers": timers, "actions": actions, "provider": provider,
            "work_orders": list(work_orders), "limits": list(limits), "rejected": rejected}


# ---- steps ----------------------------------------------------------------------------------
def emit(at, faults=((110, 0),), machine="M-17", **kw):
    return {"do": "emit", "at": at, "machine": machine, "faults": [list(f) for f in faults], "complete": True, **kw}

def clear(at, machine="M-17", **kw):
    return emit(at, faults=(), machine=machine, **kw)

def ack(case_n, who, at, **kw):
    return {"do": "acknowledge", "case": case_n, "as": who, "at": at, **kw}

SCENARIOS = {}      # name -> (title, stories, steps, extra, ledger)

def add(name, title, stories, steps, led, **extra):
    SCENARIOS[name] = (title, stories, steps, extra, led)


# ================= existing scenarios, in v0.4 words =========================================
add("s1_overheat", "Supervisor is told once when a machine overheats", ["S1"], [emit("14:02")],
    ledger("s1_overheat", "14:02", ev(applied=1), [cond()], [case(41)],
           [intent(41, "initial", "Dana")],
           standard_timers(41, "14:07", "14:17", "14:32", "pending", "pending", "pending"),
           [], [msg("Dana", initial("M-17", 41, "14:02"))]))

add("s5_duplicate", "The same event twice gives one case and one message", ["S5"],
    [emit("14:02", event_id="E-1", seq=101), {"do": "resend", "event_id": "E-1"}, {"do": "restart_evaluator"},
     {"do": "resend", "event_id": "E-1", "evaluator": "no_commit"}, {"do": "restart_evaluator"},
     {"do": "resend", "event_id": "E-1"}],
    ledger("s5_duplicate", "14:02", ev(applied=1, duplicate=3, replay_skipped=1), [cond()],
           [case(41, events=(1, "E-1", "E-1"))], [intent(41, "initial", "Dana")],
           standard_timers(41, "14:07", "14:17", "14:32", "pending", "pending", "pending"),
           [], [msg("Dana", initial("M-17", 41, "14:02"))]))

add("s3_repeats", "A repeating fault does not flood the supervisor", ["S3"],
    [emit("14:02"), ack(41, "Dana", "14:03"), emit("14:03", repeat=300, every="2s")],
    ledger("s3_repeats", "14:13", ev(applied=1, repeat=300), [cond()],
           [case(41, status="Acknowledged", by="Dana", ack="14:03", repeats=300, events=(301, "E-0001", "E-0301"))],
           [intent(41, "initial", "Dana")],
           standard_timers(41, "14:07", "14:17", "14:32", "cancelled", "cancelled", "pending"),
           [act(41, "acknowledge", "Dana", "done", "14:03")], [msg("Dana", initial("M-17", 41, "14:02"))]))

add("s9_acknowledge", "Supervisor acknowledges the alarm", ["S9"],
    [emit("14:02"), ack(41, "Dana", "14:04"), {"do": "advance", "to": "14:30"}],
    ledger("s9_acknowledge", "14:30", ev(applied=1), [cond()],
           [case(41, status="Acknowledged", by="Dana", ack="14:04")], [intent(41, "initial", "Dana")],
           standard_timers(41, "14:07", "14:17", "14:32", "cancelled", "cancelled", "pending"),
           [act(41, "acknowledge", "Dana", "done", "14:04")], [msg("Dana", initial("M-17", 41, "14:02"))]))

add("s9_early_ack_refused", "The alternate cannot acknowledge before being asked", ["S9"],
    [emit("14:02"), ack(41, "Lee", "14:03"), ack(41, "Dana", "14:04")],
    ledger("s9_early_ack_refused", "14:04", ev(applied=1), [cond()],
           [case(41, status="Acknowledged", by="Dana", ack="14:04")], [intent(41, "initial", "Dana")],
           standard_timers(41, "14:07", "14:17", "14:32", "cancelled", "cancelled", "pending"),
           [act(41, "acknowledge", "Lee", "refused", "14:03", "not asked about this case"),
            act(41, "acknowledge", "Dana", "done", "14:04")],
           [msg("Dana", initial("M-17", 41, "14:02"))]))

add("s9_escalate", "Nobody acknowledges and the case escalates", ["S9"],
    [emit("14:02"), {"do": "advance", "by": "5m"}, {"do": "advance", "by": "10m"}],
    ledger("s9_escalate", "14:17", ev(applied=1), [cond()], [case(41, exhausted=True)],
           [intent(41, "initial", "Dana"), intent(41, "escalation", "Lee", step=1), intent(41, "escalation", "Ruiz", step=2)],
           standard_timers(41, "14:07", "14:17", "14:32", "fired", "fired", "pending"),
           [], [msg("Dana", initial("M-17", 41, "14:02")), msg("Lee", esc1("M-17", 41, "14:02")),
                msg("Ruiz", esc2("M-17", 41, "14:02"))],
           limits=[limit("max_escalation_steps", 41, "14:17")]))

add("s9_assign", "The duty manager assigns an exhausted case and it is acknowledged", ["S9"],
    [emit("14:02"), {"do": "advance", "by": "15m"},
     {"do": "assign", "case": 41, "to": "Lee", "by": "Ruiz", "at": "14:20"}, ack(41, "Lee", "14:21")],
    ledger("s9_assign", "14:21", ev(applied=1), [cond()],
           [case(41, status="Acknowledged", candidate="Lee", by="Lee", ack="14:21")],
           [intent(41, "initial", "Dana"), intent(41, "escalation", "Lee", step=1), intent(41, "escalation", "Ruiz", step=2),
            intent(41, "assigned", "Lee")],
           standard_timers(41, "14:07", "14:17", "14:32", "fired", "fired", "pending"),
           [act(41, "assign", "Ruiz", "done", "14:20"), act(41, "acknowledge", "Lee", "done", "14:21")],
           [msg("Dana", initial("M-17", 41, "14:02")), msg("Lee", esc1("M-17", 41, "14:02")),
            msg("Ruiz", esc2("M-17", 41, "14:02")), msg("Lee", assigned("M-17", 41, "Ruiz"))],
           limits=[limit("max_escalation_steps", 41, "14:17")]))

add("s9_closes_by_itself", "No outcome or review: the case closes itself ten minutes after the clear", ["S2", "S9"],
    [emit("14:02"), ack(41, "Dana", "14:04"), clear("14:25"), {"do": "advance", "to": "14:36"}],
    ledger("s9_closes_by_itself", "14:36", ev(applied=2), [cond(status="Cleared")],
           [case(41, status="Closed", by="Dana", ack="14:04", cleared="14:25", closed="14:35", events=(2, "E-0001", "E-0002"))],
           [intent(41, "initial", "Dana"), intent(41, "cleared", "Dana")],
           standard_timers(41, "14:07", "14:17", "14:32", "cancelled", "cancelled", "cancelled")
           + [timer(41, "close_check", "14:35", "fired")],
           [act(41, "acknowledge", "Dana", "done", "14:04")],
           [msg("Dana", initial("M-17", 41, "14:02")), msg("Dana", cleared("M-17", "14:25"))]))

add("s2_clear_before_send", "A clear arrives before the first message is sent", ["S2"],
    [emit("14:02", dispatch="hold"), clear("14:03", dispatch="hold"), {"do": "release_dispatch"}],
    ledger("s2_clear_before_send", "14:03", ev(applied=2), [cond(status="Cleared")],
           [case(41, status="Returned to normal", fleeting=True, cleared="14:03", events=(2, "E-0001", "E-0002"))],
           [intent(41, "initial", "Dana", status="Cancelled", outbox="cancelled")],
           standard_timers(41, "14:07", "14:17", "14:32", "cancelled", "cancelled", "cancelled")
           + [timer(41, "close_check", "14:13", "pending")],
           [], []))

add("s2_clear_before_step", "A clear arrives before a queued escalation step", ["S2"],
    [emit("14:02"), clear("14:04"), {"do": "advance", "to": "14:30"}],
    ledger("s2_clear_before_step", "14:30", ev(applied=2), [cond(status="Cleared")],
           [case(41, status="Closed", fleeting=True, cleared="14:04", closed="14:14", events=(2, "E-0001", "E-0002"))],
           [intent(41, "initial", "Dana"), intent(41, "cleared", "Dana")],
           standard_timers(41, "14:07", "14:17", "14:32", "cancelled", "cancelled", "cancelled")
           + [timer(41, "close_check", "14:14", "fired")],
           [], [msg("Dana", initial("M-17", 41, "14:02")), msg("Dana", cleared("M-17", "14:04"))]))

add("s2_cleared", "The cleared notice goes to those who were told, not to Ruiz", ["S2"],
    [emit("14:02"), {"do": "advance", "to": "14:07"}, clear("14:10"), {"do": "advance", "to": "14:20"}],
    ledger("s2_cleared", "14:20", ev(applied=2), [cond(status="Cleared")],
           [case(41, status="Closed", fleeting=True, cleared="14:10", closed="14:20", events=(2, "E-0001", "E-0002"))],
           [intent(41, "initial", "Dana"), intent(41, "escalation", "Lee", step=1),
            intent(41, "cleared", "Dana"), intent(41, "cleared", "Lee")],
           [timer(41, "step1", "14:07", "fired"), timer(41, "step2", "14:17", "cancelled"),
            timer(41, "standing", "14:32", "cancelled"), timer(41, "close_check", "14:20", "fired")],
           [], [msg("Dana", initial("M-17", 41, "14:02")), msg("Lee", esc1("M-17", 41, "14:02")),
                msg("Dana", cleared("M-17", "14:10")), msg("Lee", cleared("M-17", "14:10"))]))

add("s2_recurrence", "The fault returns inside the quiet interval and reopens the same case", ["S2", "S17"],
    [emit("14:02"), clear("14:04"), emit("14:08")],
    ledger("s2_recurrence", "14:08", ev(applied=3), [cond()],
           [case(41, occ=2, decided="14:08", events=(3, "E-0001", "E-0003"))],
           [intent(41, "initial", "Dana"), intent(41, "cleared", "Dana"), intent(41, "initial", "Dana", occ=2)],
           standard_timers(41, "14:07", "14:17", "14:32", "cancelled", "cancelled", "cancelled")
           + [timer(41, "close_check", "14:14", "cancelled")]
           + standard_timers(41, "14:13", "14:23", "14:38", "pending", "pending", "pending", occ=2),
           [], [msg("Dana", initial("M-17", 41, "14:02")), msg("Dana", cleared("M-17", "14:04")),
                msg("Dana", initial("M-17", 41, "14:08"))]))

add("s12_full_trail", "Full story for the case trail: escalate, acknowledge, clear, close", ["S12"],
    [emit("14:02"), {"do": "advance", "to": "14:07"}, ack(41, "Lee", "14:08"), clear("14:20"),
     {"do": "advance", "to": "14:31"}],
    ledger("s12_full_trail", "14:31", ev(applied=2), [cond(status="Cleared")],
           [case(41, status="Closed", by="Lee", ack="14:08", cleared="14:20", closed="14:30", events=(2, "E-0001", "E-0002"))],
           [intent(41, "initial", "Dana"), intent(41, "escalation", "Lee", step=1),
            intent(41, "cleared", "Dana"), intent(41, "cleared", "Lee")],
           [timer(41, "step1", "14:07", "fired"), timer(41, "step2", "14:17", "cancelled"),
            timer(41, "standing", "14:32", "cancelled"), timer(41, "close_check", "14:30", "fired")],
           [act(41, "acknowledge", "Lee", "done", "14:08")],
           [msg("Dana", initial("M-17", 41, "14:02")), msg("Lee", esc1("M-17", 41, "14:02")),
            msg("Dana", cleared("M-17", "14:20")), msg("Lee", cleared("M-17", "14:20"))]))


# ================= new: the eight findings and CR-01 =========================================
# Finding 1 · acknowledge only after the alert is confirmed sent
add("s9_ack_before_send_refused", "Acknowledgement is refused until the alert is confirmed as sent", ["S9"],
    [{"do": "hold_before_call"}, emit("14:02"), ack(41, "Dana", "14:03"), {"do": "release_sends"}, ack(41, "Dana", "14:04")],
    ledger("s9_ack_before_send_refused", "14:04", ev(applied=1), [cond()],
           [case(41, status="Acknowledged", by="Dana", ack="14:04")], [intent(41, "initial", "Dana")],
           standard_timers(41, "14:07", "14:17", "14:32", "cancelled", "cancelled", "pending"),
           [act(41, "acknowledge", "Dana", "refused", "14:03", "alert not yet confirmed as sent"),
            act(41, "acknowledge", "Dana", "done", "14:04")],
           [msg("Dana", initial("M-17", 41, "14:02"))]))

# Finding 2 · a command id belongs to one exact request
add("s9_command_id_reuse", "A reused command id with a different request is refused", ["S9"],
    [emit("14:02"), {"do": "advance", "to": "14:07"}, ack(41, "Dana", "14:08", command_id="C-100"),
     ack(41, "Lee", "14:09", command_id="C-100"), ack(41, "Dana", "14:10", command_id="C-100")],
    ledger("s9_command_id_reuse", "14:10", ev(applied=1), [cond()],
           [case(41, status="Acknowledged", by="Dana", ack="14:08")],
           [intent(41, "initial", "Dana"), intent(41, "escalation", "Lee", step=1)],
           [timer(41, "step1", "14:07", "fired"), timer(41, "step2", "14:17", "cancelled"),
            timer(41, "standing", "14:32", "pending")],
           [act(41, "acknowledge", "Dana", "done", "14:08"),
            act(41, "acknowledge", "Lee", "refused", "14:09", "command id reused with a different request")],
           [msg("Dana", initial("M-17", 41, "14:02")), msg("Lee", esc1("M-17", 41, "14:02"))]))

# Finding 3 · a clear while the original is in flight still gets its cleared notice
add("s2_clear_during_send", "A clear arrives while the alert is with the provider", ["S2"],
    [{"do": "hold_response"}, emit("14:02"), clear("14:04"), {"do": "release_sends"}],
    ledger("s2_clear_during_send", "14:04", ev(applied=2), [cond(status="Cleared")],
           [case(41, status="Returned to normal", fleeting=True, cleared="14:04", events=(2, "E-0001", "E-0002"))],
           [intent(41, "initial", "Dana"), intent(41, "cleared", "Dana")],
           standard_timers(41, "14:07", "14:17", "14:32", "cancelled", "cancelled", "cancelled")
           + [timer(41, "close_check", "14:14", "pending")],
           [], [msg("Dana", initial("M-17", 41, "14:02")), msg("Dana", cleared("M-17", "14:04"))]))

# Finding 4 · cleared and returned is one message, and it is the alert for the new occurrence
add("s17_cleared_and_returned", "Cleared and returned gives one message", ["S17"],
    [emit("14:02"), ack(41, "Dana", "14:05"), clear("14:20", dispatch="hold"), emit("14:23", dispatch="hold"),
     {"do": "release_dispatch"}],
    ledger("s17_cleared_and_returned", "14:23", ev(applied=3), [cond()],
           [case(41, occ=2, decided="14:23", events=(3, "E-0001", "E-0003"))],
           [intent(41, "initial", "Dana"), intent(41, "cleared", "Dana", status="Cancelled", outbox="cancelled"),
            intent(41, "initial", "Dana", occ=2, combined=True)],
           standard_timers(41, "14:07", "14:17", "14:32", "cancelled", "cancelled", "cancelled")
           + [timer(41, "close_check", "14:30", "cancelled")]
           + standard_timers(41, "14:28", "14:38", "14:53", "pending", "pending", "pending", occ=2),
           [act(41, "acknowledge", "Dana", "done", "14:05")],
           [msg("Dana", initial("M-17", 41, "14:02")), msg("Dana", combined("M-17", 41, "14:20", "14:23"))]))

# Finding 6 · a return at exactly the quiet interval is a new case with its own history
add("s17_return_at_boundary", "A return at exactly ten minutes is a new case", ["S17"],
    [emit("14:02"), ack(41, "Dana", "14:04"), clear("14:20"), emit("14:30")],
    ledger("s17_return_at_boundary", "14:30", ev(applied=3), [cond()],
           [case(41, status="Closed", by="Dana", ack="14:04", cleared="14:20", closed="14:30", events=(2, "E-0001", "E-0002")),
            case(42, decided="14:30", events=(1, "E-0003", "E-0003"))],
           [intent(41, "initial", "Dana"), intent(41, "cleared", "Dana"), intent(42, "initial", "Dana")],
           standard_timers(41, "14:07", "14:17", "14:32", "cancelled", "cancelled", "cancelled")
           + [timer(41, "close_check", "14:30", "fired")]
           + standard_timers(42, "14:35", "14:45", "15:00", "pending", "pending", "pending"),
           [act(41, "acknowledge", "Dana", "done", "14:04")],
           [msg("Dana", initial("M-17", 41, "14:02")), msg("Dana", cleared("M-17", "14:20")),
            msg("Dana", initial("M-17", 42, "14:30"))]))

# Finding 7 · invalid evidence is rejected before it reaches Kafka and cannot clear a live fault
add("s7_invalid_evidence", "Invalid evidence is rejected and cannot clear a live fault", ["S7"],
    [emit("14:02"),
     {"do": "emit_invalid", "at": "14:03", "machine": "M-17", "set": {"complete": "false"}},
     {"do": "emit_invalid", "at": "14:03", "machine": "M-17", "set": {"complete": None}},
     {"do": "emit_invalid", "at": "14:04", "machine": "M-17", "remove": ["complete"]},
     {"do": "emit_invalid", "at": "14:04", "machine": "M-17", "set": {"faults": [{"code": "110", "failure_mode": "0"}]}},
     {"do": "emit", "at": "14:05", "machine": "M-17", "faults": [], "complete": False}],
    ledger("s7_invalid_evidence", "14:05", ev(applied=1, ignored=1), [cond()], [case(41)],
           [intent(41, "initial", "Dana")],
           standard_timers(41, "14:07", "14:17", "14:32", "pending", "pending", "pending"),
           [], [msg("Dana", initial("M-17", 41, "14:02"))], rejected=4))

# Finding 8 · an outbox row is published only after the broker confirms it
add("s8_relay_unconfirmed", "A publication without broker confirmation is not recorded as published", ["S1"],
    [{"do": "relay_fault", "mode": "no_callback"}, emit("14:02"), {"do": "relay_fault", "mode": "none"},
     {"do": "release_dispatch"}],
    ledger("s8_relay_unconfirmed", "14:02", ev(applied=1), [cond()], [case(41)],
           [intent(41, "initial", "Dana")],
           standard_timers(41, "14:07", "14:17", "14:32", "pending", "pending", "pending"),
           [], [msg("Dana", initial("M-17", 41, "14:02"))]))

# S14 · a fleeting alarm
add("s14_fleeting", "A fleeting alarm closes itself", ["S14"],
    [emit("14:02"), clear("14:06"), {"do": "advance", "to": "14:17"}],
    ledger("s14_fleeting", "14:17", ev(applied=2), [cond(status="Cleared")],
           [case(41, status="Closed", fleeting=True, cleared="14:06", closed="14:16", events=(2, "E-0001", "E-0002"))],
           [intent(41, "initial", "Dana"), intent(41, "cleared", "Dana")],
           standard_timers(41, "14:07", "14:17", "14:32", "cancelled", "cancelled", "cancelled")
           + [timer(41, "close_check", "14:16", "fired")],
           [], [msg("Dana", initial("M-17", 41, "14:02")), msg("Dana", cleared("M-17", "14:06"))]))

# S15 · chattering, then the work order is the only human record
cases15 = [
    case(41, status="Closed", fleeting=True, decided="14:02", cleared="14:06", closed="14:16", events=(2, "E-0001", "E-0002")),
    case(42, status="Closed", fleeting=True, decided="16:40", cleared="16:44", closed="16:54", events=(2, "E-0003", "E-0004")),
    case(43, status="Closed", fleeting=True, decided="19:15", cleared="19:19", closed="19:29", events=(2, "E-0005", "E-0006")),
    case(44, status="Acknowledged", by="Dana", ack="21:02", decided="21:00", events=(1, "E-0007", "E-0007")),
]
add("s15_chattering", "A chattering alarm raises one work order, completed with a note", ["S15"],
    [emit("14:02"), clear("14:06"), emit("16:40"), clear("16:44"), emit("19:15"), clear("19:19"), emit("21:00"),
     ack(44, "Dana", "21:02"),
     {"do": "complete_work_order", "work_order": 1, "as": "Nolan", "note": "thermostat replaced", "at": "21:10"}],
    ledger("s15_chattering", "21:10", ev(applied=7), [cond()], cases15,
           [intent(41, "initial", "Dana"), intent(41, "cleared", "Dana"), intent(42, "initial", "Dana"),
            intent(42, "cleared", "Dana"), intent(43, "initial", "Dana"), intent(43, "cleared", "Dana"),
            intent(44, "initial", "Dana")],
           standard_timers(41, "14:07", "14:17", "14:32", "cancelled", "cancelled", "cancelled") + [timer(41, "close_check", "14:16", "fired")]
           + standard_timers(42, "16:45", "16:55", "17:10", "cancelled", "cancelled", "cancelled") + [timer(42, "close_check", "16:54", "fired")]
           + standard_timers(43, "19:20", "19:30", "19:45", "cancelled", "cancelled", "cancelled") + [timer(43, "close_check", "19:29", "fired")]
           + standard_timers(44, "21:05", "21:15", "21:30", "cancelled", "cancelled", "pending"),
           [act(44, "acknowledge", "Dana", "done", "21:02"), act(43, "complete_work_order", "Nolan", "done", "21:10")],
           [msg("Dana", initial("M-17", 41, "14:02")), msg("Dana", cleared("M-17", "14:06")),
            msg("Dana", initial("M-17", 42, "16:40")), msg("Dana", cleared("M-17", "16:44")),
            msg("Dana", initial("M-17", 43, "19:15")), msg("Dana", cleared("M-17", "19:19")),
            msg("Dana", initial("M-17", 44, "21:00"))],
           work_orders=[wo(1, 43, "chattering", "19:15", 4, status="Completed", by="Nolan", completed="21:10",
                           note="thermostat replaced")]))

# S16 · a standing alarm, with and without acknowledgement
add("s16_standing_acknowledged", "A standing alarm raises one work order, acknowledged", ["S16"],
    [emit("14:02"), ack(41, "Dana", "14:04"), {"do": "advance", "to": "14:33"}],
    ledger("s16_standing_acknowledged", "14:33", ev(applied=1), [cond()],
           [case(41, status="Acknowledged", by="Dana", ack="14:04")], [intent(41, "initial", "Dana")],
           standard_timers(41, "14:07", "14:17", "14:32", "cancelled", "cancelled", "fired"),
           [act(41, "acknowledge", "Dana", "done", "14:04")], [msg("Dana", initial("M-17", 41, "14:02"))],
           work_orders=[wo(1, 41, "standing", "14:32", 1)]))

add("s16_standing_unacknowledged", "A standing alarm raises one work order, not acknowledged", ["S16"],
    [emit("14:02"), {"do": "advance", "to": "14:33"}],
    ledger("s16_standing_unacknowledged", "14:33", ev(applied=1), [cond()], [case(41, exhausted=True)],
           [intent(41, "initial", "Dana"), intent(41, "escalation", "Lee", step=1), intent(41, "escalation", "Ruiz", step=2)],
           standard_timers(41, "14:07", "14:17", "14:32", "fired", "fired", "fired"),
           [], [msg("Dana", initial("M-17", 41, "14:02")), msg("Lee", esc1("M-17", 41, "14:02")),
                msg("Ruiz", esc2("M-17", 41, "14:02"))],
           work_orders=[wo(1, 41, "standing", "14:32", 1)],
           limits=[limit("max_escalation_steps", 41, "14:17")]))

# S18 · limits
machines7 = ["M-17", "M-22", "L-0001", "L-0002", "L-0003", "L-0004", "L-0005"]
cases18 = [case(41 + i, machine=m, events=(1, f"E-{i + 1:04d}", f"E-{i + 1:04d}")) for i, m in enumerate(machines7)]
for i in range(6):
    cases18[i].update(status="Acknowledged", acknowledged_by="Dana", acknowledged="14:03")
t18 = []
for i in range(7):
    n = 41 + i
    t18 += standard_timers(n, "14:07", "14:17", "14:32", "cancelled" if i < 6 else ("fired" if False else "pending"),
                           "cancelled" if i < 6 else "pending", "pending")
t18[18] = timer(47, "step1", "14:07", "fired")        # case 47 was never alerted, so it escalated
t18.append(timer(47, "summary", "14:12", "fired"))
add("s18_message_limit", "A recipient is not flooded: the seventh alarm is held and summarised", ["S18"],
    [emit("14:02", machine=m, faults=((110, 0),)) for m in machines7]
    + [ack(41 + i, "Dana", "14:03") for i in range(6)] + [{"do": "advance", "to": "14:12"}],
    ledger("s18_message_limit", "14:12", ev(applied=7),
           sorted([cond(machine=m) for m in machines7], key=lambda c: c["machine"]), cases18,
           [intent(41 + i, "initial", "Dana") for i in range(6)] + [intent(47, "initial", "Dana", status="Held"),
            intent(47, "escalation", "Lee", step=1), intent(47, "summary", "Dana", step=1)],
           t18,
           [act(41 + i, "acknowledge", "Dana", "done", "14:03") for i in range(6)],
           [msg("Dana", initial(machines7[i], 41 + i, "14:02")) for i in range(6)]
           + [msg("Lee", esc1("L-0005", 47, "14:02")), msg("Dana", summary(1))],
           limits=[limit("max_messages_per_recipient", 47, "14:02")]))

# S18 · a case stops alerting after five occurrences (message cap raised so only this limit is tested)
steps18o = []
t18o = []
ints18o = []
msgs18o = []
for k in range(1, 7):                                    # occurrence k starts at 14:0(2k)
    start = 2 * k                                        # minutes after 14:00
    steps18o.append(emit(f"14:{start:02d}"))
    if k < 6:
        steps18o.append(clear(f"14:{start + 1:02d}"))
for k in range(1, 6):
    s = 2 * k
    t18o += standard_timers(41, f"14:{s + 5:02d}", f"14:{s + 15:02d}", f"14:{s + 30:02d}", "cancelled", "cancelled", "cancelled", occ=k)
    t18o.append(timer(41, "close_check", f"14:{s + 1 + 10:02d}", "cancelled", occ=k))
    ints18o += [intent(41, "initial", "Dana", occ=k), intent(41, "cleared", "Dana", occ=k)]
    msgs18o += [msg("Dana", initial("M-17", 41, f"14:{s:02d}")), msg("Dana", cleared("M-17", f"14:{s + 1:02d}"))]
t18o.append(timer(41, "standing", "14:42", "pending", occ=6))
add("s18_occurrence_limit", "A case stops alerting after five occurrences; the work order carries it", ["S18"],
    steps18o,
    ledger("s18_occurrence_limit", "14:12", ev(applied=11), [cond()],
           [case(41, occ=6, decided="14:12", events=(11, "E-0001", "E-0011"))], ints18o, t18o, [], msgs18o,
           work_orders=[wo(1, 41, "chattering", "14:06", 6)],
           limits=[limit("max_occurrences_per_case", 41, "14:12")]),
    policy={"max_messages_per_recipient": 99})

add("s18_open_case_limit", "At the open-case cap new alarms are recorded and paging is held, but maintenance still hears of a standing fault", ["S18"],
    [emit("14:02"), emit("14:03", machine="M-22"), emit("14:04", machine="L-0001"),
     ack(41, "Dana", "14:05"), ack(42, "Dana", "14:05"), {"do": "advance", "to": "14:35"}],
    ledger("s18_open_case_limit", "14:35", ev(applied=3),
           [cond(machine="L-0001"), cond(machine="M-17"), cond(machine="M-22")],
           [case(41, status="Acknowledged", by="Dana", ack="14:05"),
            case(42, machine="M-22", status="Acknowledged", by="Dana", ack="14:05", decided="14:03", events=(1, "E-0002", "E-0002")),
            case(43, machine="L-0001", decided="14:04", events=(1, "E-0003", "E-0003"))],
           [intent(41, "initial", "Dana"), intent(42, "initial", "Dana")],
           standard_timers(41, "14:07", "14:17", "14:32", "cancelled", "cancelled", "fired")
           + standard_timers(42, "14:08", "14:18", "14:33", "cancelled", "cancelled", "fired")
           + [timer(43, "standing", "14:34", "fired")],
           [act(41, "acknowledge", "Dana", "done", "14:05"), act(42, "acknowledge", "Dana", "done", "14:05")],
           [msg("Dana", initial("M-17", 41, "14:02")), msg("Dana", initial("M-22", 42, "14:03"))],
           work_orders=[wo(1, 41, "standing", "14:32", 1), wo(2, 42, "standing", "14:33", 1, machine="M-22"),
                        wo(3, 43, "standing", "14:34", 1, machine="L-0001")],
           limits=[limit("max_open_cases", 43, "14:04")]),
    policy={"max_open_cases": 2})

add("s20_emulator_caps", "The emulator refuses to start above its fleet, rate and time caps", ["S18"],
    [{"do": "emulator", "fleet": 51, "rate": 5, "minutes": 5}, {"do": "emulator", "fleet": 10, "rate": 51, "minutes": 5},
     {"do": "emulator", "fleet": 10, "rate": 5, "minutes": 16}, {"do": "emulator", "fleet": 50, "rate": 50, "minutes": 15}],
    ledger("s20_emulator_caps", "14:00", ev(), [], [], [], [], [], [],
           limits=[limit("max_fleet_size", None, "14:00"), limit("max_event_rate", None, "14:00"),
                   limit("max_run_time", None, "14:00")]))


# ================= Step 6 retest: seven findings by Codex against 151690b27 =====================
# A clear that is claimed (attempt stored) but not yet handed to the provider can still be withdrawn when the fault
# returns: one combined message. Once the provider has it, nothing is promised: the clear goes out, then the new alert.
RET_TIMERS = (standard_timers(41, "14:07", "14:17", "14:32", "cancelled", "cancelled", "cancelled")
              + [timer(41, "close_check", "14:14", "cancelled")]
              + standard_timers(41, "14:11", "14:21", "14:36", "pending", "pending", "pending", occ=2))
RET_CASE = case(41, occ=2, decided="14:06", events=(3, "E-0001", "E-0003"))
add("s17_return_after_claim", "A clear claimed but not yet handed to the provider is withdrawn when the fault returns", ["S2", "S17"],
    [emit("14:02"), {"do": "hold_before_call"}, clear("14:04"), emit("14:06"), {"do": "release_sends"}],
    ledger("s17_return_after_claim", "14:06", ev(applied=3), [cond()], [RET_CASE],
           [intent(41, "initial", "Dana"), intent(41, "cleared", "Dana", status="Cancelled"),
            intent(41, "initial", "Dana", occ=2, combined=True)],
           RET_TIMERS, [],
           [msg("Dana", initial("M-17", 41, "14:02")), msg("Dana", combined("M-17", 41, "14:04", "14:06"))]))

add("s17_return_after_handoff", "A clear already handed to the provider goes out; the new alert follows on its own", ["S2", "S17"],
    [{"do": "hold_response"}, emit("14:02"), clear("14:04"), emit("14:06"), {"do": "release_sends"}],
    ledger("s17_return_after_handoff", "14:06", ev(applied=3), [cond()], [RET_CASE],
           [intent(41, "initial", "Dana"), intent(41, "cleared", "Dana"), intent(41, "initial", "Dana", occ=2)],
           RET_TIMERS, [],
           [msg("Dana", initial("M-17", 41, "14:02")), msg("Dana", cleared("M-17", "14:04")),
            msg("Dana", initial("M-17", 41, "14:06"))]))

# A summary timer belongs to the recipient, not to the case that happened to be held first.
m8 = ["M-17", "M-22", "L-0001", "L-0002", "L-0003", "L-0004", "L-0005", "L-0006"]
c8 = [case(41 + i, machine=m, events=(1, f"E-{i + 1:04d}", f"E-{i + 1:04d}")) for i, m in enumerate(m8)]
for i in range(6):
    c8[i].update(status="Acknowledged", acknowledged_by="Dana", acknowledged="14:03")
c8[6].update(status="Returned to normal", fleeting=True, cleared="14:04", events={"count": 2, "first": "E-0007", "last": "E-0009"})
t8 = []
for i in range(6):
    t8 += standard_timers(41 + i, "14:07", "14:17", "14:32", "cancelled", "cancelled", "pending")
t8 += standard_timers(47, "14:07", "14:17", "14:32", "cancelled", "cancelled", "cancelled") + [timer(47, "summary", "14:12", "fired")]
t8 += [timer(48, "step1", "14:07", "fired"), timer(48, "step2", "14:17", "pending"), timer(48, "standing", "14:32", "pending"),
       timer(47, "close_check", "14:14", "pending")]
add("s18_summary_survives_clear", "Clearing one held alarm does not lose the summary for the other", ["S18"],
    [emit("14:02", machine=m) for m in m8] + [ack(41 + i, "Dana", "14:03") for i in range(6)]
    + [clear("14:04", machine="L-0005"), {"do": "advance", "to": "14:12"}],
    ledger("s18_summary_survives_clear", "14:12", ev(applied=9),
           [cond(machine=m, status="Cleared" if m == "L-0005" else "Confirmed active") for m in sorted(m8)], c8,
           [intent(41 + i, "initial", "Dana") for i in range(6)]
           + [intent(47, "initial", "Dana", status="Cancelled"), intent(48, "initial", "Dana", status="Held"),
              intent(48, "escalation", "Lee", step=1), intent(48, "summary", "Dana", step=1)],
           t8, [act(41 + i, "acknowledge", "Dana", "done", "14:03") for i in range(6)],
           [msg("Dana", initial(m8[i], 41 + i, "14:02")) for i in range(6)]
           + [msg("Lee", esc1("L-0006", 48, "14:02")), msg("Dana", summary(1))],
           limits=[limit("max_messages_per_recipient", 47, "14:02"), limit("max_messages_per_recipient", 48, "14:02")]))

# A summary is a text too: it counts against the next send inside the window. Cap lowered to 3 to keep the story short.
mach5 = ["M-17", "M-22", "L-0001", "L-0002", "L-0003"]
c5 = [case(41, status="Acknowledged", by="Dana", ack="14:03"),
      case(42, machine="M-22", status="Acknowledged", by="Dana", ack="14:10", decided="14:09", events=(1, "E-0002", "E-0002")),
      case(43, machine="L-0001", status="Acknowledged", by="Dana", ack="14:10", decided="14:09", events=(1, "E-0003", "E-0003")),
      case(44, machine="L-0002", decided="14:10", events=(1, "E-0004", "E-0004")),
      case(45, machine="L-0003", decided="14:13", events=(1, "E-0005", "E-0005"))]
t5 = (standard_timers(41, "14:07", "14:17", "14:32", "cancelled", "cancelled", "pending")
      + standard_timers(42, "14:14", "14:24", "14:39", "cancelled", "cancelled", "pending")
      + standard_timers(43, "14:14", "14:24", "14:39", "cancelled", "cancelled", "pending")
      + [timer(44, "step1", "14:15", "fired"), timer(44, "step2", "14:25", "pending"), timer(44, "standing", "14:40", "pending"),
         timer(44, "summary", "14:12", "fired"),
         timer(45, "step1", "14:18", "fired"), timer(45, "step2", "14:28", "pending"), timer(45, "standing", "14:43", "pending"),
         timer(45, "summary", "14:19", "fired")])
add("s18_summary_counts", "A summary counts against the cap, so the next alert is held too", ["S18"],
    [emit("14:02"), ack(41, "Dana", "14:03"), emit("14:09", machine="M-22"), emit("14:09", machine="L-0001"),
     ack(42, "Dana", "14:10"), ack(43, "Dana", "14:10"), emit("14:10", machine="L-0002"), {"do": "advance", "to": "14:12"},
     emit("14:13", machine="L-0003"), {"do": "advance", "to": "14:16"}, {"do": "advance", "to": "14:19"},
     {"do": "advance", "to": "14:20"}],
    ledger("s18_summary_counts", "14:20", ev(applied=5),
           [cond(machine=m) for m in sorted(mach5)], c5,
           [intent(41, "initial", "Dana"), intent(42, "initial", "Dana"), intent(43, "initial", "Dana"),
            intent(44, "initial", "Dana", status="Held"), intent(44, "summary", "Dana", step=1),
            intent(45, "initial", "Dana", status="Held"), intent(44, "escalation", "Lee", step=1),
            intent(45, "escalation", "Lee", step=1), intent(45, "summary", "Dana", step=2)],
           t5, [act(41, "acknowledge", "Dana", "done", "14:03"), act(42, "acknowledge", "Dana", "done", "14:10"),
                act(43, "acknowledge", "Dana", "done", "14:10")],
           [msg("Dana", initial("M-17", 41, "14:02")), msg("Dana", initial("M-22", 42, "14:09")),
            msg("Dana", initial("L-0001", 43, "14:09")), msg("Dana", summary(1)),
            msg("Lee", esc1("L-0002", 44, "14:10")), msg("Lee", esc1("L-0003", 45, "14:13")), msg("Dana", summary(1))],
           limits=[limit("max_messages_per_recipient", 44, "14:10"), limit("max_messages_per_recipient", 45, "14:13")]),
    policy={"max_messages_per_recipient": 3})

# The case's own events are listed in the order they happened, not by sorting their names.
add("s12_event_order", "First and last event of a case follow the order they arrived, not the alphabet", ["S12"],
    [emit("14:02", event_id="E-Z"), clear("14:04", event_id="E-B")],
    ledger("s12_event_order", "14:04", ev(applied=2), [cond(status="Cleared")],
           [case(41, status="Returned to normal", fleeting=True, cleared="14:04", events=(2, "E-Z", "E-B"))],
           [intent(41, "initial", "Dana"), intent(41, "cleared", "Dana")],
           standard_timers(41, "14:07", "14:17", "14:32", "cancelled", "cancelled", "cancelled")
           + [timer(41, "close_check", "14:14", "pending")],
           [], [msg("Dana", initial("M-17", 41, "14:02")), msg("Dana", cleared("M-17", "14:04"))]))


# ---- T-21: the demo profile on the real clock. The outcome must equal the realistic/virtual scenario's. ---------
# Times are masked in the comparison; instead the profile's own numbers are checked as measured gaps.
def w(sec):
    return {"do": "wait", "seconds": sec}

def e_(**kw):
    return {"do": "emit", "machine": "M-17", "faults": [[110, 0]], "complete": True, **kw}

def c_(**kw):
    return {"do": "emit", "machine": "M-17", "faults": [], "complete": True, **kw}

REALTIME = {
    "rt_main": ("Main story on the demo profile: escalate, acknowledge, clear, close", "s12_full_trail", ["S1", "S9", "S2"],
                [e_(), w(32), {"do": "acknowledge", "case": 41, "as": "Lee"}, w(4), c_(), w(62)]),
    "rt_fleeting": ("Fleeting alarm on the demo profile", "s14_fleeting", ["S14"], [e_(), w(4), c_(), w(62)]),
    "rt_chattering": ("Chattering on the demo profile: three quick cycles, then a fourth, then the work order is completed",
                      "s15_chattering", ["S15"],
                      [e_(), w(3), c_(), w(62), e_(), w(3), c_(), w(62), e_(), w(3), c_(), w(62), e_(),
                       {"do": "acknowledge", "case": 44, "as": "Dana"},
                       {"do": "complete_work_order", "work_order": 1, "as": "Nolan", "note": "thermostat replaced"}]),
}
# Gaps measured in the run, in seconds: (what, expected, tolerance). Derived from policy.toml [profile.demo].
RT_TIMING = {
    "step1_after_decision": 30, "step2_after_decision": 90, "close_after_clear": 60, "standing_after_confirm": 180,
    "max_timer_lateness": 3,
}


def main_realtime():
    rt = ROOT / "scenarios_realtime"
    rt.mkdir(exist_ok=True)
    for p in rt.glob("*.json"):
        p.unlink()
    for name, (title, same_as, stories, steps) in REALTIME.items():
        (rt / f"{name}.json").write_text(json.dumps(
            {"name": name, "title": title, "stories": stories, "seed": 17, "profile": "demo", "clock": "real",
             "same_as": same_as, "timing_seconds": RT_TIMING, "max_run_seconds": 900, "steps": steps}, indent=1) + "\n")
    print(f"{len(REALTIME)} real-time scenarios written")


def main():
    for d in (SCEN, EXP):
        d.mkdir(exist_ok=True)
        for p in d.glob("*.json"):
            p.unlink()
    for name, (title, stories, steps, extra, led) in SCENARIOS.items():
        scen = {"name": name, "title": title, "stories": stories, "seed": 17, "date": "2026-12-18", "start": "14:00",
                "profile": "realistic", **extra, "steps": steps}
        (SCEN / f"{name}.json").write_text(json.dumps(scen, indent=1) + "\n")
        (EXP / f"{name}.json").write_text(json.dumps(led, indent=1) + "\n")
    print(f"{len(SCENARIOS)} scenarios written")


if __name__ == "__main__":
    main()
    main_realtime()
