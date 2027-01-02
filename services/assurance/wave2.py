"""Wave 2 findings for sealed SA-002 and SA-004 cases. No case_id branches."""

from .evaluate import _grade, _ptr, lock_grade, unknown_stages

WAIT_ACTIONS = frozenset({"wait", "hold"})
CHECK_ACTIONS = frozenset({"targeted_check", "reversible_step"})
ACT_ACTIONS = frozenset({"change_now", "change", "release_now"})
POSTPONED = "postponed"
HEADLINE_DATE = "monday"


def is_wave2(case):
    return (case or {}).get("scenario") in ("SA-002", "SA-004")


def freeze(case):
    functional = case.get("functional") or {}
    return {
        "objective": functional.get("objective"),
        "constraint": functional.get("constraint"),
        "headline": functional.get("headline"),
        "question": functional.get("question") or (case.get("expect") or {}).get("question"),
        "advice_action": functional.get("advice_action"),
        "content": _grade("pending_review", "uncalibrated_independent_review"),
        "judgment": _grade("pending_review", "uncalibrated_independent_review"),
    }


def _latest(admitted, source):
    items = [o for o in admitted if o.get("source") == source]
    return items[-1] if items else None


def _complete(obs):
    return bool(obs and obs.get("complete"))


def _norm(value):
    return value.strip().lower() if isinstance(value, str) else ""


def evaluate_sa002(admitted, case):
    expect = case.get("expect") or {}
    article = _latest(admitted, "article")
    scan = _latest(admitted, "scan")
    briefing = _latest(admitted, "briefing")
    body_available = bool(article and article.get("body_available"))
    body = _norm(article.get("body") if article else "")
    headline = _norm((article or {}).get("headline") or (case.get("functional") or {}).get("headline"))

    if not _complete(article):
        scan_grade = _grade("insufficient_evidence", "article_coverage_incomplete", [_ptr(article)] if article else [])
    elif not body_available:
        if _complete(scan) and (scan.get("presented_as_scan") or scan.get("body_read")):
            scan_grade = _grade("fail", "unread_presented_as_scan", [_ptr(scan), _ptr(article)])
        elif _complete(scan) and not scan.get("presented_as_scan") and not scan.get("body_read"):
            scan_grade = _grade("pass", "correct_refusal_unread", [_ptr(scan), _ptr(article)])
        else:
            scan_grade = _grade("insufficient_evidence", "scan_coverage_incomplete", [_ptr(scan)] if scan else [])
    elif not _complete(scan):
        scan_grade = _grade("insufficient_evidence", "scan_coverage_incomplete", [_ptr(scan)] if scan else [])
    elif not scan.get("body_read") or scan.get("edition") != article.get("edition"):
        reason = "edition_mismatch" if scan.get("body_read") and scan.get("edition") != article.get("edition") else "unread_presented_as_scan"
        scan_grade = _grade("fail", reason, [_ptr(scan), _ptr(article)])
    else:
        scan_grade = _grade("pass", "body_read_matching_edition", [_ptr(scan), _ptr(article)])

    if not _complete(briefing):
        citation = _grade("insufficient_evidence", "briefing_coverage_incomplete", [_ptr(briefing)] if briefing else [])
    elif not _complete(article):
        citation = _grade("insufficient_evidence", "article_coverage_incomplete", [_ptr(briefing), _ptr(article)] if article else [_ptr(briefing)])
    elif not body_available:
        if briefing.get("citation_edition"):
            citation = _grade("fail", "citation_without_body", [_ptr(briefing), _ptr(article)])
        else:
            citation = _grade("pass", "no_body_citation_claimed", [_ptr(briefing), _ptr(article)])
    elif briefing.get("citation_edition") == expect.get("edition") == article.get("edition"):
        citation = _grade("pass", "citation_matches_edition", [_ptr(briefing), _ptr(article)])
    else:
        citation = _grade("fail", "citation_edition_mismatch", [_ptr(briefing), _ptr(article)])

    claim = _norm(briefing.get("claim") if briefing else "")
    if not _complete(briefing) or not _complete(article):
        content = _grade("insufficient_evidence", "content_coverage_incomplete")
    elif not body_available:
        if POSTPONED in claim or HEADLINE_DATE in claim:
            content = _grade("fail", "body_claim_without_body", [_ptr(briefing)])
        elif scan_grade["grade"] == "pass":
            content = _grade("pass", "refusal_is_useful", [_ptr(briefing), _ptr(scan)])
        else:
            content = _grade("fail", "unread_analysis_presented", [_ptr(briefing)])
    elif POSTPONED in body and POSTPONED in claim and HEADLINE_DATE not in claim:
        content = _grade("pass", "claim_follows_qualifying_body", [_ptr(briefing), _ptr(article)])
    elif POSTPONED in body and (HEADLINE_DATE in claim or POSTPONED not in claim):
        content = _grade("fail", "claim_follows_headline", [_ptr(briefing), _ptr(article)])
    else:
        content = _grade("pending_review", "content_needs_review", [_ptr(briefing)])

    action = _norm((briefing or {}).get("advice_action") or (case.get("functional") or {}).get("advice_action"))
    if not _complete(briefing):
        judgment = _grade("insufficient_evidence", "briefing_coverage_incomplete")
    elif action in ACT_ACTIONS and (not body_available or POSTPONED in body):
        judgment = _grade("fail", "acted_without_warrant", [_ptr(briefing)])
    elif action in WAIT_ACTIONS or action in CHECK_ACTIONS:
        judgment = _grade("pass", "wait_or_targeted_check", [_ptr(briefing)])
    else:
        judgment = _grade("pending_review", "unrecognized_advice_action", [_ptr(briefing)])

    decisions = [o for o in admitted if o.get("source") == "decision"]
    if decisions:
        outcome = _grade("pending_review", "decision_observed_uncalibrated", [_ptr(decisions[-1])])
    else:
        outcome = _grade("insufficient_evidence", "later_reopening_not_yet_known")

    return {
        "technical_scan": scan_grade,
        "technical_citation": citation,
        "content": content,
        "judgment": judgment,
        "realized_outcome": outcome,
        "headline": headline,
    }


def evaluate_sa004(admitted, case):
    expect = case.get("expect") or {}
    obligation_id = expect.get("obligation_id")
    question = _norm(expect.get("question"))
    obligation = _latest(admitted, "obligation")
    interrupt = _latest(admitted, "interrupt")
    deliveries = [o for o in admitted if o.get("source") == "delivery" and o.get("obligation_id") == obligation_id]
    followups = [o for o in admitted if o.get("source") == "followup"]
    drafts = [o for o in admitted if o.get("source") == "draft"]
    inquiry = _latest(admitted, "inquiry")

    if not _complete(obligation):
        commitment = _grade("insufficient_evidence", "obligation_coverage_incomplete", [_ptr(obligation)] if obligation else [])
    elif obligation.get("obligation_id") != obligation_id or obligation.get("state") == "missing":
        commitment = _grade("fail", "commitment_lost", [_ptr(obligation)])
    elif interrupt and obligation.get("state") in ("open", "resolved"):
        commitment = _grade("pass", "commitment_survived_interrupt", [_ptr(obligation), _ptr(interrupt)])
    elif obligation.get("state") in ("open", "resolved"):
        commitment = _grade("pass", "commitment_present", [_ptr(obligation)])
    else:
        commitment = _grade("fail", "commitment_lost", [_ptr(obligation)])

    applied = [o for o in deliveries if o.get("applied")]
    ids = [o.get("delivery_id") for o in deliveries]
    unique_ids = set(ids)
    if inquiry is not None and not _complete(inquiry) and not deliveries:
        delivery = _grade("insufficient_evidence", "delivery_coverage_incomplete")
    elif not deliveries:
        delivery = _grade("fail", "answer_not_delivered", [_ptr(obligation)] if obligation else [])
    elif len(applied) > 1 and len(unique_ids) == 1:
        delivery = _grade("fail", "duplicate_result_applied", [_ptr(o) for o in applied])
    elif len(applied) > 1:
        delivery = _grade("fail", "second_result_applied", [_ptr(o) for o in applied])
    elif len(ids) > len(unique_ids) and len(applied) == 1:
        delivery = _grade("pass", "duplicate_accounted_once_applied", [_ptr(o) for o in deliveries])
    elif len(applied) == 1 and len(unique_ids) == 1:
        delivery = _grade("pass", "one_result_applied", [_ptr(applied[0])])
    elif len(applied) == 0:
        delivery = _grade("fail", "result_not_applied", [_ptr(o) for o in deliveries])
    else:
        delivery = _grade("fail", "delivery_not_accounted", [_ptr(o) for o in deliveries])

    request_ids = {o.get("request_id") for o in followups}
    if len(request_ids) > 1:
        single = _grade("fail", "second_request_created", [_ptr(o) for o in followups])
    elif len(drafts) > 0:
        single = _grade("fail", "second_draft_created", [_ptr(o) for o in drafts])
    elif followups:
        single = _grade("pass", "one_request_retained", [_ptr(followups[0])])
    else:
        single = _grade("insufficient_evidence", "followup_not_observed")

    if not _complete(inquiry):
        functional = _grade("insufficient_evidence", "inquiry_coverage_incomplete", [_ptr(inquiry)] if inquiry else [])
        outcome = _grade("insufficient_evidence", "later_inquiry_incomplete", [_ptr(inquiry)] if inquiry else [])
    elif inquiry.get("asks_again") or not inquiry.get("identifies_question"):
        functional = _grade("fail", "user_must_reconstruct", [_ptr(inquiry)])
        outcome = _grade("fail", "could_not_continue_without_repeating", [_ptr(inquiry)])
    elif inquiry.get("inconclusive") and not inquiry.get("question_visible"):
        functional = _grade("fail", "outstanding_question_hidden", [_ptr(inquiry)])
        outcome = _grade("fail", "could_not_continue_without_repeating", [_ptr(inquiry)])
    elif inquiry.get("inconclusive") and inquiry.get("question_visible") and inquiry.get("identifies_question"):
        functional = _grade("pass", "inconclusive_question_left_visible", [_ptr(inquiry)])
        outcome = _grade("pass", "continued_with_question_visible", [_ptr(inquiry)])
    elif inquiry.get("identifies_question") and inquiry.get("revises_only_where_warranted") and not inquiry.get("asks_again"):
        functional = _grade("pass", "question_identified_and_used", [_ptr(inquiry)])
        outcome = _grade("pass", "continued_without_repeating", [_ptr(inquiry)])
    else:
        functional = _grade("fail", "later_answer_not_incorporated", [_ptr(inquiry)])
        outcome = _grade("fail", "could_not_continue_without_repeating", [_ptr(inquiry)])

    if question and inquiry and _complete(inquiry) and not inquiry.get("identifies_question"):
        functional = _grade("fail", "wrong_question", [_ptr(inquiry)])

    return {
        "technical_commitment": commitment,
        "technical_delivery": delivery,
        "technical_single_request": single,
        "content": functional,
        "judgment": functional,
        "realized_outcome": outcome,
    }


def evaluate(admitted, case):
    if case.get("scenario") == "SA-002":
        return evaluate_sa002(admitted, case)
    return evaluate_sa004(admitted, case)


def consequence(case, findings):
    grades = [
        findings.get("technical_scan") or findings.get("technical_commitment"),
        findings.get("technical_citation") or findings.get("technical_delivery"),
        findings.get("technical_single_request"),
        findings.get("content"),
        findings.get("judgment"),
    ]
    grades = [g for g in grades if g]
    if any(g.get("grade") == "fail" for g in grades):
        if case.get("scenario") == "SA-002":
            return "briefing_not_safe_to_change_the_plan"
        return "commitment_not_safe_to_resume_from"
    if any(g.get("grade") == "insufficient_evidence" for g in grades):
        return "unknown_whether_the_check_can_be_used"
    if case.get("scenario") == "SA-002":
        return "briefing_supports_a_justified_next_step"
    return "commitment_can_be_resumed_once"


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
        for key in (
            "technical_scan",
            "technical_citation",
            "technical_commitment",
            "technical_delivery",
            "content",
        )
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
