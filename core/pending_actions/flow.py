"""Save, approve, change, and drop. Approval is the only door that may start the work.

A platform send runs when a sender is given. A draft is accepted and marked to run
when the runtime is free, unless the caller passes the executor that performs that
one approved text. A second approval does not call either one again.
"""
from __future__ import annotations

from .classify import classify
from .store import present
from .words import parse

EMPTY_LINE = "Say the sentence you want sent. Nothing was saved."
PRIVATE_LINE = "This conversation does not keep an action."
SAVED_LINE = "Saved for your approval."
SENT_LINE = "That's sent."
GONE_LINE = "That is no longer waiting. Nothing was done."
RUNS_NEXT_LINE = "Approved. It runs next."
IGNORED_LINE = ""


def consider(store, *, conversation: str, partner: str, owner: str, text: str,
             private: bool = False, source: str = "voice", request_id: str | None = None):
    """The deciding step. None means ordinary talk: nothing is written."""
    if private or _private_conversation(conversation):
        return {"outcome": "private", "spoken": PRIVATE_LINE, "handled": True}
    reading = classify(text)
    if reading is None:
        return None
    if reading.kind == "empty":
        return {"outcome": "empty", "spoken": EMPTY_LINE, "handled": True}
    row = store.save(conversation=conversation, owner=owner, kind=reading.kind, text=reading.text,
                     addressee=reading.addressee, source=source, request_id=request_id,
                     preparing=reading.kind == "draft")
    return {"outcome": "draft" if reading.kind == "draft" else "saved", "action": present(row, full=True),
            "pending_count": store.pending_count(conversation), "spoken": SAVED_LINE, "handled": True}


def _private_conversation(conversation: str) -> bool:
    """Master Craftsman's private sitting, and a conversation id that says private."""
    if not isinstance(conversation, str):
        return False
    if conversation.startswith("private:"):
        return True
    return False


def keep_draft(store, conversation: str, action_id: str, text: str):
    """The draft was written. Saving it still waits. The shown text becomes this text."""
    row = store.replace_text(conversation, action_id, text, preparing=False)
    if row is None:
        return {"outcome": "gone", "spoken": GONE_LINE, "handled": True}
    return {"outcome": "saved", "action": present(row, full=True), "spoken": SAVED_LINE, "handled": True}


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
        kept = store.get(conversation, action_id) or row
        return {"handled": True, "outcome": "runs_next", "spoken": RUNS_NEXT_LINE, "sent": False,
                "action": present(kept)}
    if sender is None:
        kept = store.get(conversation, action_id) or row
        return {"handled": True, "outcome": "approved", "spoken": "Approved. It was not sent.", "sent": False,
                "action": present(kept)}
    return _send(store, conversation, row, sender, draft=row.get("kind") == "draft")


def _sender_runs_draft(sender) -> bool:
    return getattr(sender, "runs_drafts", False) is True


def _send(store, conversation, row, sender, *, draft=False) -> dict:
    try:
        receipt = sender(row)
    except Exception:
        receipt = None
    if not receipt:
        if draft:
            return {"handled": True, "outcome": "runs_next", "spoken": RUNS_NEXT_LINE, "sent": False,
                    "action": present(store.get(conversation, row["id"]) or row)}
        kept = store.get(conversation, row["id"]) or row
        return {"handled": True, "outcome": "approved", "spoken": "Approved. It was not sent.", "sent": False,
                "action": present(kept)}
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
    if made is None or made.get("outcome") == "private":
        # The correction is the new action. Its kind stays what the old one was.
        row = store.save(conversation=conversation, owner=owner, kind=old.get("kind") or "send", text=text,
                         addressee=old.get("addressee"), source=source, preparing=old.get("kind") == "draft")
        return {"handled": True, "outcome": "saved", "replaced": old["id"], "action": present(row, full=True),
                "spoken": SAVED_LINE}
    made["replaced"] = old["id"]
    return made


def spoken_yes_allowed(*, window_open: bool, pending_count: int) -> bool:
    """A bare spoken yes approves only inside the answer window, and only when one action is waiting."""
    return window_open is True and pending_count == 1


def take_reply(store, *, conversation: str, text: str, latest_is_action: bool, owner: str,
               sender=None, source: str = "chat") -> dict:
    """Typed words. A bare yes counts only when that action is the last thing in the chat."""
    parsed = parse(text)
    if parsed is None:
        return {"handled": False}
    op, arg = parsed
    if op == "yes":
        if not latest_is_action or store.pending_count(conversation) != 1:
            return {"handled": True, "outcome": "ignored", "spoken": IGNORED_LINE}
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
        if len(waiting) > 1:
            return {"handled": True, "outcome": "ignored", "spoken": IGNORED_LINE, "ran": False, "sent": False}
        if len(waiting) == 0:
            return {"handled": True, "outcome": "gone", "spoken": GONE_LINE, "sent": False, "ran": False}
        return approve(store, conversation, waiting[0]["id"], sender=sender) | {"ran": True}
    if op == "approve_all":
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
            return {"handled": True, "outcome": "gone", "spoken": GONE_LINE, "ran": False}
        return approve(store, conversation, found["id"], sender=sender) | {"ran": True}
    if op == "drop":
        if len(waiting) != 1:
            return {"handled": True, "outcome": "ignored", "spoken": IGNORED_LINE, "ran": False}
        return drop(store, conversation, waiting[0]["id"]) | {"ran": True}
    if op == "change":
        return change(store, conversation, arg or "", owner=owner, source=source) | {"ran": True}
    return {"handled": False}


def apply_spoken_yes(store, *, conversation: str, window_open: bool, sender=None) -> dict:
    """The answer window's bare yes. Outside it, or with two waiting, nothing runs."""
    count = store.pending_count(conversation)
    if not spoken_yes_allowed(window_open=window_open, pending_count=count):
        return {"handled": True, "outcome": "ignored", "spoken": IGNORED_LINE, "sent": False}
    return approve(store, conversation, store.pending(conversation)[0]["id"], sender=sender)
