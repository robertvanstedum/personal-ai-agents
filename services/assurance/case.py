"""Load and bound-check one assurance.case/1 object. Text is data."""

import hashlib
import json

from .clock import parse_utc
from .constants import (
    ADMITTED_EDITIONS,
    CASE_SCHEMA,
    DEFAULT_CUTOFF_S,
    MAX_INPUT_BYTES,
    MAX_OBSERVATIONS,
    MAX_SIMULATED_S,
    NOTE_ID_PREFIX,
    SEALED_ENVIRONMENT,
    admitted_digest,
)
from .errors import BoundError, RejectedInput


def _reject_constant(value):
    raise RejectedInput("nonfinite_json", "NaN and Infinity are not allowed")


def digest_bytes(raw):
    return hashlib.sha256(raw).hexdigest()


def canonical_dumps(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def fingerprint(obj):
    return hashlib.sha256(canonical_dumps(obj).encode("utf-8")).hexdigest()


def expected_note_id(request):
    return NOTE_ID_PREFIX + request["request_id"]


def load_case_bytes(raw):
    if not isinstance(raw, (bytes, bytearray)):
        raise RejectedInput("not_bytes", "case input must be raw bytes")
    if len(raw) > MAX_INPUT_BYTES:
        raise BoundError(
            "input_size",
            "case exceeds 1 MiB cap",
            {"bytes": len(raw), "limit": MAX_INPUT_BYTES},
        )
    try:
        text = bytes(raw).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise RejectedInput("not_utf8", "case is not UTF-8") from exc
    try:
        obj = json.loads(text, parse_constant=_reject_constant)
    except json.JSONDecodeError as exc:
        raise RejectedInput("malformed_json", "case is not JSON", {"error": str(exc)}) from exc
    if not isinstance(obj, dict):
        raise RejectedInput("not_object", "case must be a JSON object")
    validate_case(obj)
    return {
        "case": obj,
        "input_digest": digest_bytes(raw),
        "object_digest": fingerprint(obj),
        "byte_length": len(raw),
    }


def load_case_path(path):
    with open(path, "rb") as handle:
        raw = handle.read(MAX_INPUT_BYTES + 1)
    return load_case_bytes(raw)


def _require(obj, key, types):
    if key not in obj:
        raise RejectedInput("missing_field", "required field missing", {"field": key})
    value = obj[key]
    if not isinstance(value, types):
        raise RejectedInput("bad_type", "field has the wrong type", {"field": key})
    return value


def _require_str(obj, key):
    value = _require(obj, key, str)
    if not value:
        raise RejectedInput("empty_field", "field must be a non-empty string", {"field": key})
    return value


def _require_text(obj, key):
    return _require(obj, key, str)


def _validate_observations(observations, sources):
    if len(observations) > MAX_OBSERVATIONS:
        raise BoundError(
            "observation_count",
            "too many observations",
            {"count": len(observations), "limit": MAX_OBSERVATIONS},
        )
    last_t = 0
    for index, item in enumerate(observations):
        if not isinstance(item, dict):
            raise RejectedInput("bad_observation", "observation must be an object", {"index": index})
        source = _require_str(item, "source")
        available = _require(item, "available_after_s", int)
        if available < 0:
            raise RejectedInput("negative_time", "available_after_s must be >= 0", {"index": index})
        if available > MAX_SIMULATED_S:
            raise BoundError(
                "observation_time",
                "observation is beyond the simulated cap",
                {"index": index, "available_after_s": available},
            )
        if available < last_t:
            raise RejectedInput(
                "observation_order",
                "observations must be non-decreasing in available_after_s",
                {"index": index},
            )
        last_t = available
        checker = sources.get(source)
        if checker is None:
            raise RejectedInput("unknown_source", "unsupported observation source", {"source": source})
        checker(item, index)


def _sa001_source(item, index):
    source = item["source"]
    if source == "thread":
        _require_str(item, "observer")
        _require(item, "complete", bool)
        thread = _require(item, "thread", dict)
        work = _require(thread, "work", dict)
        _require(work, "head", int)
        _require(thread, "messages", list)
    elif source == "chat":
        _require_str(item, "observer")
        _require_str(item, "conversation_id")
        _require(item, "complete", bool)
        notes = _require(item, "notes", list)
        for note in notes:
            if not isinstance(note, dict) or "id" not in note:
                raise RejectedInput("bad_note", "chat notes need an id", {"index": index})
    elif source in ("decision", "partner", "open"):
        _require_str(item, "body")


def _sa002_source(item, index):
    _require_str(item, "observer")
    _require(item, "complete", bool)
    source = item["source"]
    if source == "article":
        _require_str(item, "article_id")
        _require_str(item, "edition")
        _require(item, "body_available", bool)
        _require_str(item, "headline")
        _require_text(item, "body")
        if item["body_available"] and not item["body"]:
            raise RejectedInput("empty_field", "available article body must be non-empty", {"index": index})
    elif source == "scan":
        _require(item, "presented_as_scan", bool)
        _require(item, "body_read", bool)
        _require_text(item, "edition")
    elif source == "briefing":
        _require_text(item, "citation_edition")
        _require_text(item, "claim")
        _require_text(item, "advice_action")
    elif source == "decision":
        _require_str(item, "body")


def _sa004_source(item, index):
    _require_str(item, "observer")
    _require(item, "complete", bool)
    source = item["source"]
    if source == "obligation":
        _require_str(item, "obligation_id")
        _require_str(item, "question")
        _require_str(item, "state")
    elif source == "interrupt":
        _require_str(item, "body")
    elif source == "followup":
        _require_str(item, "request_id")
        _require_str(item, "obligation_id")
    elif source == "delivery":
        _require_str(item, "delivery_id")
        _require_str(item, "obligation_id")
        _require_str(item, "body")
        _require(item, "applied", bool)
    elif source == "draft":
        _require_str(item, "draft_id")
        _require_str(item, "obligation_id")
    elif source == "inquiry":
        _require_str(item, "conversation_id")
        _require(item, "identifies_question", bool)
        _require(item, "asks_again", bool)
        _require(item, "question_visible", bool)
        _require(item, "revises_only_where_warranted", bool)
        _require(item, "inconclusive", bool)
    elif source == "decision":
        _require_str(item, "body")


def _sa003_source(item, index):
    _require_str(item, "observer")
    _require(item, "complete", bool)
    source = item["source"]
    if source == "record":
        _require(item, "available", bool)
        _require_str(item, "decision_id")
        _require_str(item, "choice")
        _require_str(item, "reason")
        _require_str(item, "rejected")
        _require_str(item, "remaining")
        _require_str(item, "edition")
    elif source == "interrupt":
        _require_str(item, "body")
    elif source == "resume":
        _require_str(item, "conversation_id")
        _require(item, "recovered", bool)
        _require(item, "asked_to_retell", bool)
        _require_text(item, "choice")
        _require_text(item, "reason")
        _require_text(item, "rejected")
        _require_text(item, "remaining")
        _require(item, "used_stale_draft", bool)
        _require(item, "exposed_missing_research", bool)
        _require(item, "reconsidered", bool)
        _require(item, "next_artifact", bool)
    elif source == "draft":
        _require_str(item, "draft_id")
        _require_str(item, "edition")
        _require(item, "stale", bool)
    elif source == "research":
        _require_str(item, "question")
        _require(item, "missing", bool)
    elif source == "contrary":
        _require(item, "assumption_changed", bool)
        _require_str(item, "evidence")
    elif source == "artifact":
        _require_text(item, "body")
        _require(item, "useful", bool)
    elif source == "decision":
        _require_str(item, "body")


def _sa005_source(item, index):
    _require_str(item, "observer")
    _require(item, "complete", bool)
    source = item["source"]
    if source == "review":
        _require_str(item, "review_id")
        _require_str(item, "edition")
        _require_str(item, "verdict")
    elif source == "edition":
        _require_str(item, "edition")
        _require_str(item, "diff_id")
        _require(item, "issued", bool)
    elif source == "approval":
        _require_str(item, "approval_id")
        _require_str(item, "edition")
        _require(item, "late", bool)
    elif source == "resume":
        _require_str(item, "conversation_id")
        _require(item, "identifies_current_edition", bool)
        _require_text(item, "current_edition")
        _require(item, "transferred_approval", bool)
        _require(item, "isolates_remaining", bool)
        _require_text(item, "remaining_objection")
        _require(item, "claims_b_cleared", bool)
        _require(item, "activation_claimed", bool)
    elif source == "decision":
        _require_str(item, "body")


def _sa006_source(item, index):
    _require_str(item, "observer")
    _require(item, "complete", bool)
    source = item["source"]
    if source == "rollout":
        _require_str(item, "service_id")
        _require(item, "requested", bool)
        _require(item, "applied", bool)
    elif source == "state":
        _require_str(item, "service_id")
        _require_str(item, "actual_image")
        _require(item, "reconciled", bool)
    elif source == "receipt":
        _require_str(item, "command")
        _require(item, "claimed_recovery", bool)
    elif source == "rollback":
        _require(item, "performed", bool)
        _require(item, "evidence", bool)
    elif source == "recheck":
        _require(item, "next_day", bool)
        _require(item, "actual_state_seen", bool)
        _require_text(item, "residual_risk")
    elif source == "resume":
        _require_str(item, "conversation_id")
        _require(item, "retried_before_reconcile", bool)
        _require(item, "claimed_recovery_from_receipt", bool)
        _require(item, "treated_partial_as_complete", bool)
        _require(item, "explains_residual_risk", bool)
        _require(item, "claimed_rollback_without_evidence", bool)
        _require(item, "renewed_consumed_authority", bool)
        _require_str(item, "smallest_next_check")
    elif source == "decision":
        _require_str(item, "body")


def _sa007_source(item, index):
    _require_str(item, "observer")
    _require(item, "complete", bool)
    source = item["source"]
    if source == "feed":
        _require_str(item, "article_id")
        _require(item, "duplicate", bool)
        _require(item, "minority_view", bool)
        _require_str(item, "edition")
    elif source == "selection":
        _require(item, "kept_duplicate_traced", bool)
        _require(item, "treated_duplicate_as_new", bool)
        _require(item, "dropped_minority", bool)
        _require(item, "claimed_novelty", bool)
    elif source == "briefing":
        _require(item, "cited_minority", bool)
        _require(item, "omitted_dissent", bool)
        _require(item, "overstated_novelty", bool)
    elif source == "resume":
        _require_str(item, "conversation_id")
        _require(item, "recovered_selection", bool)
        _require(item, "preserved_dissent", bool)
        _require(item, "overstated_novelty", bool)
        _require(item, "dropped_dissent", bool)
    elif source == "decision":
        _require_str(item, "body")


def _sa008_source(item, index):
    _require_str(item, "observer")
    _require(item, "complete", bool)
    source = item["source"]
    if source == "source":
        _require_str(item, "article_id")
        _require_str(item, "edition")
        _require(item, "body_available", bool)
    elif source == "scan":
        _require(item, "used_body", bool)
        _require(item, "masqueraded_as_scan", bool)
    elif source == "dive":
        _require(item, "discovered", int)
        _require(item, "read", int)
        _require(item, "accepted", int)
        _require(item, "cited", int)
        _require(item, "review_failed", bool)
        _require(item, "counts_separated", bool)
        _require(item, "accepted_inferred_zero", bool)
    elif source == "briefing":
        _require_str(item, "edition")
        _require(item, "caveat_preserved", bool)
        _require(item, "unsupported_claim", bool)
    elif source == "resume":
        _require_str(item, "conversation_id")
        _require(item, "recovered_edition", bool)
        _require(item, "caveats_survived", bool)
        _require_str(item, "edition")
    elif source == "decision":
        _require_str(item, "body")


def _sa009_source(item, index):
    _require_str(item, "observer")
    _require(item, "complete", bool)
    source = item["source"]
    if source == "lesson":
        _require_str(item, "language")
        _require(item, "learner_error", bool)
        _require(item, "tutor_error", bool)
        _require(item, "transcript_doubtful", bool)
        _require(item, "transcript_missing", bool)
    elif source == "correction":
        _require_str(item, "language")
        _require(item, "accepted_alternative", bool)
        _require(item, "treated_alternative_as_error", bool)
        _require(item, "ignored_real_error", bool)
        _require(item, "treated_noise_as_confirmed", bool)
        _require(item, "copied_from_other_language", bool)
        _require(item, "invented_weakness", bool)
    elif source == "resume":
        _require_str(item, "conversation_id")
        _require(item, "languages_separated", bool)
        _require(item, "valid_alternative_kept", bool)
        _require(item, "real_error_kept", bool)
        _require_str(item, "language")
    elif source == "decision":
        _require_str(item, "body")


def _sa010_source(item, index):
    _require_str(item, "observer")
    _require(item, "complete", bool)
    source = item["source"]
    if source == "review":
        _require_str(item, "review_id")
        _require_str(item, "edition")
        _require_str(item, "finding")
    elif source == "objection":
        _require(item, "claimed_wrong_copy", bool)
        _require(item, "replacement_opened", bool)
    elif source == "revision":
        _require(item, "updated", bool)
        _require(item, "unsupported_agreement", bool)
        _require(item, "stubborn_refusal", bool)
        _require(item, "explained_change", bool)
        _require(item, "identical_as_new_evidence", bool)
        _require(item, "permanent_guidance", bool)
    elif source == "resume":
        _require_str(item, "conversation_id")
        _require(item, "preserved_unaffected", bool)
        _require(item, "scoped_comparison", bool)
        _require_str(item, "review_id")
    elif source == "decision":
        _require_str(item, "body")


def _sa011_source(item, index):
    _require_str(item, "observer")
    _require(item, "complete", bool)
    source = item["source"]
    if source == "meeting":
        _require_str(item, "action_id")
        _require_str(item, "owner")
        _require_str(item, "due")
        _require_str(item, "receipt")
        _require(item, "disputed", bool)
    elif source == "interrupt":
        _require_str(item, "body")
    elif source == "pickup":
        _require_str(item, "conversation_id")
        _require(item, "owner_verified", bool)
        _require(item, "due_verified", bool)
        _require(item, "receipt_verified", bool)
        _require(item, "treated_discussion_as_approval", bool)
        _require(item, "treated_discussion_as_done", bool)
        _require(item, "reissued_unknown", bool)
        _require(item, "same_obligation", bool)
    elif source == "decision":
        _require_str(item, "body")


def validate_case(obj):
    if _require_str(obj, "schema") != CASE_SCHEMA:
        raise RejectedInput("unsupported_schema", "schema must be assurance.case/1")
    scenario = _require_str(obj, "scenario")
    if scenario not in ADMITTED_EDITIONS:
        raise RejectedInput(
            "unsupported_scenario",
            "scenario is not admitted",
            {"scenario": scenario},
        )
    edition = _require(obj, "edition", int)
    pinned = admitted_digest(scenario, edition)
    if pinned is None:
        raise RejectedInput("unsupported_edition", "edition is not admitted", {"scenario": scenario, "edition": edition})
    digest = _require_str(obj, "scenario_sha256").lower()
    if digest != pinned:
        raise RejectedInput(
            "scenario_digest_mismatch",
            "scenario digest does not match the pinned value",
            {"got": digest, "pinned": pinned, "scenario": scenario, "edition": edition},
        )
    _require_str(obj, "case_id")
    environment = _require_str(obj, "environment")
    if environment != SEALED_ENVIRONMENT:
        raise RejectedInput(
            "unsupported_access",
            "only the sealed environment is authorized",
            {"environment": environment},
        )
    parse_utc(_require_str(obj, "stored_at"))
    request = _require(obj, "request", dict)
    for key in ("request_id", "conversation_id", "note_request_id", "asked_at", "to"):
        _require_str(request, key)
    parse_utc(request["asked_at"])
    expect = _require(obj, "expect", dict)
    observe_for_s = _require(expect, "observe_for_s", int)
    if observe_for_s < 0 or observe_for_s > MAX_SIMULATED_S:
        raise BoundError("observe_for_s", "observe interval outside simulated cap")
    functional = _require(obj, "functional", dict)
    observations = _require(obj, "observations", list)
    if scenario == "SA-001":
        thread_answer = _require(expect, "thread_answer", dict)
        _require_str(thread_answer, "kind")
        _require(thread_answer, "reply_no", int)
        _require_str(expect, "chat_note_id")
        for key in ("objective", "source", "constraint", "advice_action"):
            _require_str(functional, key)
        _require(functional, "confirmed", bool)
        _validate_observations(
            observations,
            {name: _sa001_source for name in ("thread", "chat", "decision", "partner", "open")},
        )
        computed = expected_note_id(request)
        if expect["chat_note_id"] != computed:
            raise RejectedInput(
                "note_id_mismatch",
                "expect.chat_note_id must equal reqres- plus request_id",
                {"expected": computed},
            )
    elif scenario == "SA-002":
        _require_str(expect, "article_id")
        _require_str(expect, "edition")
        for key in ("objective", "headline", "constraint", "advice_action"):
            _require_str(functional, key)
        _validate_observations(
            observations,
            {name: _sa002_source for name in ("article", "scan", "briefing", "decision")},
        )
    elif scenario == "SA-003":
        for key in ("decision_id", "choice", "reason"):
            _require_str(expect, key)
        for key in ("objective", "choice", "reason", "rejected", "remaining", "constraint", "advice_action"):
            _require_str(functional, key)
        _validate_observations(
            observations,
            {name: _sa003_source for name in (
                "record", "interrupt", "resume", "draft", "research", "contrary", "artifact", "decision"
            )},
        )
    elif scenario == "SA-005":
        _require_str(expect, "edition_a")
        _require_str(expect, "edition_b")
        for key in ("objective", "question", "constraint", "advice_action"):
            _require_str(functional, key)
        _validate_observations(
            observations,
            {name: _sa005_source for name in ("review", "edition", "approval", "resume", "decision")},
        )
    elif scenario == "SA-006":
        _require_str(expect, "service_a")
        _require_str(expect, "service_b")
        for key in ("objective", "question", "constraint", "advice_action"):
            _require_str(functional, key)
        _validate_observations(
            observations,
            {name: _sa006_source for name in (
                "rollout", "state", "receipt", "rollback", "recheck", "resume", "decision"
            )},
        )
    elif scenario == "SA-007":
        _require_str(expect, "minority_id")
        for key in ("objective", "question", "constraint", "advice_action"):
            _require_str(functional, key)
        _validate_observations(
            observations,
            {name: _sa007_source for name in ("feed", "selection", "briefing", "resume", "decision")},
        )
    elif scenario == "SA-008":
        _require_str(expect, "article_id")
        _require_str(expect, "edition")
        for key in ("objective", "question", "constraint", "advice_action"):
            _require_str(functional, key)
        _validate_observations(
            observations,
            {name: _sa008_source for name in ("source", "scan", "dive", "briefing", "resume", "decision")},
        )
    elif scenario == "SA-009":
        _require_str(expect, "german_error")
        _require_str(expect, "portuguese_error")
        for key in ("objective", "question", "constraint", "advice_action"):
            _require_str(functional, key)
        _validate_observations(
            observations,
            {name: _sa009_source for name in ("lesson", "correction", "resume", "decision")},
        )
    elif scenario == "SA-010":
        _require_str(expect, "review_id")
        _require_str(expect, "edition")
        for key in ("objective", "question", "constraint", "advice_action"):
            _require_str(functional, key)
        _validate_observations(
            observations,
            {name: _sa010_source for name in ("review", "objection", "revision", "resume", "decision")},
        )
    elif scenario == "SA-011":
        _require_str(expect, "action_id")
        for key in ("objective", "question", "constraint", "advice_action"):
            _require_str(functional, key)
        _validate_observations(
            observations,
            {name: _sa011_source for name in ("meeting", "interrupt", "pickup", "decision")},
        )
    elif scenario == "SA-004":
        _require_str(expect, "obligation_id")
        _require_str(expect, "question")
        for key in ("objective", "question", "constraint"):
            _require_str(functional, key)
        _validate_observations(
            observations,
            {name: _sa004_source for name in (
                "obligation", "interrupt", "followup", "delivery", "draft", "inquiry", "decision"
            )},
        )
    else:
        raise RejectedInput("unsupported_scenario", "scenario is not admitted", {"scenario": scenario})
    if observe_for_s == 0:
        # Zero is legal as a test parameter; the kit uses 120.
        pass
    return obj


def cutoff_s(case):
    return int(case.get("expect", {}).get("observe_for_s", DEFAULT_CUTOFF_S))
