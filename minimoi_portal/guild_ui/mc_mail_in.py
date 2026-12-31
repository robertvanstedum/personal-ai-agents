"""An email the owner forwards to Master Craftsman becomes his message in a chat of its own (issue 958).

The mailbox is read by core/partner_mail; here one proven message is put in MC's chat: the mail and its files are kept as
that chat's documents, his note refers to them, and the note waits in line. From there it goes the way of every message
he types while MC is busy (mc_queue_send.py), with the same checks, context, tools and record. The twin of
domains/cos/mail_in.py.

Safe to repeat with the same key at every step: the chat, the note and the place in line are each made once per key, and a
document that is there already is not added again. Off unless MINIMOI_MC_MAILBOX is set in the mount's admitted settings.
"""
from __future__ import annotations

import hashlib
import logging
from pathlib import Path

from core.partner_mail import mailbox
from core.partner_mail.mailbox import NotNow
from core.partner_mail.message import as_document, turn_text

_log = logging.getLogger("guild_ui.mc.mail_in")


class Chat:
    def __init__(self, *, app, mount, services, principal):
        self.app, self.mount, self.services, self.principal = app, mount, services, principal

    def take(self, mail, key: str) -> None:
        from . import _worker_config
        with self.app.app_context(), _worker_config(self.app, self.mount):
            self._take(mail, key)

    def _take(self, mail, key):
        from .conversations import clean_title, conversations_of
        from .mc import ledger_gate
        from .stores import Author
        chats = conversations_of(self.services)
        chat, repeated = chats.create(self.principal, key=f"mail-{key}")
        if not repeated:
            chats.rename(chat["id"], self.principal, clean_title(f"Email: {mail.subject or 'no subject'}"[:80]) or "Email")
        ids, not_kept = [], []
        for name, data in [("forwarded email.txt", as_document(mail)), *mail.files]:
            kept = self._document(chats, chat["id"], name, data)
            if kept is None and not ids:
                raise ValueError("the mail itself could not be kept")
            (ids.append(kept) if kept else not_kept.append(name))
        floor = self.services.floor
        if chat.get("notes_floor") and chat["notes_floor"] != floor.floor:
            floor = floor.for_floor(chat["notes_floor"])
        text = turn_text(mail, not_kept)
        done = floor.add_note(key, text, Author(self.principal, "owner", self.principal))
        if done.outcome != "kept":
            raise ValueError("the note was not kept")
        chats.touch(chat["id"], self.principal)
        try:
            ledger_gate.enqueue(self.services, self.mount.get("feature_environ"), principal=self.principal,
                                conversation_id=chat["id"], note_request_id=key, request_id=key, attachment_ids=ids)
        except ledger_gate.Refusal as refused:
            code = refused.body.get("error") if isinstance(refused.body, dict) else None
            if code in ("queue_full", "ledger_unavailable"):
                raise NotNow(code) from None
            if code not in ("already_dispatched", "already_done"):
                raise
        _log.info("mail: in chat %s with %s file(s)", chat["id"], len(ids))

    def _document(self, chats, cid, name, data):
        """The document's id in this chat, or None when the file cannot be read as text."""
        from .doc_reader import MAX_UPLOAD_BYTES, Unreadable, extract_safely, refusal_for
        digest = hashlib.sha256(data).hexdigest()
        for row in chats.get(cid, self.principal).get("documents") or []:
            if row.get("sha256") == digest[:12] and row.get("name") == name:
                return row["id"]
        if len(data) > MAX_UPLOAD_BYTES or refusal_for(name):
            return None
        try:
            got = extract_safely(data, name)
        except Unreadable as exc:
            if exc.code == "unavailable":
                raise NotNow("the file reader is not available") from None
            return None
        _, entry = chats.add_document(cid, self.principal, {**got, "name": name, "bytes": len(data), "sha256": digest},
                                      got["text"], original=data)
        return entry["id"]


def attach(app, blueprint_name: str, services):
    """Called once when the blueprint is mounted, after the sender of waiting messages, which it needs."""
    from . import mc_queue_send
    mount = app.extensions[blueprint_name]
    environ = mount.get("feature_environ") or {}
    if not environ.get("MINIMOI_MC_MAILBOX"):
        return None
    folder = environ.get("MINIMOI_MC_MAIL_DIR")
    if mount.get("mc_queue_sender") is None or not folder:
        _log.warning("mail: a mailbox is named, but %s or MINIMOI_MC_MAIL_DIR is not set; nothing runs", mc_queue_send.FLAG)
        return None
    chat = Chat(app=app, mount=mount, services=services, principal=mount["mc_queue_sender"].principal)
    mount["mc_mail"] = mailbox.start(environ, prefix="MINIMOI_MC", state_file=Path(folder) / "state.json",
                                     hand_over=chat.take, name="mc-mail")
    return mount["mc_mail"]
