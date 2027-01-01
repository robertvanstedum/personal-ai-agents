"""Fetches what the owner forwarded to one partner's mailbox and hands each message over once (issue 958).

One mailbox, one partner, one process: Chief of Staff's process reads hers, the portal reads Master Craftsman's, and
neither has the other's password. The password is read from a file at each connection and is never in an environment
value, a log line or anything a model sees. It opens the mailbox read-only: nothing is marked, moved, deleted or sent.

* Each message is handed over once. ``hand_over`` must itself be safe to repeat with the same key, because a stop between
  its work and our note of it brings the message again.
* A message that is not proven to be the owner's is left in the mailbox and counted; its words are not logged.
* A message that fails is tried again at later looks, ``TRIES`` times, and does not hold up the ones behind it.
* ``status`` is written after each look: when it last worked, what went wrong, how many were left aside.
"""
from __future__ import annotations

import hashlib
import imaplib
import json
import logging
import os
import re
import ssl
import tempfile
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import message as M

HOST = "imap.gmail.com"
EVERY_S = 120.0
SLOW_S = 900.0                       # the longest wait after failures in a row
MESSAGE_MAX = 26 * 1024 * 1024       # Gmail's own limit is 25 MB
AT_ONCE = 10
TRIES = 5
_log = logging.getLogger("partner_mail")
_NAMESPACE = uuid.UUID("5d0b0a56-6b0e-4b6f-9a53-0f4f8f0f9580")


class NoPassword(OSError):
    """No password is saved for this mailbox."""


class NotNow(Exception):
    """The partner's side cannot take a message at the moment: the rest waits for the next look, no try is counted."""


def key_of(mailbox: str, validity: int, uid: int) -> str:
    """The same message always gives the same id, also after a restart."""
    return str(uuid.uuid5(_NAMESPACE, f"{mailbox.lower()}/{validity}/{uid}"))


def addresses(value) -> list[str]:
    return [a.strip().lower() for a in str(value or "").split(",") if re.fullmatch(r"[^@\s,]+@[^@\s,]+\.[^@\s,]+", a.strip())]


class Intake:
    """``hand_over(mail, key)`` puts one message in the partner's chat. ``connect()`` gives a signed-in IMAP connection."""

    def __init__(self, *, mailbox: str, owners, state_file, hand_over, connect):
        self.mailbox, self.owners, self.hand_over, self.connect = mailbox, list(owners), hand_over, connect
        self.state_file = Path(state_file)

    def _state(self) -> dict:
        try:
            state = json.loads(self.state_file.read_text("utf-8"))
            if isinstance(state, dict) and state.get("mailbox") == self.mailbox:
                return state
            raise ValueError("another mailbox's state")
        except FileNotFoundError:
            return {"mailbox": self.mailbox, "validity": None, "last": 0, "again": {}, "taken": 0, "left_aside": 0, "gave_up": 0}

    def _write(self, state) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        fd, name = tempfile.mkstemp(dir=self.state_file.parent, prefix=".mail-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(state, fh, sort_keys=True)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(name, self.state_file)
        except BaseException:
            Path(name).unlink(missing_ok=True)
            raise

    def look(self) -> int:
        """One look at the mailbox. How many messages were handed over. Raises when the mailbox cannot be read."""
        state = self._state()                               # unreadable: raises, rather than hand everything over again
        box = self.connect()
        try:
            ok, _ = box.select("INBOX", readonly=True)
            if ok != "OK":
                raise OSError("the inbox did not open")
            validity = int((box.response("UIDVALIDITY")[1] or [b"0"])[0] or 0)
            if state["validity"] != validity:
                # A first look, or the server renumbered the mailbox: start behind what is there now. Older mail is not
                # sent into the chat by surprise.
                newest = max(self._uids(box, 0), default=0)
                state.update(validity=validity, last=newest, again={})
                self._write(state)
            taken = self._take(box, state)
        finally:
            try:
                box.logout()
            except (OSError, imaplib.IMAP4.error):
                pass
        state.update(worked_at=_now(), problem="")
        self._write(state)
        return taken

    @staticmethod
    def _uids(box, after: int) -> list[int]:
        ok, found = box.uid("SEARCH", None, f"UID {after + 1}:*")
        if ok != "OK":
            raise OSError("the search failed")
        # "n:*" always includes the newest message, also when its number is lower.
        return sorted(u for u in map(int, (found[0] or b"").split()) if u > after)

    def _take(self, box, state) -> int:
        taken = 0
        for uid in [*map(int, sorted(state["again"], key=int)), *self._uids(box, state["last"])][:AT_ONCE]:
            try:
                done = self._one(box, state["validity"], uid)
            except NotNow as exc:
                _log.info("mail %s: waits, the chat takes nothing now (%s)", uid, exc)
                break
            except (OSError, imaplib.IMAP4.error):
                raise
            except Exception as exc:                        # the type alone: an error's words may quote the mail
                tries = state["again"].get(str(uid), 0) + 1
                _log.warning("mail %s: not taken over (%s), try %s of %s", uid, type(exc).__name__, tries, TRIES)
                state["again"][str(uid)] = tries
                if tries >= TRIES:
                    del state["again"][str(uid)]
                    state["gave_up"] += 1
            else:
                state["again"].pop(str(uid), None)
                state["taken" if done else "left_aside"] += 1
                taken += int(done)
            state["last"] = max(state["last"], uid)
            self._write(state)
        return taken

    def _one(self, box, validity, uid) -> bool:
        ok, got = box.uid("FETCH", str(uid), "(RFC822.SIZE)")
        size = re.search(rb"RFC822\.SIZE (\d+)", b" ".join(p if isinstance(p, bytes) else p[0] for p in got or [] if p))
        if ok != "OK" or not size:
            _log.info("mail %s: no longer there", uid)
            return False
        if int(size.group(1)) > MESSAGE_MAX:
            _log.warning("mail %s: larger than %s MB, left aside", uid, MESSAGE_MAX // 2 ** 20)
            return False
        ok, got = box.uid("FETCH", str(uid), "(BODY.PEEK[])")
        raw = next((p[1] for p in got or [] if isinstance(p, tuple)), None)
        if ok != "OK" or not raw:
            raise OSError("the message did not come")
        mail = M.read(raw, self.owners)
        if not mail.sender:
            _log.info("mail %s: not proven to be the owner's, left aside", uid)
            return False
        self.hand_over(mail, key_of(self.mailbox, validity, uid))
        _log.info("mail %s: handed over, sha256 %s, %s file(s)", uid, hashlib.sha256(raw).hexdigest()[:12], len(mail.files))
        return True

    def failed(self, exc) -> None:
        """Keep what went wrong, without the server's words: they may name the account."""
        try:
            state = self._state()
            state.update(problem=problem_of(exc), problem_at=_now())
            self._write(state)
        except (OSError, ValueError):
            pass


def problem_of(exc) -> str:
    return ("no_password" if isinstance(exc, NoPassword) else "sign_in_refused" if isinstance(exc, imaplib.IMAP4.error)
            else "not_reached")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def gmail(mailbox: str, password_file: str):
    """A function that signs in to this Gmail account over TLS. Google shows app passwords in groups of four; spaces go."""
    def connect():
        try:
            password = "".join(Path(password_file).read_text("utf-8").split())
        except FileNotFoundError:
            password = ""
        if not password:
            raise NoPassword("no password is saved")
        box = imaplib.IMAP4_SSL(HOST, ssl_context=ssl.create_default_context(), timeout=30)
        try:
            box.login(mailbox, password)
        except BaseException:
            box.shutdown()
            raise
        return box
    return connect


class Reader(threading.Thread):
    def __init__(self, intake: Intake, name: str):
        super().__init__(name=name, daemon=True)
        self.intake, self._over, self.failures = intake, threading.Event(), 0
        self._read_at, self._problem = time.monotonic(), ""

    def once(self) -> float:
        """One look; how long to wait before the next."""
        try:
            self.intake.look()
            self.failures, self._problem, self._read_at = 0, "", time.monotonic()
        except Exception as exc:
            self.failures += 1
            self._problem = problem_of(exc)
            self.intake.failed(exc)
            _log.warning("mail: a look failed (%s), %s in a row", type(exc).__name__, self.failures)
        return min(SLOW_S, EVERY_S * 2 ** min(self.failures, 4))

    def status(self) -> dict:
        """What the owner may be told: how long ago the mailbox was last read (or this started), why not, and how many mails
        were given up. No address and no word of any mail."""
        try:
            gave_up = int(self.intake._state().get("gave_up") or 0)
        except (OSError, ValueError):
            gave_up = 0
        return {"on": True, "problem": self._problem, "for_s": int(time.monotonic() - self._read_at), "gave_up": gave_up}

    def run(self):
        while not self._over.wait(self.once()):
            pass

    def stop(self):
        self._over.set()


def start(environ, *, prefix: str, state_file, hand_over, name: str) -> Reader | None:
    """None, with no thread and nothing read, unless ``<prefix>_MAILBOX`` (an address), ``<prefix>_MAIL_PASSWORD_FILE`` and
    ``MINIMOI_OWNER_MAIL_FROM`` (the owner's own addresses, comma between them) are all set."""
    mailbox, secret = (addresses(environ.get(f"{prefix}_MAILBOX")) or [""])[0], environ.get(f"{prefix}_MAIL_PASSWORD_FILE") or ""
    owners = addresses(environ.get("MINIMOI_OWNER_MAIL_FROM"))
    if not mailbox:
        return None
    if not secret or not owners:
        _log.warning("mail: a mailbox is named, but the password file or the owner's addresses are not set; nothing runs")
        return None
    reader = Reader(Intake(mailbox=mailbox, owners=owners, state_file=state_file, hand_over=hand_over,
                           connect=gmail(mailbox, secret)), name)
    reader.start()
    _log.info("mail: switched on, a look every %s s", int(EVERY_S))
    return reader
