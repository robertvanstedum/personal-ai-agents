"""Master Craftsman's side of saving a link to Curator: the owner's conversation, and the signed call.

Chief of Staff's twin is domains/cos/curator_save.py; the checks and words are core/partner_library_save.py. Off unless
MINIMOI_LIBRARY_INTAKE=1 for the portal. The tool also needs its rule in his policy and his agent's own switch.
"""
import logging

from core import library_intake_transport as transport
from core import partner_library_save as saving
from core.partner_library_save import need

_log = logging.getLogger("mc_tools")


class McCuratorSave:
    def __init__(self, *, profile, conversations, floor, owner, send=transport.send):
        self.profile, self.conversations, self.floor, self.owner, self.send = profile, conversations, floor, owner, send

    def request(self, conversation, asking, args):
        """(payload, shown) for the owner's note ``asking``. Raises saving.Refused with the words for the model."""
        try:
            now, earlier, test = self._read(conversation, asking)
        except saving.Refused:
            raise
        except Exception as error:
            _log.warning("curator save could not be checked (%s)", type(error).__name__)
            raise saving.Refused(*saving.UNREADABLE) from None
        return saving.request(self.profile, "mc", conversation, asking, args, now=now, earlier=earlier, test=test)

    def _read(self, conversation, asking):
        from .conversations import MEETING_TITLE
        meta = self.conversations.get(conversation, self.owner, migrate_legacy=False)
        need(meta.get("principal") == self.owner and meta.get("id") == conversation and not meta.get("archived")
             and not str(meta.get("title") or "").startswith(MEETING_TITLE), "scope_denied",
             "Only the owner's own request in his chat with you can save to Curator.")
        own = meta.get("notes_floor")
        floor = self.floor if not own or own == self.floor.floor else self.floor.for_floor(own)
        note = floor.get_owner_note(asking, self.owner)          # his own kept, on-record note, or None
        need(bool(note), "source_unavailable", "The owner's message could not be read.")
        page = floor.list_notes(before=note["id"], limit=saving.BACK)
        if not page.ok:
            raise OSError("notes unavailable")
        earlier = []
        for row in page.data["notes"]:
            his = (row["who"], row["author_kind"]) == (self.owner, "owner")
            if row.get("record_mode") == "on_record" and (his or (row["who"], row["author_kind"]) == ("master_craftsman", "agent")):
                earlier.append((his, row["text"]))
        return note["text"], earlier, bool(meta.get("uat"))

    def deliver(self, value):
        return saving.deliver(self.send, self.profile, value)


def from_environ(environ, services, principal):
    """The tool, or None while Curator's receiver is not switched on for the portal. Never raises."""
    if environ.get("MINIMOI_LIBRARY_INTAKE") != "1":
        return None
    try:
        from .conversations import conversations_of
        profile = transport.configured(environ)
        need(principal == profile.owner, "owner", "")
        return McCuratorSave(profile=profile, conversations=conversations_of(services), floor=services.floor, owner=principal)
    except Exception as error:
        _log.warning("mc tools: saving to Curator stays off (%s)", type(error).__name__)
        return None
