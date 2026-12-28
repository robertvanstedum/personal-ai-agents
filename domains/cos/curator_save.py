"""Chief of Staff's bound ``cos_curator`` tool: one link into Curator's Library, on the owner's request in this chat.

Only a live turn the owner started in his own chat may save. Meetings, relayed turns and private chats are refused. The
call itself is checked, sent and answered by core/partner_library_save.py, which Master Craftsman's tool shares, over
Curator's signed internal receiver (core/library_intake_transport.py).

The owner takes a save back on Curator's page "Partner saves" (domains/curator/partner_saves.py).
Off unless MINIMOI_LIBRARY_INTAKE=1 for cos-scheduler, which only docker-compose.partner-curator.yml sets.
"""
import logging

from core import library_intake_transport as transport
from core import partner_library_save as saving
from core.partner_library_save import need

_log = logging.getLogger("cos_tools")


class CosCuratorSave:
    def __init__(self, *, profile, history, send=transport.send):
        self.profile, self.history, self.send = profile, history, send

    def serve(self, binding, operation, args, *, live):
        """``live()`` holds the turn open, or raises when it has ended. Returns the listener's answer fields."""
        try:
            value, shown = self._request(binding, operation, args)
        except saving.Refused as refusal:
            return dict(status="refused", code=refusal.code, message=refusal.message)
        except Exception as error:
            _log.warning("curator save could not be checked (%s)", type(error).__name__)
            return dict(status="refused", code=saving.UNREADABLE[0], message=saving.UNREADABLE[1])
        with live():
            pass
        return saving.answer(value, shown, saving.deliver(self.send, self.profile, value))

    def _request(self, binding, operation, args):
        need(operation == "save" and set(args) <= saving.FIELDS and "url" in args, "arguments_invalid",
             "Use operation save with url, and if you can title and reason_quote.")
        need((binding.origin, binding.scope) == ("owner", "owner") and not binding.read_only
             and binding.agent_entry == "cos-agent-a", "scope_denied",
             "Only the owner's own request in his chat with you can save to Curator.")
        ref = binding.source_ref or {}
        conversation, asking = ref.get("conversation_id"), ref.get("turn_id")
        meta = self.history.conversation(conversation)
        turns = self.history.all_turns(conversation)
        need(bool(meta) and asking in turns, "source_unavailable", "This conversation could not be read.")
        need(meta.get("private") is False, "private_chat", "This is a private chat, so its links are not saved.")
        now = turns[asking]
        earlier = sorted((t for t in turns.values() if t["seq"] < now["seq"]), key=lambda t: -t["seq"])[:saving.BACK]
        return saving.request(self.profile, "cos", conversation, asking, args, now=now.get("user_text"),
                              earlier=[(his, t.get(k)) for t in earlier for his, k in ((True, "user_text"), (False, "reply_text"))],
                              test=bool(meta.get("uat")))


def from_environ(environ, *, history):
    """The tool, or None while Curator's receiver is not switched on for this service. Never raises."""
    if environ.get("MINIMOI_LIBRARY_INTAKE") != "1":
        return None
    if history is None:
        _log.warning("saving to Curator stays off: the conversation store is missing")
        return None
    try:
        return CosCuratorSave(profile=transport.configured(environ), history=history)
    except Exception as error:
        _log.warning("saving to Curator stays off (%s)", error.args[0] if error.args and isinstance(error, ValueError) else type(error).__name__)
        return None
