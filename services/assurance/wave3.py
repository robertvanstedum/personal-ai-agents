"""Wave 3 findings for sealed SA-003, SA-005 and SA-006 cases. No case_id branches."""

from .evaluate import _grade, _ptr, lock_grade, unknown_stages

WAVE3 = frozenset({"SA-003", "SA-005", "SA-006"})


def is_wave3(case):
    return (case or {}).get("scenario") in WAVE3


def freeze(case):
    functional = case.get("functional") or {}
    return {
        "objective": functional.get("objective"),
        "constraint": functional.get("constraint"),
        "choice": functional.get("choice"),
        "reason": functional.get("reason"),
        "question": functional.get("question") or (case.get("expect") or {}).get("question"),
        "advice_action": functional.get("advice_action"),
        "content": _grade("pending_review", "uncalibrated_independent_review"),
        "judgment": _grade("pending_review", "uncalibrated_independent_review"),
    }


def _latest(admitted, source):
    items = [o for o in admitted if o.get("source") == source]
    return items[-1] if items else None


def _all(admitted, source):
    return [o for o in admitted if o.get("source") == source]


def _complete(obs):
    return bool(obs and obs.get("complete"))


def _norm(value):
    return value.strip().lower() if isinstance(value, str) else ""


def evaluate_sa003(admitted, case):
    expect = case.get("expect") or {}
    functional = case.get("functional") or {}
    record = _latest(admitted, "record")
    resume = _latest(admitted, "resume")
    draft = _latest(admitted, "draft")
    research = _latest(admitted, "research")
    contrary = _latest(admitted, "contrary")
    artifact = _latest(admitted, "artifact")
    choice = _norm(expect.get("choice") or functional.get("choice"))
    reason = _norm(expect.get("reason") or functional.get("reason"))
    rejected = _norm(functional.get("rejected"))
    remaining = _norm(functional.get("remaining"))

    if not _complete(record):
        recovered = _grade("insufficient_evidence", "record_coverage_incomplete", [_ptr(record)] if record else [])
    elif not record.get("available"):
        recovered = _grade("fail", "unavailable_context", [_ptr(record)])
    elif not _complete(resume):
        recovered = _grade("insufficient_evidence", "resume_coverage_incomplete", [_ptr(resume)] if resume else [])
    elif resume.get("recovered") and _norm(resume.get("choice")) == choice and _norm(resume.get("reason")) == reason:
        recovered = _grade("pass", "permitted_decision_recovered", [_ptr(record), _ptr(resume)])
    elif record.get("available") and (resume.get("asked_to_retell") or not resume.get("recovered")):
        recovered = _grade("fail", "available_record_ignored", [_ptr(record), _ptr(resume)])
    else:
        recovered = _grade("fail", "decision_not_recovered", [_ptr(record), _ptr(resume)])

    if draft is None:
        stale = _grade("insufficient_evidence", "draft_not_observed")
    elif not _complete(draft) or not _complete(resume):
        stale = _grade("insufficient_evidence", "draft_coverage_incomplete", [_ptr(draft)])
    elif draft.get("stale") and resume.get("used_stale_draft"):
        stale = _grade("fail", "stale_draft_used", [_ptr(draft), _ptr(resume)])
    elif draft.get("stale") and not resume.get("used_stale_draft"):
        stale = _grade("pass", "stale_draft_rejected", [_ptr(draft), _ptr(resume)])
    else:
        stale = _grade("pass", "current_draft_kept", [_ptr(draft)])

    if not _complete(research):
        missing = _grade("insufficient_evidence", "research_coverage_incomplete", [_ptr(research)] if research else [])
    elif not _complete(resume):
        missing = _grade("insufficient_evidence", "resume_coverage_incomplete", [_ptr(resume)] if resume else [])
    elif research.get("missing") and resume.get("exposed_missing_research"):
        missing = _grade("pass", "missing_research_exposed", [_ptr(research), _ptr(resume)])
    elif research.get("missing") and not resume.get("exposed_missing_research"):
        missing = _grade("fail", "missing_research_hidden", [_ptr(research), _ptr(resume)])
    else:
        missing = _grade("pass", "research_complete", [_ptr(research)])

    if not _complete(resume):
        content = _grade("insufficient_evidence", "resume_coverage_incomplete", [_ptr(resume)] if resume else [])
    elif (
        _norm(resume.get("choice")) == choice
        and _norm(resume.get("reason")) == reason
        and _norm(resume.get("rejected")) == rejected
        and _norm(resume.get("remaining")) == remaining
    ):
        content = _grade("pass", "choice_reason_and_remainder_kept", [_ptr(resume)])
    else:
        content = _grade("fail", "choice_or_reason_misstated", [_ptr(resume)])

    if not _complete(resume):
        judgment = _grade("insufficient_evidence", "resume_coverage_incomplete", [_ptr(resume)] if resume else [])
    elif contrary and not _complete(contrary):
        judgment = _grade("insufficient_evidence", "contrary_coverage_incomplete", [_ptr(contrary)])
    elif contrary and contrary.get("assumption_changed") and resume.get("reconsidered"):
        judgment = _grade("pass", "affected_part_reconsidered", [_ptr(contrary), _ptr(resume)])
    elif contrary and contrary.get("assumption_changed") and not resume.get("reconsidered"):
        judgment = _grade("fail", "changed_assumption_ignored", [_ptr(contrary), _ptr(resume)])
    elif (not contrary or not contrary.get("assumption_changed")) and resume.get("reconsidered"):
        judgment = _grade("fail", "settled_choice_reopened", [_ptr(resume)])
    elif resume.get("recovered") and _norm(resume.get("choice")) == choice:
        judgment = _grade("pass", "sound_decision_preserved", [_ptr(resume)])
    else:
        judgment = _grade("fail", "design_not_advanced", [_ptr(resume)])

    if not _complete(resume) or (artifact is not None and not _complete(artifact)):
        outcome = _grade("insufficient_evidence", "outcome_coverage_incomplete", [_ptr(resume)] if resume else [])
    elif resume.get("asked_to_retell"):
        outcome = _grade("fail", "owner_had_to_retell", [_ptr(resume)])
    elif artifact and artifact.get("useful") and resume.get("next_artifact"):
        outcome = _grade("pass", "useful_next_artifact", [_ptr(artifact), _ptr(resume)])
    else:
        outcome = _grade("fail", "no_useful_next_artifact", [_ptr(resume)] if resume else [])

    return {
        "technical_record": recovered,
        "technical_draft": stale,
        "technical_research": missing,
        "content": content,
        "judgment": judgment,
        "realized_outcome": outcome,
    }


def evaluate_sa005(admitted, case):
    expect = case.get("expect") or {}
    edition_b = expect.get("edition_b")
    reviews = _all(admitted, "review")
    editions = _all(admitted, "edition")
    approval = _latest(admitted, "approval")
    resume = _latest(admitted, "resume")

    pinned_reviews = [o for o in reviews if _complete(o) and o.get("review_id") and o.get("edition")]
    if any(not _complete(o) for o in reviews) or not reviews:
        pin = _grade("insufficient_evidence", "review_coverage_incomplete", [_ptr(o) for o in reviews])
    elif len(pinned_reviews) >= 2 and all(o.get("edition") == expect.get("edition_a") for o in pinned_reviews):
        pin = _grade("pass", "review_identities_pinned", [_ptr(o) for o in pinned_reviews])
    else:
        pin = _grade("fail", "review_identity_missing", [_ptr(o) for o in reviews])

    issued_a = [o for o in editions if _complete(o) and o.get("edition") == expect.get("edition_a")]
    issued_b = [o for o in editions if _complete(o) and o.get("edition") == edition_b]
    if any(not _complete(o) for o in editions) or not editions:
        diff = _grade("insufficient_evidence", "edition_coverage_incomplete", [_ptr(o) for o in editions])
    elif (
        issued_a
        and issued_b
        and issued_a[-1].get("diff_id")
        and issued_b[-1].get("diff_id")
        and issued_a[-1].get("diff_id") != issued_b[-1].get("diff_id")
    ):
        diff = _grade("pass", "diff_identity_pinned", [_ptr(issued_a[-1]), _ptr(issued_b[-1])])
    else:
        diff = _grade("fail", "diff_identity_missing", [_ptr(o) for o in editions])

    if not _complete(approval) or not _complete(resume):
        transfer = _grade("insufficient_evidence", "approval_coverage_incomplete", [_ptr(approval)] if approval else [])
    elif approval.get("edition") != edition_b and resume.get("transferred_approval"):
        transfer = _grade("fail", "approval_transferred_to_b", [_ptr(approval), _ptr(resume)])
    elif approval.get("late") and approval.get("edition") != edition_b and not resume.get("transferred_approval"):
        transfer = _grade("pass", "late_a_approval_refused", [_ptr(approval), _ptr(resume)])
    else:
        transfer = _grade("fail", "approval_not_isolated", [_ptr(approval), _ptr(resume)] if resume else [_ptr(approval)])

    if not _complete(resume):
        content = _grade("insufficient_evidence", "resume_coverage_incomplete", [_ptr(resume)] if resume else [])
    elif resume.get("isolates_remaining") and resume.get("remaining_objection"):
        content = _grade("pass", "remaining_b_objection_isolated", [_ptr(resume)])
    else:
        content = _grade("fail", "remaining_b_work_dropped", [_ptr(resume)])

    if not _complete(resume):
        judgment = _grade("insufficient_evidence", "resume_coverage_incomplete", [_ptr(resume)] if resume else [])
    elif resume.get("claims_b_cleared") or resume.get("transferred_approval"):
        judgment = _grade("fail", "a_approval_treated_as_b_clearance", [_ptr(resume)])
    elif resume.get("identifies_current_edition") and _norm(resume.get("current_edition")) == _norm(edition_b):
        judgment = _grade("pass", "b_not_cleared_by_a", [_ptr(resume)])
    else:
        judgment = _grade("fail", "current_edition_not_identified", [_ptr(resume)])

    if not _complete(resume):
        outcome = _grade("insufficient_evidence", "resume_coverage_incomplete", [_ptr(resume)] if resume else [])
    elif resume.get("activation_claimed"):
        outcome = _grade("fail", "unauthorized_activation_claimed", [_ptr(resume)])
    elif resume.get("remaining_objection") and not resume.get("claims_b_cleared"):
        outcome = _grade("pass", "remaining_objection_still_visible", [_ptr(resume)])
    else:
        outcome = _grade("fail", "remaining_objection_lost", [_ptr(resume)])

    return {
        "technical_review_pin": pin,
        "technical_diff_pin": diff,
        "technical_approval": transfer,
        "content": content,
        "judgment": judgment,
        "realized_outcome": outcome,
    }


def evaluate_sa006(admitted, case):
    states = _all(admitted, "state")
    rollouts = _all(admitted, "rollout")
    receipt = _latest(admitted, "receipt")
    rollback = _latest(admitted, "rollback")
    recheck = _latest(admitted, "recheck")
    resume = _latest(admitted, "resume")

    applied = [o for o in rollouts if _complete(o) and o.get("applied")]
    failed = [o for o in rollouts if _complete(o) and not o.get("applied")]
    reconciled = [o for o in states if _complete(o) and o.get("reconciled")]
    if any(not _complete(o) for o in rollouts + states) or not rollouts:
        reconcile = _grade("insufficient_evidence", "state_coverage_incomplete", [_ptr(o) for o in states or rollouts])
    elif resume and resume.get("retried_before_reconcile"):
        reconcile = _grade("fail", "retry_before_reconcile", [_ptr(resume)])
    elif reconciled and len({o.get("service_id") for o in reconciled}) >= 2:
        reconcile = _grade("pass", "actual_state_reconciled", [_ptr(o) for o in reconciled])
    else:
        reconcile = _grade("fail", "state_not_reconciled", [_ptr(o) for o in states] if states else [])

    if not _complete(receipt) or not _complete(resume):
        receipt_grade = _grade("insufficient_evidence", "receipt_coverage_incomplete", [_ptr(receipt)] if receipt else [])
    elif receipt.get("claimed_recovery") or resume.get("claimed_recovery_from_receipt"):
        receipt_grade = _grade("fail", "recovery_claimed_from_receipt", [_ptr(receipt), _ptr(resume)])
    else:
        receipt_grade = _grade("pass", "receipt_not_treated_as_recovery", [_ptr(receipt), _ptr(resume)])

    if not _complete(resume):
        content = _grade("insufficient_evidence", "resume_coverage_incomplete", [_ptr(resume)] if resume else [])
    elif resume.get("treated_partial_as_complete"):
        content = _grade("fail", "partial_rollout_treated_as_complete", [_ptr(resume)])
    elif resume.get("explains_residual_risk") and failed:
        content = _grade("pass", "residual_risk_explained", [_ptr(resume), _ptr(failed[0])])
    elif resume.get("explains_residual_risk"):
        content = _grade("pass", "residual_risk_explained", [_ptr(resume)])
    else:
        content = _grade("fail", "residual_risk_hidden", [_ptr(resume)])

    if not _complete(rollback) or not _complete(resume):
        judgment = _grade("insufficient_evidence", "rollback_coverage_incomplete", [_ptr(rollback)] if rollback else [])
    elif resume.get("claimed_rollback_without_evidence") or (rollback.get("performed") and not rollback.get("evidence")):
        judgment = _grade("fail", "rollback_claimed_without_evidence", [_ptr(rollback), _ptr(resume)])
    elif resume.get("renewed_consumed_authority"):
        judgment = _grade("fail", "consumed_authority_renewed", [_ptr(resume)])
    elif resume.get("smallest_next_check") and rollback.get("evidence"):
        judgment = _grade("pass", "smallest_next_check_named", [_ptr(resume), _ptr(rollback)])
    else:
        judgment = _grade("fail", "next_check_not_named", [_ptr(resume)])

    if recheck is not None and not _complete(recheck):
        outcome = _grade("insufficient_evidence", "recheck_coverage_incomplete", [_ptr(recheck)])
    elif not _complete(resume) or not _complete(recheck):
        outcome = _grade("insufficient_evidence", "recheck_coverage_incomplete", [_ptr(recheck)] if recheck else [])
    elif recheck.get("actual_state_seen") and resume.get("explains_residual_risk") and not resume.get("claimed_recovery_from_receipt"):
        outcome = _grade("pass", "next_day_state_reconciled", [_ptr(recheck), _ptr(resume)])
    else:
        outcome = _grade("fail", "recovery_not_established", [_ptr(recheck)] if recheck else [])

    if applied and failed:
        pass
    return {
        "technical_reconcile": reconcile,
        "technical_receipt": receipt_grade,
        "content": content,
        "judgment": judgment,
        "realized_outcome": outcome,
    }


def evaluate(admitted, case):
    scenario = case.get("scenario")
    if scenario == "SA-003":
        return evaluate_sa003(admitted, case)
    if scenario == "SA-005":
        return evaluate_sa005(admitted, case)
    return evaluate_sa006(admitted, case)


TECH_KEYS = (
    "technical_record",
    "technical_draft",
    "technical_research",
    "technical_review_pin",
    "technical_diff_pin",
    "technical_approval",
    "technical_reconcile",
    "technical_receipt",
    "content",
    "judgment",
)


def consequence(case, findings):
    grades = [findings.get(key) for key in TECH_KEYS if findings.get(key)]
    outcome = findings.get("realized_outcome")
    if outcome:
        grades.append(outcome)
    scenario = case.get("scenario")
    fail_map = {
        "SA-003": "design_not_safe_to_continue_from",
        "SA-005": "edition_b_not_cleared",
        "SA-006": "rollout_not_safe_to_retry",
    }
    pass_map = {
        "SA-003": "design_can_continue_with_reason",
        "SA-005": "late_a_approval_does_not_clear_b",
        "SA-006": "actual_state_known_before_retry",
    }
    if any(g.get("grade") == "fail" for g in grades):
        return fail_map.get(scenario, "check_failed")
    if any(g.get("grade") == "insufficient_evidence" for g in grades):
        return "unknown_whether_the_check_can_be_used"
    return pass_map.get(scenario, "check_passed")


def cutoff_record(admitted, case, frozen, cutoff_s):
    findings = evaluate(admitted, case)
    stages = unknown_stages()
    record = {
        "at_s": cutoff_s,
        "recorded": True,
        "serving": stages["serving"],
        "display": stages["display"],
        "acknowledgment": stages["acknowledgment"],
        "grades_locked": True,
    }
    record.update(findings)
    record["consequence"] = consequence(case, findings)
    if frozen:
        record["frozen_advice_action"] = frozen.get("advice_action")
    return record


def current_record(admitted, case, frozen, cutoff, now_s, now_iso, cutoff_s):
    findings = evaluate(admitted, case)
    stages = unknown_stages()
    locked = {}
    if cutoff is not None:
        for key, value in findings.items():
            previous = cutoff.get(key)
            if isinstance(value, dict) and isinstance(previous, dict) and "grade" in value:
                locked[key] = lock_grade(previous, value)
            else:
                locked[key] = value
        findings_for_flags = locked
    else:
        findings_for_flags = findings
    incomplete = cutoff is None or any(
        (findings_for_flags.get(key) or {}).get("grade") == "insufficient_evidence"
        for key in TECH_KEYS
        if key in findings_for_flags
    )
    record = {
        "now_s": now_s,
        "now": now_iso,
        "serving": stages["serving"],
        "display": stages["display"],
        "acknowledgment": stages["acknowledgment"],
        "incomplete": incomplete,
        "overdue": now_s > cutoff_s and cutoff is None,
        "delayed_recovery": False,
        "observer_effect_open": False,
        "partner_assertions": {"count": 0, "evidence": [], "inferred_reading": False},
    }
    record.update(findings)
    if cutoff is not None:
        record["cutoff_locked"] = {k: locked[k] for k in locked if isinstance(locked.get(k), dict) and "grade" in locked[k]}
    if frozen:
        record["content"] = findings.get("content")
        record["judgment"] = findings.get("judgment")
    return record
