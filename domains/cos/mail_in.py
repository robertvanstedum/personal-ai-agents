"""An email the owner forwards to Chief of Staff becomes his message in a chat of its own (issue 958).

The mailbox is read by core/partner_mail; here one proven message is put in her chat: the mail and its files are kept as his
attachments, and one held line refers to them. From there it goes the way of every line he types while she is busy
(queue_send.py), so with the same context, tools and record. The twin of minimoi_portal/guild_ui/mc_mail_in.py.

Each step is kept under the message's own key before the next, so a stop anywhere repeats nothing: the same mail finds its
chat, its files and its line again. Off unless COS_MAILBOX is set (core/partner_mail/mailbox.start).
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from core.partner_mail import mailbox
from core.partner_mail.mailbox import NotNow
from core.partner_mail.message import as_document, turn_text

_log = logging.getLogger("cos.mail_in")
DONE = ("already_sent", "withdrawn")            # he has it, or he took it back: never put in line again


class Chat:
    """``files`` is the app's file store as a function, because it is made after this starts."""

    def __init__(self, history, files, principal: str, folder):
        self.history, self.files, self.principal, self.folder = history, files, principal, Path(folder)

    def _steps(self, key: str) -> dict:
        try:
            return json.loads((self.folder / f"{key}.json").read_text("utf-8"))
        except FileNotFoundError:
            return {}

    def _keep(self, key: str, steps: dict) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        path = self.folder / f"{key}.json"
        fresh = path.with_suffix(".new")
        with open(fresh, "w", encoding="utf-8") as fh:
            json.dump(steps, fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(fresh, path)

    def take(self, mail, key: str) -> None:
        from domains.cos.files import FileRefused
        from domains.cos.history import HistoryRefused
        store = self.files()
        if store is None:
            raise NotNow("attachments are off")
        steps = self._steps(key)
        if "files" not in steps:
            kept, not_kept = [], []
            for name, data in [("forwarded email.txt", as_document(mail)), *mail.files]:
                try:
                    kept.append({k: store.save_upload(name, data)[k] for k in ("file_id", "name")})
                except FileRefused:
                    if not kept:
                        raise                               # the mail itself could not be kept: nothing to answer
                    not_kept.append(name)
            steps.update(files=kept, text=turn_text(mail, not_kept))
            self._keep(key, steps)
        if "chat" not in steps:
            steps["chat"] = self.history.create(f"Email: {mail.subject or 'no subject'}")["conversation_id"]
            self._keep(key, steps)
        try:
            self.history.queue_add(self.principal, conversation_id=steps["chat"], request_id=key, text=steps["text"],
                                   attachments=steps["files"], plain=False)
        except HistoryRefused as refused:
            if refused.code == "queue_full":
                raise NotNow("her line is full") from None
            if refused.code not in DONE:
                raise
        _log.info("mail: in chat %s with %s file(s)", steps["chat"], len(steps["files"]))


def start(environ, history, files, folder):
    """The running mailbox.Reader, or None. It needs the history, and the sender that answers with no page open."""
    from domains.cos import queue_send
    if not environ.get("COS_MAILBOX"):
        return None
    principal = str(environ.get(queue_send.OWNER) or "").strip()
    if history is None or not principal or not queue_send.enabled(environ):
        _log.warning("mail: a mailbox is named, but the history, %s or %s is not set; nothing runs", queue_send.OWNER, queue_send.FLAG)
        return None
    chat = Chat(history, files, principal, Path(folder) / "taken")
    return mailbox.start(environ, prefix="COS", state_file=Path(folder) / "state.json", hand_over=chat.take, name="cos-mail")
