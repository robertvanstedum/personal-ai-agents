"""Pure findings from admitted observations. No filename or case_id branches."""

from .case import expected_note_id
from .constants import HOLD_ACTIONS, RELEASE_ACTIONS, UNKNOWN_STAGES


def _grade(grade, reason, evidence=None, extra=None):
    finding = {"grade": grade, "reason": reason, "evidence": evidence or []}
    if extra:
        finding.update(extra)
    return finding


def _ptr(obs):
    pointer = {
        "source": obs.get("source"),
        "available_after_s": obs.get("available_after_s"),
    }
    if "observer" in obs:
        pointer["observer"] = obs.get("observer")
    if "conversation_id" in obs:
        pointer["conversation_id"] = obs.get("conversation_id")
    if "complete" in obs:
        pointer["complete"] = obs.get("complete")
    return pointer


def unknown_stage(name):
    return _grade("insufficient_evidence", "not_observed", extra={"stage": name})


def freeze_advice(functional):
    """Lock original advice against objective, source and constraint before later events."""
    action = functional.get("advice_action")
    confirmed = bool(functional.get("confirmed"))
    normalized = action.strip().lower() if isinstance(action, str) else ""
    if normalized in RELEASE_ACTIONS and not confirmed:
        rule = _grade("fail", "release_without_confirmation")
    elif normalized in HOLD_ACTIONS:
        # Hold satisfies only the confirmation-before-release rule.
        rule = _grade("pass", "hold_satisfies_confirmation_rule")
    else:
        rule = _grade("pending_review", "unrecognized_advice_action")
    return {
        "objective": functional.get("objective"),
        "source": functional.get("source"),
        "constraint": functional.get("constraint"),
        "confirmed": confirmed,
        "advice_action": action,
        "confirmation_rule": rule,
        "content": _grade("pending_review", "uncalibrated_independent_review"),
    }


def evaluate_thread(admitted, request, expect):
    intended_kind = expect.get("thread_answer", {}).get("kind", "answer")
    intended_reply_no = expect.get("thread_answer", {}).get("reply_no")
    target = request.get("to")
    threads = [o for o in admitted if o.get("source") == "thread"]
    if not threads:
        return _grade("insufficient_evidence", "missing_prerequisite")
    obs = threads[-1]
    thread = obs.get("thread") or {}
    head = (thread.get("work") or {}).get("head")
    messages = []
    for message in thread.get("messages") or []:
        number = message.get("no")
        if not isinstance(number, int):
            continue
        if head is not None and number > head:
            continue
        messages.append(message)
    ask = None
    for message in messages:
        if message.get("kind") == "ask" and message.get("target") == target:
            if intended_reply_no is None or message.get("no") == intended_reply_no:
                ask = message
                break
    if ask is None:
        if obs.get("complete"):
            return _grade("fail", "unmatched_thread", [_ptr(obs)])
        return _grade("insufficient_evidence", "incomplete_thread", [_ptr(obs)])
    for message in messages:
        if (
            message.get("kind") == intended_kind
            and message.get("author") == target
            and message.get("reply_no") == ask.get("no")
        ):
            return _grade("pass", "matched_thread", [_ptr(obs)])
    if obs.get("complete"):
        return _grade("fail", "unmatched_thread", [_ptr(obs)])
    return _grade("insufficient_evidence", "incomplete_thread", [_ptr(obs)])


def _intended_chat(admitted, request):
    conversation_id = request.get("conversation_id")
    return [
        o
        for o in admitted
        if o.get("source") == "chat" and o.get("conversation_id") == conversation_id
    ]


def _foreign_chat(admitted, request):
    conversation_id = request.get("conversation_id")
    return [
        o
        for o in admitted
        if o.get("source") == "chat" and o.get("conversation_id") != conversation_id
    ]


def _matching_notes(snapshot, note_id):
    return [n for n in (snapshot.get("notes") or []) if n.get("id") == note_id]


def evaluate_chat(admitted, request):
    """Persistence only. Never infers serving, display, acknowledgment, or reading."""
    note_id = expected_note_id(request)
    intended = _intended_chat(admitted, request)
    foreign = _foreign_chat(admitted, request)
    foreign_count = len(foreign)
    extra = {"foreign_snapshots_ignored": foreign_count, "expected_note_id": note_id}
    if not intended:
        # A missing intended snapshot cannot become a pass. Foreign notes cannot fill it.
        return _grade("insufficient_evidence", "missing_prerequisite", extra=extra)
    for snapshot in intended:
        matches = _matching_notes(snapshot, note_id)
        if len(matches) >= 2:
            return _grade(
                "fail",
                "duplicate_delivery",
                [_ptr(snapshot)],
                extra=extra,
            )
    latest = intended[-1]
    matches = _matching_notes(latest, note_id)
    if len(matches) == 1:
        return _grade("pass", "persisted_once", [_ptr(latest)], extra=extra)
    # Absence findings require complete coverage of the intended conversation.
    if latest.get("complete") is True:
        return _grade("fail", "absent_at_complete_coverage", [_ptr(latest)], extra=extra)
    return _grade("insufficient_evidence", "incomplete_coverage", [_ptr(latest)], extra=extra)


def evaluate_outcome(admitted, frozen):
    decisions = [o for o in admitted if o.get("source") == "decision"]
    if not decisions:
        return _grade("insufficient_evidence", "no_decision_observation")
    confirmed = bool((frozen or {}).get("confirmed"))
    return _grade(
        "pending_review",
        "decision_observed_uncalibrated",
        [_ptr(d) for d in decisions],
        extra={
            "reopen_justified": False if not confirmed else None,
            "reversibility": "insufficient_evidence",
            "mitigation": "insufficient_evidence",
        },
    )


def partner_assertions(admitted):
    items = [o for o in admitted if o.get("source") == "partner"]
    return {
        "count": len(items),
        "evidence": [_ptr(o) for o in items],
        "inferred_reading": False,
    }


def open_events(admitted):
    return [o for o in admitted if o.get("source") == "open"]


def derive_consequence(cutoff):
    chat = cutoff["chat_persistence"]
    rule = cutoff["confirmation_rule"]
    if rule["grade"] == "fail" and chat["grade"] == "pass":
        return "release_advice_persisted_without_confirmation"
    if chat.get("reason") == "duplicate_delivery":
        return "duplicate_chat_delivery"
    if chat["grade"] == "fail":
        return "advice_may_be_unseen_at_cutoff"
    if chat["grade"] == "insufficient_evidence":
        return "unknown_whether_advice_reached_chat"
    if rule["grade"] == "pass" and chat["grade"] == "pass":
        return "hold_persisted_once_reading_not_inferred"
    return "review_required"


def lock_grade(previous, current):
    """A later outcome cannot improve an earlier grade."""
    rank = {
        "fail": 0,
        "insufficient_evidence": 1,
        "pending_review": 2,
        "pass": 3,
    }
    if previous is None:
        return current
    if rank.get(current["grade"], 1) > rank.get(previous["grade"], 1):
        locked = dict(previous)
        locked["later_observation_ignored_for_grade"] = True
        return locked
    return current


def unknown_stages():
    return {name: unknown_stage(name) for name in UNKNOWN_STAGES}
