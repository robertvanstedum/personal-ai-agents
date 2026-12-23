"""One optional ability of a partner adapter: add a line to a reply that is already being written.

Serves the in-flight notes build spec (specs/in-flight-notes.md, section 6), which
implements SPEC_CONFER_INFLIGHT_NOTES v0.6 section 3 item 4 and Spec 770 rule 12 as amended on 23 December 2026.

The ability is stated in MiniMoi's own terms and names no runtime. An adapter that can do it defines

    add_line_to_running_reply(*, conversation: str, request_id: str, text: str) -> bool

and returns True only when its runtime has accepted the line into the reply now being written for that conversation.
No adapter defines it yet. Both leads call ``offer`` when the owner sends a line during a reply, so switching the
ability on later for one runtime or model needs no change to the page or to the rules: where it is absent, refused or
fails, the line is held and sent when the reply ends, which is what happens everywhere today.
"""
from __future__ import annotations

ABILITY = "add_line_to_running_reply"
TAKEN, HELD = "taken", "held"


def offer(adapter, *, conversation: str, request_id: str, text: str, record=None) -> str:
    """Offer the owner's line to the running reply. Returns TAKEN or HELD, and never raises.

    Guarantees: HELD unless the adapter defines the ability, a ``record`` step was given, the adapter returned
    exactly True, and ``record()`` then completed. ``record`` is the lead's own step that puts the line on the
    running turn's record and takes it out of the waiting lines; without one a taken line would be answered a second
    time when the reply ends, so the adapter is not even asked. Neither lead passes one yet.

    Refuses nothing, and grants nothing: a line is never an approval, whichever way it reaches the partner.

    A caller must not assume a HELD line was not seen by the runtime. If the adapter accepted it and ``record``
    failed, the line stays waiting and is sent again at the end: it may be read twice, it is never lost.
    """
    add = getattr(adapter, ABILITY, None)
    if not callable(add) or record is None:
        return HELD
    try:
        if add(conversation=conversation, request_id=request_id, text=text) is not True:
            return HELD
        record()
    except Exception:
        return HELD
    return TAKEN
