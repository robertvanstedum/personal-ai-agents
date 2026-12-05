"""One Telegram message to the owner, on his own request in this turn (#789). Shared by Chief of Staff and Master
Craftsman, the twins: each partner's tool calls this module with the text it was asked to send.

The rules, in code, not in the prompt:
- **One recipient.** The owner's own chat id comes from host configuration (``TELEGRAM_CHAT_ID``). No tool argument
  names a chat, a user or a bot, so a send can never be addressed to anyone else.
- **Text only.** Plain text (no parse mode, no link previews), at most ``TEXT_MAX`` characters. Longer text is refused,
  never cut: the partner shortens it or sends it in parts, each on his request.
- **His request is the approval.** ``asked(words)`` is true only when his own current message asks for something to be
  sent to him on Telegram. Quoted or fenced text in it does not count, and neither does a question about a past send.
- **Where it goes.** ``phone`` sends through the partner's bot. ``file`` appends one JSON line to a test file instead:
  the default on every host that is not production (``MINIMOI_ROLE=production``), so staging never reaches the phone
  unless ``MINIMOI_OWNER_TELEGRAM_TO=phone`` is set for a phone test (the same rule as
  ``MINIMOI_SUPERVISION_TELEGRAM_TO=file``).
- **A receipt every time.** ``send`` answers sent, refused (nothing went) or unknown (it may have gone; never resent),
  with a short reason. The partner repeats that line in its reply.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import unicodedata
from datetime import datetime, timezone

TEXT_MAX = 4000                      # Telegram's own limit is 4096
MODE_VAR = "MINIMOI_OWNER_TELEGRAM_TO"
FILE_VAR = "MINIMOI_OWNER_TELEGRAM_FILE"
CHAT_VAR = "TELEGRAM_CHAT_ID"
DEFAULT_FILE = os.path.join(tempfile.gettempdir(), "minimoi-owner-telegram.jsonl")
TIMEOUT_S = 15
PARTNERS = {"cos": "Chief of Staff", "mc": "Master Craftsman"}

# What the owner sees in the chat, short and plain.
SENT = "Sent to your Telegram."
SENT_TO_FILE = "Not sent to your phone: on this staging host Telegram goes to a test file. It was written there."
REFUSALS = {
    "not_asked": "Not sent: your message didn't ask for a Telegram.",
    "empty": "Not sent: there was nothing to send.",
    "too_long": f"Not sent: it is over {TEXT_MAX} characters. Ask for a shorter version, or for it in parts.",
    "not_set_up": "Not sent: Telegram is not set up on this host.",
    "already_sent": "Already sent to your Telegram for this message, so not sent again.",
    "telegram_refused": "Not sent: Telegram turned it down.",
    "telegram_unreachable": "Not sent: Telegram could not be reached.",
    "file_unwritable": "Not sent: the staging test file could not be written.",
}
UNKNOWN = "Not confirmed: Telegram didn't answer clearly, so it may have arrived. It was not sent again."

_SEND = (r"(?:send|sent|text|message|ping|forward|share|push|post|put|drop|shoot|pass|give|get|copy|paste|deliver"
         r"|mail|dm|write)")
_TG = r"(?:telegram|tg)\b"
# "send it to my Telegram", "send me this on Telegram", "put the list in Telegram", "can you Telegram me that"
_ASK = re.compile(r"\b" + _SEND + r"\b[^.!?\n]{0,120}?\b(?:to|on|in|into|via|through|over|by|onto)\s+(?:my\s+|the\s+|your\s+)?"
                  + _TG + r"|\btelegram\s+(?:me|it|that|this|them|those|these|the\b)", re.I)
_PAST = re.compile(r"\b(?:did|have|has|had|was|were|why|didn'?t|did\s+not|wasn'?t|hasn'?t|haven'?t)\b[^.!?\n]{0,40}?\b"
                   + _SEND + r"\b", re.I)
_NO = re.compile(r"\b(?:don'?t|do\s+not|never|not|no\s+need\s+to|stop)\b[^.!?\n]{0,40}?\b(?:" + _SEND + r"|telegram)\b",
                 re.I)
_CLAUSE = re.compile(r"[^.!?\n;]+[.!?\n;]?")


def _blank(match):
    return re.sub(r"[^\n]", " ", match.group(0))


def _masked(text: str) -> str:
    """Quoted, fenced, blockquoted and indented text blanked: words inside them are data, never his request."""
    out = re.sub(r"(?ms)^ {0,3}(`{3,}|~{3,}).*?(?:^ {0,3}\1[`~]*\s*$|\Z)", _blank, text)
    out = re.sub(r"(?m)^(?: {4}|\t|\s*>).*$", _blank, out)
    for pattern in (r"`[^`]*(?:`|\Z)", r'"[^"]*(?:"|\Z)', r"“[^”]*(?:”|\Z)"):
        out = re.sub(pattern, _blank, out)
    return out


def asked(words) -> bool:
    """True when his own message asks for something to be sent to him on Telegram, in a clause that is neither a
    question about a past send nor a "don't"."""
    if not isinstance(words, str) or not words.strip() or len(words) > 20000:
        return False
    for clause in _CLAUSE.findall(_masked(words)):
        if _ASK.search(clause) and not _PAST.search(clause) and not _NO.search(clause):
            return True
    return False


def clean(text) -> tuple[str | None, str | None]:
    """(text to send, None) or (None, refusal code). Control and format characters other than line breaks and tabs are
    dropped; the text is never cut."""
    if not isinstance(text, str):
        return None, "empty"
    kept = "".join(c for c in text.replace("\r\n", "\n")
                   if c in "\n\t" or unicodedata.category(c) not in ("Cc", "Cf", "Co", "Cs"))
    kept = kept.strip()
    if not kept:
        return None, "empty"
    if len(kept) > TEXT_MAX:
        return None, "too_long"
    return kept, None


def mode(environ=None) -> str:
    """"phone" or "file". Only production sends to the phone unless the host names one."""
    env = os.environ if environ is None else environ
    chosen = str(env.get(MODE_VAR) or "").strip().lower()
    if chosen in ("phone", "file"):
        return chosen
    return "phone" if str(env.get("MINIMOI_ROLE") or "").strip().lower() == "production" else "file"


def owner_chat_id(environ=None) -> int | None:
    """The owner's private chat id, or None. A private chat's id is a positive integer."""
    raw = str((os.environ if environ is None else environ).get(CHAT_VAR) or "").strip()
    return int(raw) if raw.isdigit() and 0 < int(raw) < 10 ** 15 else None


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def outcome(state: str, code: str, **extra) -> dict:
    """The receipt a partner's tool returns: state sent | refused | unknown, a fixed code, and the owner's line."""
    line = {"sent": SENT, "written": SENT_TO_FILE, "unknown": UNKNOWN}.get(code) or REFUSALS.get(code) or UNKNOWN
    return {"state": state, "code": code, "message": line, **extra}


class OwnerTelegram:
    """The sender. ``token`` is a callable, read only when a phone send happens."""

    def __init__(self, *, partner, mode="file", token=None, chat_id=None, path=DEFAULT_FILE, post=None, clock=_now):
        if partner not in PARTNERS:
            raise ValueError("partner_unknown")
        self.partner, self.mode, self.token, self.chat_id = partner, mode, token, chat_id
        self.path, self.clock = path, clock
        self._post = post

    def send(self, text, *, ref: str = "") -> dict:
        body, refusal = clean(text)
        if refusal:
            return outcome("refused", refusal)
        if self.mode == "file":
            return self._to_file(body, ref)
        token = None
        try:
            token = self.token() if callable(self.token) else None
        except Exception:
            token = None
        if not token or self.chat_id is None:
            return outcome("refused", "not_set_up")
        return self._to_phone(token, body)

    def _to_file(self, body, ref):
        line = json.dumps({"at": self.clock(), "partner": self.partner, "to": "owner", "ref": str(ref)[:120],
                           "text": body}, ensure_ascii=False, sort_keys=True)
        try:
            folder = os.path.dirname(self.path)
            if folder:
                os.makedirs(folder, exist_ok=True)
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
                f.flush()
                os.fsync(f.fileno())
            with open(self.path, "rb") as f:          # read back: the last line is ours
                f.seek(max(0, os.path.getsize(self.path) - len(line.encode("utf-8")) - 1))
                landed = line.encode("utf-8") in f.read()
        except OSError:
            return outcome("refused", "file_unwritable")
        if not landed:
            return outcome("unknown", "unknown")
        return outcome("sent", "written", where="file", file=self.path, chars=len(body))

    def _to_phone(self, token, body):
        import requests
        post = self._post or requests.post
        try:
            response = post(f"https://api.telegram.org/bot{token}/sendMessage",
                            json={"chat_id": self.chat_id, "text": body, "disable_web_page_preview": True},
                            timeout=TIMEOUT_S, allow_redirects=False)
        except requests.ConnectTimeout:
            return outcome("refused", "telegram_unreachable")       # no connection: nothing went
        except requests.ConnectionError as exc:
            reason = getattr(exc.args[0], "reason", None) if exc.args else None
            if type(reason).__name__ == "NewConnectionError" or "Failed to establish a new connection" in str(exc):
                return outcome("refused", "telegram_unreachable")
            return outcome("unknown", "unknown")
        except Exception:                                          # timeouts after sending, anything else: unknown
            return outcome("unknown", "unknown")
        try:
            answer = response.json()
        except ValueError:
            answer = None
        status = getattr(response, "status_code", 0)
        if 400 <= status < 500 and isinstance(answer, dict) and answer.get("ok") is False:
            return outcome("refused", "telegram_refused", telegram_status=status)
        result = answer.get("result") if isinstance(answer, dict) and answer.get("ok") is True else None
        message_id = result.get("message_id") if isinstance(result, dict) else None
        if status != 200 or type(message_id) is not int:
            return outcome("unknown", "unknown")
        return outcome("sent", "sent", where="phone", message_id=message_id, chars=len(body))


def _token_for(partner):
    """The partner's own existing bot: Chief of Staff's bot for her; the portal's bot (its guest notices) for him."""
    if partner == "cos":
        from utils.telegram import get_cos_token
        return get_cos_token
    def portal_bot():
        from core.get_secret import get_secret
        return get_secret("TELEGRAM_BOT_TOKEN", "telegram", "polling_bot_token")
    return portal_bot


def from_environ(environ=None, *, partner) -> OwnerTelegram:
    env = os.environ if environ is None else environ
    chosen = mode(env)
    return OwnerTelegram(partner=partner, mode=chosen, token=_token_for(partner) if chosen == "phone" else None,
                         chat_id=owner_chat_id(env), path=str(env.get(FILE_VAR) or "").strip() or DEFAULT_FILE)
