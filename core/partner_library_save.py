"""One link into Curator's Library by a partner, for the owner: what Chief of Staff and Master Craftsman share.

The model gives a link, a title and a quote of the owner's reason. The partner's own tool decides whose turn it is and
reads the chat; here the call is checked against that chat, sent, and answered in the same words:
- the reason is the owner's own words, from his message or an earlier one of the same chat;
- where the link came from (his message, this chat, or the partner's own search) goes back with the answer;
- the same call in the same message is one save, however often it is sent. Curator fetches nothing from the link.
"""
import hashlib
from urllib.parse import urlsplit

from core import library_intake_transport as transport
from core.domain_operations.partner_selection import clean

BACK = 40          # earlier turns of the chat looked at
FIELDS = {"url", "title", "reason_quote"}
NOTHING = " Nothing was saved."
UNREADABLE = ("source_unavailable", "This conversation could not be read." + NOTHING)


class Refused(ValueError):
    def __init__(self, code, message):
        super().__init__(code)
        self.code, self.message = code, message


def need(ok, code, message):
    if not ok:
        raise Refused(code, message + NOTHING)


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


def _said(quote, text):
    return " ".join(quote.split()) in " ".join((text or "").split())


def request(profile, partner, conversation, asking, args, *, now, earlier, test):
    """(the signed call's payload, what is shown). ``now`` is the owner's message, ``earlier`` the chat before it as
    (is it the owner's, text), ``test`` whether this is a test chat."""
    need(not test or profile.environment != "production", "test_chat",
         "This is a test chat, and production's Library is the owner's own.")
    url, title, reason = args["url"], args.get("title"), args.get("reason_quote")
    need(_link(url) and clean(url) == url, "url_invalid", "Give one full http or https link, without a password or key in it.")
    need(title is None or _line(title, 200), "title_invalid", "The title is one line of at most 200 characters.")
    if reason is not None:
        need(isinstance(reason, str) and reason.strip() and len(reason) <= 4000, "reason_invalid",
             "reason_quote is a piece of what the owner wrote, at most 4000 characters.")
        need(any(_said(reason, text) for text in (now, *(text for his, text in earlier if his))), "reason_not_his_words",
             "reason_quote must be the owner's own words from this chat, exactly as he wrote them. Leave it out if he gave no reason.")
    came = "owner" if url in (now or "") else "chat" if any(url in (text or "") for _, text in earlier) else "search"
    title, reason = clean(title), clean(reason) or ""
    # One save for one message, link and wording. A second try of the same call finds the first save again.
    wording = hashlib.sha256("\0".join((url, title or "", reason)).encode()).hexdigest()[:24]
    value = transport.payload(profile, partner + "/" + conversation, f"{asking}/{wording}", url, reason, title=title, partner=partner)
    return value, dict(url=url, title=title, reason=reason or None, link_from=came)


def deliver(send, profile, value):
    """Curator's receipt, or None when it did not confirm. Sent twice at most: a lost answer never makes a second save."""
    for _attempt in range(2):
        try:
            return send(profile, value)
        except transport.IntakeTransportUnconfirmed:
            continue
    return None


def answer(value, shown, receipt):
    """The answer's fields for the partner's model."""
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
