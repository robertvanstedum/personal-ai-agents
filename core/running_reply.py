"""One optional ability of a partner adapter: add a line to a reply that is already being written.

Serves the in-flight notes build spec (specs/in-flight-notes.md, section 8), which implements
SPEC_CONFER_INFLIGHT_NOTES v0.8 section 4, item 4 and Spec 770 rule 12 as amended on 23 December 2026.

The ability is stated in MiniMoi's own terms and names no runtime. An adapter that can do it defines

    add_line_to_running_reply(*, conversation: str, turn_id: str, request_id: str, text: str) -> str
    running_reply_outcome(*, conversation: str, turn_id: str, request_id: str) -> str

Both return ACCEPTED, DECLINED or UNKNOWN for that line and that running turn:

- ACCEPTED: the runtime took the line into the reply it is writing for that turn.
- DECLINED: it definitely did not. The line stays held and is sent when the reply ends.
- UNKNOWN: it cannot say. Anything else an adapter returns, and any error it raises, is UNKNOWN: a lost
  acknowledgement is not a refusal.

A line with an unknown outcome is never sent again by the platform until the outcome is settled (``settle``). So is
a line the runtime accepted whose record could not be written here. Only DECLINED permits another attempt.

No adapter defines the ability, and neither lead passes the steps ``offer`` needs, so it is dormant: every line is
held and sent when the reply ends. Switching it on is step E of v0.8 and needs the owner's word.
"""
from __future__ import annotations

ABILITY = "add_line_to_running_reply"
OUTCOME = "running_reply_outcome"
ACCEPTED, DECLINED, UNKNOWN = "accepted", "declined", "unknown"
TAKEN, HELD, RECONCILE = "taken", "held", "reconcile"


def _answer(call, **named) -> str:
    try:
        said = call(**named)
    except Exception:
        return UNKNOWN
    return said if said in (ACCEPTED, DECLINED) else UNKNOWN


def offer(adapter, *, conversation: str, request_id: str, text: str, turn_id: str | None = None,
          record=None, block=None, release=None) -> str:
    """Offer the owner's line to the running reply. Returns TAKEN, HELD or RECONCILE, and never raises.

    The lead passes three steps of its own:
    ``block()`` stops the held line from being sent automatically; ``record()`` lists the line on the running turn
    and takes it out of the held lines; ``release()`` lifts the block again.

    Guarantees:
    - The adapter is asked only when it defines the ability and ``turn_id`` and all three steps were given.
      Otherwise HELD, with nothing sent anywhere. Neither lead passes them yet.
    - ``block()`` runs before the adapter is asked. If it fails, the adapter is not asked and the answer is HELD:
      a line is never handed over unless its automatic delivery was stopped first.
    - TAKEN only when the adapter answered ACCEPTED and ``record()`` then completed.
    - HELD after DECLINED once ``release()`` completed: confirmed not delivered, held for ordinary delivery.
    - RECONCILE in every other case: UNKNOWN, ACCEPTED with a failed ``record()``, DECLINED with a failed
      ``release()``. The line stays blocked. It may have been read, so the platform does not send it again until
      ``settle`` says what happened.

    Grants nothing: a line is never an approval, whichever way it reaches the partner. The caller sorts the line
    first and offers only conversation.
    """
    add = getattr(adapter, ABILITY, None)
    if not callable(add) or not turn_id or record is None or block is None or release is None:
        return HELD
    try:
        block()
    except Exception:
        return HELD
    said = _answer(add, conversation=conversation, turn_id=turn_id, request_id=request_id, text=text)
    try:
        if said == ACCEPTED:
            record()
            return TAKEN
        if said == DECLINED:
            release()
            return HELD
    except Exception:
        return RECONCILE
    return RECONCILE


def settle(adapter, *, conversation: str, turn_id: str, request_id: str, record, release) -> str:
    """Settle a line left at RECONCILE by asking the adapter what happened to it. Returns TAKEN, HELD or RECONCILE.

    ACCEPTED: ``record()`` lists the line on the turn that took it; TAKEN once that completed, else still
    RECONCILE. DECLINED: ``release()`` lifts the block and the line is held for ordinary delivery; HELD once that
    completed. UNKNOWN, an adapter without the question, or a failed step: RECONCILE, and nothing changes. Never
    raises, and never sends the line anywhere."""
    ask = getattr(adapter, OUTCOME, None)
    if not callable(ask):
        return RECONCILE
    said = _answer(ask, conversation=conversation, turn_id=turn_id, request_id=request_id)
    try:
        if said == ACCEPTED:
            record()
            return TAKEN
        if said == DECLINED:
            release()
            return HELD
    except Exception:
        return RECONCILE
    return RECONCILE
