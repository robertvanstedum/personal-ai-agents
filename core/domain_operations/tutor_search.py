"""INIT-2026-0036 Language. Tutor-local Find and Open under first-save agreement §5."""
from dataclasses import asdict
import unicodedata

from core import platform_ids
from .return_context import Reference
from .partner_selection import clean

UNAVAILABLE = "Not found, or not available to you."
NARROW = "Please narrow the search with a phrase or a date."
ASK_AT_MOST = 100    # saves one search may ask the partners' hosts about; they must answer within two seconds


def _normalized(text):
    return " ".join(unicodedata.normalize("NFC", text or "").casefold().split())


def _matches(record, needle):
    req = record.request
    fields = [req.reason, req.topic, req.target, record.saved_at[:10]]
    fields.extend(t.text for t in req.turns)
    return not needle or any(needle in _normalized(clean(text)) for text in fields if text)


def clean_feedback(feedback):
    """Reapply current privacy checks to retained wording, including quoted errors."""
    if not feedback:
        return None
    return dict(summary=clean(feedback["summary"]), strengths=[clean(t) for t in feedback["strengths"]],
                corrections=[dict(c, original=clean(c["original"]), correction=clean(c["correction"]),
                                  explanation=clean(c["explanation"])) for c in feedback["corrections"]])


def _opening(record):
    req = record.request
    state = "not requested"
    if req.review_requested:
        state = "review pending"
        if record.review_outcome:
            state = record.review_outcome
        elif record.review_finished:
            state = "reviewed" if record.feedback else "review unavailable"
    reason = clean(req.reason)
    turns = [dict(asdict(t), text=clean(t.text)) for t in req.turns]
    changed = reason != req.reason or any(t["text"] != old.text for t, old in zip(turns, req.turns))
    feedback = asdict(record.feedback) if record.feedback else None
    safe_feedback = clean_feedback(feedback)
    if feedback:
        changed = changed or list(feedback["strengths"]) != safe_feedback["strengths"] or (
            feedback["summary"] != safe_feedback["summary"] or list(feedback["corrections"]) != safe_feedback["corrections"])
    return dict(reference=asdict(record.reference), partner=req.origin.partner,
                conversation_id=req.origin.conversation_id, requesting_turn=req.requesting_turn,
                saved_at=record.saved_at, reason=reason or None, cleaned=req.cleaned or changed,
                cleaned_at_save=req.cleaned, cleaned_on_read=changed,
                turns=turns, review=state, feedback=safe_feedback)


def candidates(records, body):
    """Narrow the source check to possible matches. Ordering and disclosure still require access."""
    if set(body) == {"conversation_id", "reference"}:
        ref = Reference(**body["reference"])
        platform_ids.parse(ref.platform_id, "exc")
        return [r for r in records if r.reference == ref]
    if (set(body) != {"conversation_id", "query", "which"} or not isinstance(body["query"], str)
            or len(body["query"]) > 300 or body["which"] not in ("all", "first", "latest")):
        raise ValueError("invalid search")
    needle = _normalized(body["query"])
    if not needle and body["which"] == "all":
        return []
    return [r for r in records if _matches(r, needle)]


def within_reach(matches, body):
    """The matches the hosts are asked about, and whether some were left out.

    ``matches`` is in save order. A first or latest request asks from that end.
    A search for all that is too broad asks about none and is answered NARROW.
    """
    if len(matches) <= ASK_AT_MOST or "reference" in body:
        return matches, False
    which = body["which"]
    if which == "all":
        return [], True
    return (matches[:ASK_AT_MOST] if which == "first" else matches[-ASK_AT_MOST:]), True


def search(store, caller, body):
    """Return permitted matches and records for final revalidation. Never select among ambiguous hits."""
    if set(body) == {"conversation_id", "reference"}:
        ref = Reference(**body["reference"])
        platform_ids.parse(ref.platform_id, "exc")
        record = store.lookup(caller, ref)
        if not record:
            return {"message": UNAVAILABLE}, []
        return {"exchange": _opening(record)}, [record]
    if set(body) != {"conversation_id", "query", "which"}:
        raise ValueError("invalid search")
    query, which = body["query"], body["which"]
    if not isinstance(query, str) or len(query) > 300 or which not in ("all", "first", "latest"):
        raise ValueError("invalid search")
    needle = _normalized(query)
    if not needle and which == "all":
        return {"message": "Please give a phrase or a date."}, []
    matches = [r for r in store.visible_history(caller) if _matches(r, needle)]
    if not matches:
        return {"message": UNAVAILABLE}, []
    if which != "all":
        matches = [matches[0 if which == "first" else -1]]
    if len(matches) > 10:
        return {"message": NARROW}, matches
    clues = [dict(reference=asdict(r.reference), partner=r.request.origin.partner,
                  saved_at=r.saved_at, cleaned=r.request.cleaned or r.request.reason != clean(r.request.reason),
                  reason=(clean(r.request.reason) or "")[:80] or None) for r in matches]
    return {"matches": clues, "message": "Which exchange?" if len(matches) > 1 else "Exchange found."}, matches
