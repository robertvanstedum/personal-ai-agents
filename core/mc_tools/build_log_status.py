"""Master Craftsman's Build Log status change: the card's words and the apply step (GitHub issue 950, and part 2 of 882).

MC proposes moving one Build Log item to cancelled, superseded or deferred (tool minimoi_build_log_set_status,
core/mc_tools/service.py). The platform shows the owner the item's number, title, current status, the new status and
MC's note, and core/mc_tools/proposals.py calls ``applier(...)`` only after the owner's yes that names the proposal's
code. Nothing here reads model text: the applier works from the proposal row the owner approved.
"""
from __future__ import annotations

import logging

_log = logging.getLogger("mc_tools")

# The only statuses this path may set. The tool's schema says the same; the applier checks again because the row it is
# handed came from the database, not from the schema.
STATUSES = ("cancelled", "superseded", "deferred")

# Why an approved change was not made, in the owner's words. Each one means the Build Log was left as it was.
REFUSALS = {
    "item_changed": "the item changed after the card was made (its words or its status), so the card no longer "
                    "describes it",
    "no_such_item": "there is no such item on the Build Log now",
    "already_that_status": "it already has that status",
    "status_not_allowed": "only cancelled, superseded or deferred can be set this way",
    "build_log_unreadable": "the Build Log could not be read",
    "build_log_busy": "the Build Log was busy with another save",
    "build_log_refused": "the Build Log refused the save",
}


def find(store, item_id):
    """The stored item with this number, or None. Raises what the store raises when the Build Log can't be read."""
    return next((i for i in store.read_items() if isinstance(i, dict) and i.get("id") == item_id), None)


def card_words(payload) -> str:
    """What the owner approves, word for word: the item's number, title, current status, the new status and the note."""
    return (f"Change the status of Build Log item #{payload['item_id']}?\n"
            f"Title: {payload.get('title') or '(no title)'}\n"
            f"Status now: {payload.get('from_status') or '(none)'}\n"
            f"New status: {payload['status']}\n"
            f"Note: {payload['note']}")


def comment_text(payload, code) -> str:
    """The comment kept on the item. A status Save keeps a reason only for blocked and rework, so the note would
    otherwise be nowhere on the item. It names who proposed and who approved, because the store signs a comment with the
    owner's name alone."""
    return (f"Status set to {payload['status']} (was {payload.get('from_status') or 'none'}), proposed by Master Craftsman "
            f"and approved by the owner as proposal {code}. Note: {payload['note']}")


def applier(store, *, principal: str):
    """``set_status(proposal) -> (state, detail)`` over the live Build Log store, for ToolProposals.

    state is ``set`` (saved and read back with the new status), ``refused`` (nothing was changed; detail["reason"] is a
    REFUSALS key) or ``unknown`` (a save was sent and its outcome can't be confirmed). It guarantees one status Save at
    most per proposal: the store's idempotency key comes from the proposal's operation id. It refuses an item whose
    words or status are no longer the ones on the card. A caller must not retry an ``unknown``, and must not read
    ``set`` as "the note is on the item": detail["note_kept"] says whether the comment was saved too."""
    from domains.guild import queue_store as qs

    def set_status(proposal):
        pay, key = proposal["payload"], str(proposal["operation_id"]).replace("-", "")
        item_id, to = pay["item_id"], pay["status"]
        if to not in STATUSES:
            return "refused", {"reason": "status_not_allowed"}
        try:
            item = find(store, item_id)
        except Exception:
            _log.exception("mc build log status: the Build Log could not be read before the save")
            return "refused", {"reason": "build_log_unreadable"}
        if item is None:
            return "refused", {"reason": "no_such_item"}
        # The revision covers the item's words; a status move leaves it alone, so the status on the card is checked too.
        if qs.content_digest(item) != pay["revision"] or item.get("status") != pay.get("from_status"):
            return "refused", {"reason": "item_changed", "status_now": item.get("status")}
        try:
            # The store compares the whole item, so a change between the read above and this Save is a conflict.
            saved = store.save_status(item_id, to, expect_item_digest=qs.item_digest(item), principal=principal,
                                      note=pay["note"], via="mc", idempotency_key=key + "-status")
        except Exception:
            _log.exception("mc build log status: save outcome unknown")
            return "unknown", {}
        if saved.result == qs.UNCERTAIN:
            return "unknown", {"result": saved.result}
        if not saved.ok:
            reason = {qs.CONFLICT: "item_changed", qs.NOT_FOUND: "no_such_item", qs.UNCHANGED: "already_that_status",
                      qs.BUSY: "build_log_busy"}.get(saved.result, "build_log_refused")
            return "refused", {"reason": reason, "result": saved.result}
        try:
            after = find(store, item_id)
        except Exception:
            _log.exception("mc build log status: read-back failed")
            after = None
        if after is None or after.get("status") != to:
            return "unknown", {"result": saved.result}
        note_kept = False
        try:
            kept = store.add_comment(item_id, comment_text(pay, proposal.get("code")),
                                     expect_item_digest=qs.item_digest(after), principal=principal, via="mc",
                                     idempotency_key=key + "-note")
            note_kept = bool(kept.ok)
        except Exception:
            _log.exception("mc build log status: the note could not be kept as a comment")
        return "set", {"from_status": pay.get("from_status"), "note_kept": note_kept, "store_receipt": saved.receipt_id}

    return set_status
