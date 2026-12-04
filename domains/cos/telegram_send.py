"""Chief of Staff's bound ``cos_send_telegram`` tool: one Telegram to the owner, on his own request (#789).

Before #789 she had a Telegram bot (the Chief of Staff bot, cos-bot and Loop R's reminders) but no tool in a chat or voice
turn that could reach it, so she told the owner on 4 Dec that no Telegram tool was available. This is that tool.

The model supplies only the text. On the host:
- his words come from the bound owner turn (origin ``owner``: his saved history turn; ``service:telegram``: the signed
  request kept against the binding), never from the model, and ``core.owner_telegram.asked`` must find his request in
  them. Meetings and turns Master Craftsman relayed are refused;
- the recipient is the owner's own chat id from host configuration; text only, at most TEXT_MAX characters;
- one send per message: the delivery is recorded before it goes, and a retry reads the record and never sends again;
- staging writes to a test file unless the host chooses the phone (``core.owner_telegram.mode``).
"""
from __future__ import annotations

import logging

from core import owner_telegram as OT
from core.canonical_json import digest

_log = logging.getLogger("cos_tools")


def delivery_id(environment: str, turn_id: str) -> str:
    return digest(f"{environment}\0cos-to-owner-telegram\0{turn_id}")[7:47]


class CosTelegramSend:
    def __init__(self, *, bindings, history, sender):
        self.bindings, self.history, self.sender = bindings, history, sender

    def serve(self, binding, op: str, args: dict) -> dict:
        """{"status": "sent" | "refused" | "unknown", "body": receipt}."""
        if op != "send" or set(args) != {"text"}:
            return _answer(OT.outcome("refused", "empty"), error="arguments_invalid")
        if binding.scope != "owner" or binding.origin == "meeting":
            return _answer({"state": "refused", "code": "not_in_a_meeting",
                            "message": "Not sent: a meeting can't send Telegrams."})
        if binding.origin not in ("owner", "service:telegram"):
            return _answer({"state": "refused", "code": "relayed_turn_refused",
                            "message": "Not sent: this turn came from Master Craftsman, not from you."})
        words = self._words(binding)
        if words is None:
            return _answer({"state": "refused", "code": "owner_words_not_found",
                            "message": "Not sent: I could not read your message, so I can't tell you asked."})
        if not OT.asked(words):
            return _answer(OT.outcome("refused", "not_asked"))
        text, refusal = OT.clean(args["text"])
        if refusal:
            return _answer(OT.outcome("refused", refusal))
        did = delivery_id(binding.environment, binding.turn_id)
        earlier = self.bindings.delivery(did)
        if earlier is not None:
            return _replay(earlier)
        if not self.bindings.claim_delivery(did, binding.turn_id, (binding.source_ref or {}).get("conversation_id")
                                            if isinstance(binding.source_ref, dict) else None):
            return _replay(self.bindings.delivery(did))
        try:
            out = self.sender.send(text, ref=f"cos:{binding.turn_id}")
        except Exception:
            _log.exception("cos telegram: outcome unknown")
            out = OT.outcome("unknown", "unknown")
        state = {"sent": "sent", "refused": "refused"}.get(out["state"], "unknown")
        receipt = {k: v for k, v in out.items() if k in ("code", "where", "message_id", "chars", "telegram_status")}
        try:
            self.bindings.finish_delivery(did, state, receipt)
        except Exception:
            _log.exception("cos telegram: receipt not recorded")
        return _answer(out)

    def _words(self, binding):
        if binding.origin == "service:telegram":
            words = self.bindings.owner_words(binding.turn_id)
            return words if isinstance(words, str) and words.strip() else None
        ref = binding.source_ref
        if not isinstance(ref, dict) or self.history is None:
            return None
        try:
            turn = self.history.turn(ref["conversation_id"], ref["turn_id"])
        except (OSError, KeyError):
            return None
        text = turn.get("user_text") if isinstance(turn, dict) else None
        return text if isinstance(text, str) and text.strip() else None


def _answer(out, error=None):
    body = dict(out)
    if error:
        body["error"] = error
    return {"status": out["state"] if out["state"] in ("sent", "refused") else "unknown", "body": body}


def _replay(row):
    receipt = (row or {}).get("receipt") or {}
    if (row or {}).get("state") == "sent":
        out = OT.outcome("refused", "already_sent", earlier=receipt.get("code"))
        if receipt.get("code") == "written":
            out["message"] = "Already written to the staging test file for this message, so not sent again."
        return _answer(out)
    if (row or {}).get("state") == "refused":
        # The first try was turned away before anything went: say why, and that a new message can ask again.
        out = OT.outcome("refused", receipt.get("code") or "telegram_refused")
        out["message"] += " Ask again in a new message to retry."
        return _answer(out)
    return _answer(OT.outcome("unknown", "unknown"))


def from_environ(environ, *, bindings, history):
    """The tool when the binding store is on (the same store that keeps one send to MC per turn), else None."""
    if bindings is None:
        return None
    return CosTelegramSend(bindings=bindings, history=history, sender=OT.from_environ(environ, partner="cos"))
