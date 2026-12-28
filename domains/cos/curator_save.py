"""Chief of Staff's bound ``cos_curator`` tool: one link into Curator's Library, on the owner's request in this chat.

The model gives the link, a title and a quote of the owner's reason. On the host:
- only a live turn the owner started in his own chat may save. Meetings, relayed turns and private chats are refused;
- the reason is the owner's own words: the quote must stand in his message or in an earlier one of this chat;
- where the link came from (his message, this chat, or her own search) goes back with the answer, so she can show it;
- the call goes to Curator's signed internal receiver (core/library_intake_transport.py). The same call in the same
  message is one save, however often it is sent. Curator fetches nothing from the link.

The owner takes a save back on Curator's page "Partner saves" (domains/curator/partner_saves.py).
Off unless MINIMOI_LIBRARY_INTAKE=1 for cos-scheduler, which only docker-compose.partner-curator.yml sets.
"""
import hashlib
import logging
from urllib.parse import urlsplit

from core import library_intake_transport as transport
from core.domain_operations.partner_selection import clean

_log = logging.getLogger("cos_tools")
_BACK = 40          # earlier turns of this chat looked at
_FIELDS = {"url", "title", "reason_quote"}
NOTHING = " Nothing was saved."


class _Refused(ValueError):
    def __init__(self, code, message):
        super().__init__(code)
        self.code, self.message = code, message


def _need(ok, code, message):
    if not ok:
        raise _Refused(code, message + NOTHING)


def _line(value, limit):
    return isinstance(value, str) and bool(value.strip()) and len(value) <= limit and not any(ord(c) < 32 for c in value)


def _link(value):
    try:
        parts = urlsplit(value)
        parts.port
        return (_line(value, 3000) and " " not in value and parts.scheme.lower() in ("http", "https") and bool(parts.hostname)
                and not parts.username and not parts.password)
    except (TypeError, ValueError, AttributeError):
        return False


class CosCuratorSave:
    def __init__(self, *, profile, history, send=transport.send):
        self.profile, self.history, self.send = profile, history, send

    def serve(self, binding, operation, args, *, live):
        """``live()`` holds the turn open, or raises when it has ended. Returns the listener's answer fields."""
        try:
            value, shown = self._request(binding, operation, args)
        except _Refused as refusal:
            return dict(status="refused", code=refusal.code, message=refusal.message)
        except Exception as error:
            _log.warning("curator save could not be checked (%s)", type(error).__name__)
            return dict(status="refused", code="source_unavailable",
                        message="This conversation could not be read." + NOTHING)
        with live():
            pass
        receipt = None
        for _attempt in range(2):           # the same operation, so a lost answer never makes a second save
            try:
                receipt = self.send(self.profile, value)
                break
            except transport.IntakeTransportUnconfirmed:
                continue
        if receipt is None:
            return dict(status="unknown", code="curator_unconfirmed",
                        message="Curator did not confirm the save, so it is not known whether the link was saved. "
                                "Tell the owner to look in Curator's Library.")
        already = receipt.get("result") == "already_saved_attached"
        message = ("This link was already in Curator's Library. The owner's reason was added to it."
                   if already and value["comment"] else
                   "This link was already in Curator's Library, and stays there." if already else
                   "Saved to Curator's Library.")
        message += (" Only the link, the title and the owner's reason are kept: the article itself was not read. "
                    "He can take it back on Curator's Partner saves page.")
        if shown["link_from"] == "search":
            message += " The link was not in this chat, so show it to him."
        return dict(status="done", code="ok", message=message,
                    data=dict(shown, result=receipt.get("result"), operation_id=value["operation_id"],
                              article_id=receipt.get("article_id")))

    def _request(self, binding, operation, args):
        _need(operation == "save" and set(args) <= _FIELDS and "url" in args, "arguments_invalid",
              "Use operation save with url, and if you can title and reason_quote.")
        _need((binding.origin, binding.scope) == ("owner", "owner") and not binding.read_only
              and binding.agent_entry == "cos-agent-a", "scope_denied",
              "Only the owner's own request in his chat with you can save to Curator.")
        ref = binding.source_ref or {}
        conversation, asking = ref.get("conversation_id"), ref.get("turn_id")
        meta = self.history.conversation(conversation)
        turns = self.history.all_turns(conversation)
        _need(bool(meta) and asking in turns, "source_unavailable", "This conversation could not be read.")
        _need(meta.get("private") is False, "private_chat", "This is a private chat, so its links are not saved.")
        _need(not meta.get("uat") or self.profile.environment != "production", "test_chat",
              "This is a test chat, and production's Library is the owner's own.")
        url, title, reason = args["url"], args.get("title"), args.get("reason_quote")
        _need(_link(url) and clean(url) == url, "url_invalid", "Give one full http or https link, without a password or key in it.")
        _need(title is None or _line(title, 200), "title_invalid", "The title is one line of at most 200 characters.")
        now = turns[asking]
        earlier = sorted((t for t in turns.values() if t["seq"] < now["seq"]), key=lambda t: -t["seq"])[:_BACK]
        if reason is not None:
            _need(isinstance(reason, str) and reason.strip() and len(reason) <= 4000, "reason_invalid",
                  "reason_quote is a piece of what the owner wrote, at most 4000 characters.")
            _need(any(_said(reason, t.get("user_text")) for t in (now, *earlier)), "reason_not_his_words",
                  "reason_quote must be the owner's own words from this chat, exactly as he wrote them. Leave it out if he gave no reason.")
        said = [t.get(k) or "" for t in earlier for k in ("user_text", "reply_text")]
        came = "owner" if url in (now.get("user_text") or "") else "chat" if any(url in text for text in said) else "search"
        title, reason = clean(title), clean(reason) or ""
        # One save for one message, link and wording. A second try of the same call finds the first save again.
        wording = hashlib.sha256("\0".join((url, title or "", reason)).encode()).hexdigest()[:24]
        value = transport.payload(self.profile, "cos/" + conversation, f"{asking}/{wording}", url, reason, title=title, partner="cos")
        return value, dict(url=url, title=title, reason=reason or None, link_from=came)


def _said(quote, text):
    return " ".join(quote.split()) in " ".join((text or "").split())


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
