"""How the direct path parks changing work. The ledger writes the slot. This does not run it.

A saved message waits, and a bare yes is armed only when it is the only one waiting.
Nothing is saved or sent until ``flow.approve``.
"""
from __future__ import annotations

import uuid

from .store import text_hash


def park(work, *, item, now, answer_s):
    """``(decision, slot or None, confirmed)``. ``confirmed`` means the slot is already a yes."""
    if not work:
        return None, None, False
    outcome = work.get("outcome")
    if outcome in ("empty", "private", "not_here"):
        return {"decision": "chat", "line": work.get("spoken") or ""}, None, False
    action = work.get("action") or {}
    text = action.get("text") or ""
    digest = action.get("text_hash") or text_hash(text)
    slot = {
        "action_id": uuid.uuid4().hex,
        "kind": "consult",
        "owner_item_id": item,
        "text": text,
        "text_hash": digest,
        "pending_id": action.get("id"),
        "created": now,
        "after": item,
        "paused": False,
        "screen": False,
        "asked_at": None,
        "expires": None,
    }
    if outcome != "saved":
        return None, None, False
    armed = work.get("pending_count", 1) == 1
    slot.update(tool="pending", state="asked" if armed else "waiting",
                asked_at=now if armed else None, expires=(now + answer_s) if armed else None,
                screen=not armed)
    decision = {"decision": "ask", "saved": True, "action_id": slot["action_id"], "kind": "consult",
                "owner_item_id": item, "text_sha256": digest,
                "line": work.get("spoken") or "Saved for your approval."}
    return decision, slot, False
