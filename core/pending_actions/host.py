"""The direct-path adapter's calls into the store. The ledger decides. This records."""
from __future__ import annotations

from . import flow


def consider(store, *, conversation, partner, owner, text, private, request_id=None):
    if not conversation:
        return None
    if store is None:
        from .classify import classify
        if classify(text) is None and not private:
            return None
        if private:
            return {"outcome": "private", "spoken": flow.PRIVATE_LINE, "handled": True}
        return {"outcome": "empty", "spoken": "I could not save that for approval. Nothing was done.", "handled": True}
    return flow.consider(store, conversation=conversation, partner=partner, owner=owner, text=text,
                         private=private, source="voice", request_id=request_id)


def take_spoken(store, *, conversation, owner, text):
    if store is None or not conversation:
        return None
    return flow.take_spoken(store, conversation=conversation, text=text, window_open=False, owner=owner)


def pending_count(store, conversation) -> int:
    if store is None or not conversation:
        return 0
    return store.pending_count(conversation)


def finish(store, slot, *, conversation, sender=None) -> dict:
    action_id = (slot or {}).get("pending_id")
    if store is None or not conversation or not action_id:
        return {"ok": False, "outcome": "gone", "spoken": flow.GONE_LINE}
    result = flow.approve(store, conversation, action_id, sender=sender)
    return {"ok": result.get("outcome") != "gone", "outcome": result.get("outcome"),
            "spoken": result.get("spoken") or "", "receipt": result.get("receipt")}


def keep_reply(store, slot, answer, *, conversation) -> None:
    action_id = (slot or {}).get("pending_id")
    text = ""
    if isinstance(answer, dict):
        text = answer.get("draft_text") or ""
        if not text and answer.get("outcome") == "done":
            text = ""
    if store is None or not conversation or not action_id or not str(text).strip():
        return
    flow.keep_draft(store, conversation, action_id, str(text).strip())
