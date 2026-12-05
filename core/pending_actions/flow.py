"""Save, approve, change, and drop. Approval is the only door that may start the work.

A platform send runs when a sender is given. A draft is accepted and marked to run
when the runtime is free, unless the caller passes the executor that performs that
one approved text. A second approval does not call either one again.
"""
from __future__ import annotations

import logging

from .classify import classify, saved_line
from .store import present
from .words import parse

log = logging.getLogger("pending_actions")

EMPTY_LINE = "Say the sentence you want sent. Nothing was saved."
PRIVATE_LINE = "This conversation does not keep an action."
SAVED_LINE = "Saved for your approval."
SENT_LINE = "That's sent."
GONE_LINE = "That is no longer waiting. Nothing was done."
RUNS_NEXT_LINE = "Approved. It runs next."
IGNORED_LINE = ""
NOT_SENT_LINE = "It was not sent. It is still waiting."
NOT_HERE_LINE = "Master Craftsman sends messages to those agents. Nothing was saved here."


def consider(store, *, conversation: str, partner: str, owner: str, text: str,
             private: bool = False, source: str = "voice", request_id: str | None = None):
    """The deciding step. None means ordinary talk: nothing is written."""
    if private or _private_conversation(conversation):
        return {"outcome": "private", "spoken": PRIVATE_LINE, "handled": True}
    reading = classify(text)
    if reading is None:
        from .classify import unrecognised_send
        reading = unrecognised_send(text)
    if reading is None:
        return None
    if reading.kind == "empty":
        return {"outcome": "empty", "spoken": EMPTY_LINE, "handled": True}
    if reading.kind == "send" and partner == "cos":
        # She has no sender. Saving the message would use it up on approval.
        return {"outcome": "not_here", "spoken": NOT_HERE_LINE, "handled": True}
    if reading.kind == "draft":
        # A ticket or a document stays on the path that already works. Slice 1 does not park one.
        return None
    row = store.save(conversation=conversation, owner=owner, kind=reading.kind, text=reading.text,
                     addressee=reading.addressee, source=source, request_id=request_id,
                     preparing=reading.kind == "draft")
    spoken = saved_line(reading.addressee, reading.text) if reading.addressee else SAVED_LINE
    return {"outcome": "draft" if reading.kind == "draft" else "saved", "action": present(row, full=True),
            "pending_count": store.pending_count(conversation), "spoken": spoken, "handled": True}


def _private_conversation(conversation: str) -> bool:
    """Master Craftsman's private sitting, and a conversation id that says private."""
    if not isinstance(conversation, str):
        return False
    if conversation.startswith("private:"):
        return True
    return False


def listing(store, conversation: str) -> dict:
    rows = store.pending(conversation)
    return {"items": [present(row, full=False) for row in rows], "count": len(rows)}


def read_action(store, conversation: str, action_id: str) -> dict | None:
    row = store.get(conversation, action_id)
    if row is None:
        return None
    return present(row, full=True)


def approve(store, conversation: str, action_id: str, *, sender=None, expected_hash: str | None = None) -> dict:
    """Approve this id and this text. ``sender`` is called only the first time, and only then."""
    row, fresh = store.claim(conversation, action_id, expected_hash=expected_hash)
    if row is None:
        return {"handled": True, "outcome": "gone", "spoken": GONE_LINE, "sent": False}
    if row.get("mismatch"):
        return {"handled": True, "outcome": "mismatch", "spoken": GONE_LINE, "sent": False, "action": present(row)}
    if not fresh:
        return {"handled": True, "outcome": "gone", "spoken": GONE_LINE, "sent": False, "action": present(row)}
    if row.get("kind") == "draft" and not _sender_runs_draft(sender):
        # Nothing in this slice runs a draft. Put it back so the approval is not used up.
        log.error("pending action %s is a draft and has no executor; left waiting", action_id)
        return _unsent(store, conversation, row)
    if sender is None:
        log.error("pending action %s was approved and has no sender; left waiting", action_id)
        return _unsent(store, conversation, row)
    return _send(store, conversation, row, sender, draft=row.get("kind") == "draft")


def _sender_runs_draft(sender) -> bool:
    return getattr(sender, "runs_drafts", False) is True


def _unsent(store, conversation, row) -> dict:
    """The send did not happen. The action is pending again, so a later approval can try."""
    store.release(conversation, row["id"])
    kept = store.get(conversation, row["id"]) or row
    return {"handled": True, "outcome": "waiting", "spoken": NOT_SENT_LINE, "sent": False,
            "action": present(kept)}


def _refused(receipt) -> str | None:
    """A sender's refusal. The row is not marked sent, and this line is spoken."""
    if not isinstance(receipt, dict) or receipt.get("refused") is not True:
        return None
    spoken = receipt.get("spoken")
    if isinstance(spoken, str) and spoken.strip():
        return spoken
    return NOT_SENT_LINE


def _send(store, conversation, row, sender, *, draft=False) -> dict:
    try:
        receipt = sender(row)
    except Exception:
        log.exception("pending action %s was not sent", row.get("id"))
        receipt = None
    refused = _refused(receipt)
    if refused is not None:
        log.error("pending action %s was not sent to the managed helper; left waiting", row.get("id"))
        released = _unsent(store, conversation, row)
        released["spoken"] = refused
        return released
    if not receipt:
        if not draft:
            log.error("pending action %s was not sent; left waiting", row.get("id"))
        return _unsent(store, conversation, row)
    done = store.mark(conversation, row["id"], "done", receipt=receipt)
    return {"handled": True, "outcome": "done", "spoken": SENT_LINE, "sent": True, "receipt": receipt,
            "action": present(done or row)}


def drop(store, conversation: str, action_id: str) -> dict:
    row = store.drop(conversation, action_id)
    if row is None or row.get("state") not in ("dropped", "done", "gone"):
        return {"handled": True, "outcome": "gone", "spoken": GONE_LINE}
    return {"handled": True, "outcome": "dropped", "spoken": "Dropped. Nothing was done.", "action": present(row)}


def change(store, conversation: str, text: str, *, owner: str, source: str = "chat") -> dict:
    """Drop the one pending action and save the new words. The old id cannot be approved."""
    waiting = store.pending(conversation)
    if len(waiting) != 1:
        return {"handled": True, "outcome": "ignored", "spoken": IGNORED_LINE}
    old = waiting[0]
    made = consider(store, conversation=conversation, partner=store.partner, owner=owner, text=text, source=source)
    if made is not None and made.get("outcome") == "empty":
        return made
    store.drop(conversation, old["id"])
    # not_here is Chief of Staff refusing a new message. This row already exists, so the correction is saved.
    if made is None or made.get("outcome") in ("private", "not_here"):
        reading = classify(text)
        exact = reading.text if reading is not None and reading.kind == "send" else text
        who = reading.addressee if reading is not None and reading.kind == "send" else old.get("addressee")
        row = store.save(conversation=conversation, owner=owner, kind=old.get("kind") or "send", text=exact,
                         addressee=who, source=source, preparing=old.get("kind") == "draft")
        spoken = saved_line(who, exact) if who else SAVED_LINE
        return {"handled": True, "outcome": "saved", "replaced": old["id"], "action": present(row, full=True),
                "spoken": spoken}
    made["replaced"] = old["id"]
    return made


def spoken_yes_allowed(*, window_open: bool, pending_count: int) -> bool:
    """A bare spoken yes approves only inside the answer window, and only when one action is waiting."""
    return window_open is True and pending_count == 1


def take_reply(store, *, conversation: str, text: str, is_latest: bool, owner: str,
               sender=None, source: str = "chat") -> dict:
    """Typed words. A bare yes counts only when that action is the last thing in the chat."""
    parsed = parse(text)
    if parsed is None:
        return {"handled": False}
    op, arg = parsed
    if op == "yes":
        # Not taken: the words go on as an ordinary message. The page must not swallow them.
        if not is_latest or store.pending_count(conversation) != 1:
            return {"handled": False, "outcome": "ignored", "spoken": IGNORED_LINE, "sent": False}
        return approve(store, conversation, store.pending(conversation)[0]["id"], sender=sender)
    return _words(store, conversation, op, arg, owner=owner, sender=sender, source=source)


def take_spoken(store, *, conversation: str, text: str, window_open: bool, owner: str, sender=None) -> dict | None:
    """Spoken approval words other than the bare yes the answer window already hears.

    Returns None when the words are not an approval, so the call stays ordinary talk.
    A bare yes returns None here: the window is the only place it counts.
    """
    del window_open  # a bare yes is the only approval the answer window limits; these words are not that yes
    parsed = parse(text)
    if parsed is None or parsed[0] == "yes":
        return None
    op, arg = parsed
    return _words(store, conversation, op, arg, owner=owner, sender=sender, source="voice")


def _words(store, conversation, op, arg, *, owner, sender, source) -> dict:
    waiting = store.pending(conversation)
    if op == "approved":
        if len(waiting) != 1:
            # Nothing was approved. "gone" when nothing is waiting, so the chat can say so
            # and still deliver the words. Two waiting is ignored, and the words go on.
            outcome = "ignored" if len(waiting) > 1 else "gone"
            return {"handled": False, "outcome": outcome, "spoken": IGNORED_LINE if outcome == "ignored" else GONE_LINE,
                    "ran": False, "sent": False}
        return approve(store, conversation, waiting[0]["id"], sender=sender) | {"ran": True}
    if op == "approve_all":
        if not waiting:
            return {"handled": False, "outcome": "gone", "spoken": GONE_LINE, "ran": False, "sent": False}
        results = [approve(store, conversation, row["id"], sender=sender) for row in waiting]
        sent = [item for item in results if item.get("sent")]
        waiting_runtime = [item for item in results if item.get("outcome") == "runs_next"]
        return {"handled": True, "outcome": "approved", "spoken": SAVED_LINE if not results else "Approved.",
                "results": results, "ran": bool(results), "runs_next": bool(waiting_runtime), "sent": bool(sent)}
    if op == "approve_named":
        found = store.find_addressee(conversation, arg or "")
        if len(found) != 1:
            return {"handled": True, "outcome": "ignored", "spoken": IGNORED_LINE, "ran": False}
        return approve(store, conversation, found[0]["id"], sender=sender) | {"ran": True}
    if op == "alias":
        found = store.find_wrapped(conversation, arg or "")
        if found is None:
            # "yes S-XXXX" still belongs to the send card, or to her existing code.
            return {"handled": False, "outcome": "gone", "spoken": GONE_LINE, "ran": False, "sent": False}
        return approve(store, conversation, found["id"], sender=sender) | {"ran": True}
    if op == "drop":
        if len(waiting) != 1:
            return {"handled": False, "outcome": "ignored", "spoken": IGNORED_LINE, "ran": False, "sent": False}
        return drop(store, conversation, waiting[0]["id"]) | {"ran": True}
    if op == "change":
        return change(store, conversation, arg or "", owner=owner, source=source) | {"ran": True}
    return {"handled": False}


def owner_latest(store, conversation: str) -> bool:
    """The one pending action is the last thing in the chat. The page's flag is not used."""
    rows = store.pending(conversation)
    if len(rows) != 1:
        return False
    return store.is_latest(conversation, rows[0])


def apply_spoken_yes(store, *, conversation: str, window_open: bool, sender=None) -> dict:
    """The answer window's bare yes. Outside it, or with two waiting, nothing runs."""
    count = store.pending_count(conversation)
    if not spoken_yes_allowed(window_open=window_open, pending_count=count):
        return {"handled": True, "outcome": "ignored", "spoken": IGNORED_LINE, "sent": False}
    return approve(store, conversation, store.pending(conversation)[0]["id"], sender=sender)
