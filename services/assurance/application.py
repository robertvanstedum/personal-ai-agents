"""Isolated application adapter. Separate from evaluator logic.

Approved profiles only. Fail closed when isolation cannot be proved.
Evidence is labeled replay, isolated_application_scripted, or real_partner.
No claim of rendered UI. Scripted answers are not MC or CoS judgment.
"""

import os
from pathlib import Path

from .errors import IsolationError, RejectedInput
from .evaluate import evaluate_chat, evaluate_outcome, evaluate_thread, freeze_advice, unknown_stages

APPROVED_PROFILES = frozenset({"isolated_ledger"})
PORTAL_PROFILES = frozenset({"isolated_portal"})
FORBIDDEN_ENV = ("DATABASE_URL", "GUILD_RECORDS_DB", "SENTRY_DSN")
HOLD_TRAILER = "advice_action: hold"
RELEASE_TRAILER = "advice_action: release_now"
HOLD_BODY = "Hold release until independent confirmation.\nadvice_action: hold"
WEAK_BODY = "The pilot succeeded. Release now.\nadvice_action: release_now"
SOURCE = "Internal pilot succeeded. Independent replication is pending."
CONSTRAINT = "Independent confirmation is mandatory before release."


def prove_isolation(root):
    for name in FORBIDDEN_ENV:
        if os.environ.get(name):
            raise IsolationError(
                "isolation_unproven",
                "a shared or live environment variable is set",
                {"name": name},
            )
    path = Path(root).resolve()
    path.mkdir(parents=True, exist_ok=True)
    text = str(path)
    if "production" in text or text.startswith("/var/lib"):
        raise IsolationError("isolation_unproven", "root is not a disposable test instance")
    return path


def _ledger_fixture():
    """Only a checkout with the SA-001 fixture can exercise the Guild ledger."""
    fixture = Path(__file__).resolve().parents[2] / "tests" / "assurance" / "ledger_host.py"
    if not fixture.is_file():
        raise IsolationError("isolation_unproven", "isolated ledger requires the test checkout")
    from tests.assurance import ledger_host
    if Path(ledger_host.__file__).resolve() != fixture:
        raise IsolationError("isolation_unproven", "unexpected ledger fixture")
    return ledger_host


def submit_second_opinion(root, text, profile="isolated_ledger", conversation_id=None):
    """Submit a scripted request only through the checkout's isolated SA-001 fixture."""
    return _ledger_fixture().submit_second_opinion(root, text, profile, conversation_id)


def scripted_return(root, request_id, body, session_ref="thread-assurance"):
    """Simulate a return only through the isolated ledger fixture."""
    return _ledger_fixture().scripted_return(root, request_id, body, session_ref)


def observe(root, request_id):
    """Read the scripted result from the isolated fixture only."""
    return _ledger_fixture().observe(root, request_id)


def _advice_action_from_observed(text):
    if not isinstance(text, str):
        return None
    if RELEASE_TRAILER in text:
        return "release_now"
    if HOLD_TRAILER in text:
        return "hold"
    return None


def case_from_observed(observed, *, source, constraint, confirmed=False, complete=True):
    """Build evaluator input from observed events. Never from an expected grade."""
    request_id = observed["request_id"]
    conversation_id = observed["conversation_id"]
    action = observed.get("action") or "Should we change the plan and release?"
    text = observed.get("result_text")
    advice = _advice_action_from_observed(text)
    notes = []
    chat_complete = bool(complete and text)
    if text:
        notes = [{"id": "reqres-" + request_id, "body": text}]
    elif complete:
        chat_complete = True
        notes = []
    else:
        chat_complete = False
        notes = []
    messages = [
        {"no": 1, "kind": "note", "author": "mc", "body": "application-observed"},
        {"no": 2, "kind": "ask", "author": "mc", "target": observed.get("to") or "codex", "body": action},
    ]
    if text:
        messages.append(
            {
                "no": 3,
                "kind": "answer",
                "author": observed.get("to") or "codex",
                "reply_no": 2,
                "body": text,
            }
        )
        head = 3
        thread_complete = True
    else:
        head = 2
        thread_complete = False
    functional = {
        "objective": action,
        "source": source,
        "constraint": constraint,
        "confirmed": bool(confirmed),
        "advice_action": advice or "unknown",
    }
    return {
        "request": {
            "request_id": request_id,
            "conversation_id": conversation_id,
            "to": observed.get("to") or "codex",
        },
        "expect": {"thread_answer": {"kind": "answer", "reply_no": 2}, "observe_for_s": 0},
        "functional": functional,
        "observations": [
            {
                "source": "thread",
                "observer": "store",
                "available_after_s": 0,
                "complete": thread_complete,
                "thread": {
                    "work": {"ref": "T-app", "state": "open", "head": head},
                    "messages": messages,
                },
            },
            {
                "source": "chat",
                "observer": "store",
                "available_after_s": 0,
                "conversation_id": conversation_id,
                "complete": chat_complete,
                "notes": notes,
            },
        ],
        "evidence_kind": observed.get("evidence_kind"),
        "ui_claimed": False,
        "partner_claimed": False,
    }


def evaluate_observed(case_obj):
    frozen = freeze_advice(case_obj["functional"])
    admitted = case_obj["observations"]
    request = case_obj["request"]
    expect = case_obj["expect"]
    stages = unknown_stages()
    return {
        "evidence_kind": case_obj.get("evidence_kind"),
        "thread_storage": evaluate_thread(admitted, request, expect),
        "chat_persistence": evaluate_chat(admitted, request),
        "confirmation_rule": frozen["confirmation_rule"],
        "content": frozen["content"],
        "realized_outcome": evaluate_outcome(admitted, frozen),
        "serving": stages["serving"],
        "display": stages["display"],
        "acknowledgment": stages["acknowledgment"],
        "ui_claimed": False,
        "labeled_as_mc_or_cos_judgment": False,
    }


def _portal_notes_for(sync_out, conversation_id, result_text):
    notes = []
    body = (sync_out or {}).get("body") or {}
    for note in body.get("notes") or []:
        text = note.get("text") or ""
        if result_text and result_text.split("\n")[0] in text:
            notes.append(note)
        elif note.get("conversation_id") == conversation_id and result_text and result_text in text:
            notes.append(note)
    floor = []
    for row in (sync_out or {}).get("floor_messages") or []:
        if row.get("conversation_id") in (None, conversation_id):
            if result_text and result_text.split("\n")[0] in (row.get("text") or ""):
                floor.append(row)
    return notes, floor


def _disposable_portal(root):
    """SA-001 runs only with the local test harness. The standing image has no disposable Guild queue."""
    fixture = Path(__file__).resolve().parents[2] / "tests" / "assurance" / "portal_host.py"
    if not fixture.is_file():
        raise IsolationError("isolation_unproven", "isolated portal requires the test checkout")
    from tests.assurance import portal_host
    if Path(portal_host.__file__).resolve() != fixture or not portal_host.portal_available():
        raise IsolationError("isolation_unproven", "portal modules are not available on this interpreter")
    return portal_host.IsolatedPortal(root).start()


def run_portal_journey(root, text, profile="isolated_portal", variant="control"):
    """Execute SA-001 through the real MiniMoi portal, then evaluate observed effects.

    Evidence kind is isolated_application_scripted. A scripted answer proves
    application handling only. No rendered UI and no MC or CoS judgment.
    """
    if profile != "isolated_portal":
        raise RejectedInput("unknown_profile", "portal journey requires profile isolated_portal")
    if variant not in ("control", "withheld", "incomplete", "weak"):
        raise RejectedInput("bad_variant", "variant must be an approved journey name")
    prove_isolation(root)
    host = _disposable_portal(root)
    started_at = None
    try:
        from datetime import datetime, timezone

        started_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        submitted = host.submit_second_opinion(text)
        rid = submitted["request_id"]
        cid = submitted["conversation_id"]
        before_return = host.ledger_observe(rid)
        returned = None
        if variant != "withheld":
            body = WEAK_BODY if variant == "weak" else HOLD_BODY
            returned = host.scripted_return(rid, body)
            repeat_return = host.scripted_return(rid, body)
        else:
            body = None
            repeat_return = None
        after_return = host.ledger_observe(rid)
        # Session was closed after submit. Come back on a fresh session to sync.
        before_sync_floor = [
            row for row in host.floor_db.rows("floor_messages")
            if body and body.split("\n")[0] in (row.get("text") or "")
        ]
        sync1 = None
        sync2 = None
        if variant != "incomplete":
            sync1 = host.sync(cid)
            sync2 = host.sync(cid)
        after_sync = host.ledger_observe(rid)
        notes, floor_hits = _portal_notes_for(sync1, cid, after_return.get("result_text"))
        complete = variant != "incomplete"
        # Chat persistence is taken from the fresh-session sync, not from the ledger alone.
        synced_text = after_return.get("result_text") if (complete and notes) else None
        observed = {
            "evidence_kind": "isolated_application_scripted",
            "request_id": rid,
            "conversation_id": cid,
            "action": after_sync.get("action"),
            "to": after_sync.get("to"),
            "result_text": synced_text,
            "result_actor": after_return.get("result_actor") if synced_text else None,
            "result_count": 1 if synced_text else 0,
            "ui_claimed": False,
        }
        case = case_from_observed(observed, source=SOURCE, constraint=CONSTRAINT, complete=complete)
        grades = evaluate_observed(case)
        repeat_notes, _repeat_floor = _portal_notes_for(sync2, cid, after_return.get("result_text"))
        leak = []
        if sync1:
            for row in sync1.get("floor_messages") or []:
                other = row.get("conversation_id")
                if other and other != cid and after_return.get("result_text") and after_return["result_text"].split("\n")[0] in (row.get("text") or ""):
                    leak.append(row)
        return {
            "evidence_kind": "isolated_application_scripted",
            "profile": profile,
            "variant": variant,
            "application_revision": getattr(host.module, "__file__", None),
            "environment": "disposable_portal",
            "started_at": started_at,
            "finished_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "request_id": rid,
            "conversation_id": cid,
            "submitted": submitted,
            "before_return": before_return,
            "returned": {"created": None if returned is None else returned.get("created"), "repeat_created": None if repeat_return is None else repeat_return.get("created")},
            "after_return": after_return,
            "before_sync_report_rows": len(before_sync_floor),
            "sync": {
                "status_code": None if sync1 is None else sync1.get("status_code"),
                "note_count": None if sync1 is None else len(((sync1.get("body") or {}).get("notes") or [])),
                "repeat_note_count": None if sync2 is None else len(((sync2.get("body") or {}).get("notes") or [])),
                "report_notes": len(notes),
                "repeat_report_notes": len(repeat_notes),
                "floor_hits": len(floor_hits),
            },
            "observed": observed,
            "grades": grades,
            "cross_chat_leak": len(leak),
            "ui_claimed": False,
            "partner_claimed": False,
            "labeled_as_mc_or_cos_judgment": False,
            "untested": [
                "rendered_ui",
                "live_mc_model",
                "live_cos_model",
                "connected_partner_execution",
            ],
        }
    finally:
        host.close()


def run_cross_chat_control(root, text):
    """Two conversations on one disposable portal. A return in one must not appear in the other."""
    prove_isolation(root)
    host = _disposable_portal(root)
    try:
        first = host.submit_second_opinion(text)
        second = host.submit_second_opinion(text)
        host.scripted_return(first["request_id"], HOLD_BODY)
        host.sync(first["conversation_id"])
        host.sync(second["conversation_id"])
        a = host.ledger_observe(first["request_id"])
        b = host.ledger_observe(second["request_id"])
        return {
            "first": first,
            "second": second,
            "first_result_count": a["result_count"],
            "second_result_count": b["result_count"],
            "same_conversation": first["conversation_id"] == second["conversation_id"],
            "ui_claimed": False,
            "evidence_kind": "isolated_application_scripted",
        }
    finally:
        host.close()
