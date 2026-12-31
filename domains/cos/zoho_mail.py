"""One Zoho mailbox, read only, over Zoho's Mail API (issue 958; specs/business-mail.md).

It guarantees: every call is a GET to Zoho's own mail host, for the one mailbox that was named. There is no method that
changes, sends or deletes, and the permission the owner gives (ZohoMail.*.READ) allows none.
It raises ``Unavailable`` with a fixed code and never with Zoho's words, a key or a line of mail.
"""
from __future__ import annotations

import json
import re
import threading
import time
from pathlib import Path

ACCOUNTS, MAIL = "https://accounts.zoho.com/oauth/v2/token", "https://mail.zoho.com/api/accounts"
TIMEOUT_S = 15
MAX_BYTES = 8 * 1024 * 1024          # one answer; larger is refused, not cut
ID = re.compile(r"[0-9]{1,30}")


class Unavailable(Exception):
    """``code``: not_connected, not_allowed, wrong_mailbox, not_found, too_large or no_answer."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class Mailbox:
    """``key_file`` holds JSON with client_id, client_secret and refresh_token. It is read again at each renewal, so a
    replaced key works without a restart. ``session`` answers like the requests library."""

    def __init__(self, address: str, key_file, *, session=None, clock=time.monotonic):
        if session is None:
            import requests as session
        self.address, self.key_file, self.session, self.clock = address.strip().lower(), Path(key_file), session, clock
        self._lock, self._token, self._until, self._account = threading.Lock(), None, 0.0, None

    def _renew(self) -> str:
        try:
            key = json.loads(self.key_file.read_text("utf-8"))
            form = {"grant_type": "refresh_token", **{k: key[k] for k in ("client_id", "client_secret", "refresh_token")}}
        except (OSError, ValueError, KeyError, TypeError):
            raise Unavailable("not_connected") from None
        try:
            got = self.session.post(ACCOUNTS, data=form, timeout=TIMEOUT_S, allow_redirects=False)
            answer = got.json()
        except Exception:
            raise Unavailable("no_answer") from None
        # Zoho answers a refused key with status 200 and an "error" field.
        if got.status_code != 200 or not isinstance(answer, dict) or not isinstance(answer.get("access_token"), str):
            raise Unavailable("no_answer" if got.status_code >= 500 else "not_allowed")
        self._token = answer["access_token"]
        self._until = self.clock() + max(60, min(int(answer.get("expires_in") or 3600), 3600) - 120)
        return self._token

    def _get(self, path: str, params=None, *, raw=False):
        """One read. A token Zoho no longer takes is renewed once."""
        for again in (False, True):
            with self._lock:
                token = self._token if self._token and not again and self.clock() < self._until else self._renew()
            try:
                got = self.session.get(MAIL + path, params=params or {}, timeout=TIMEOUT_S, allow_redirects=False, stream=True,
                                       headers={"Authorization": "Zoho-oauthtoken " + token,
                                                "Accept": "application/octet-stream" if raw else "application/json"})
                body = self._body(got)
            except Unavailable:
                raise
            except Exception:
                raise Unavailable("no_answer") from None
            if got.status_code != 401:
                break
        if got.status_code in (401, 403):
            raise Unavailable("not_allowed")
        if got.status_code in (400, 404):
            raise Unavailable("not_found")
        if got.status_code != 200:
            raise Unavailable("no_answer")
        if raw:
            return body
        try:
            return json.loads(body)["data"]
        except (ValueError, KeyError, TypeError):
            raise Unavailable("no_answer") from None

    @staticmethod
    def _body(got) -> bytes:
        parts, size = [], 0
        try:
            for part in got.iter_content(65536):
                size += len(part)
                if size > MAX_BYTES:
                    raise Unavailable("too_large")
                parts.append(part)
        finally:
            got.close()
        return b"".join(parts)

    def _in(self, path: str, params=None, **kw):
        """A read inside the named mailbox. A key that opens another mailbox is refused, not used."""
        if self._account is None:
            for row in self._get("") or []:
                if str(row.get("primaryEmailAddress") or "").lower() == self.address and ID.fullmatch(str(row.get("accountId"))):
                    self._account = str(row["accountId"])
            if self._account is None:
                raise Unavailable("wrong_mailbox")
        return self._get(f"/{self._account}{path}", params, **kw)

    @staticmethod
    def _message(folder, message) -> str:
        if not (ID.fullmatch(str(folder)) and ID.fullmatch(str(message))):
            raise Unavailable("not_found")
        return f"/folders/{folder}/messages/{message}"

    def folders(self) -> list:
        return self._in("/folders")

    def view(self, folder, *, start: int, limit: int, unread: bool = False) -> list:
        """Newest first."""
        return self._in("/messages/view", {"folderId": folder, "start": start, "limit": limit, "status": "unread" if unread else "all"})

    def search(self, key: str, *, start: int, limit: int, now_ms: int) -> list:
        """Zoho leaves out the last two minutes unless it is told the time."""
        return self._in("/messages/search", {"searchKey": key, "start": start, "limit": limit, "receivedTime": now_ms})

    def content(self, folder, message) -> str:
        return str((self._in(self._message(folder, message) + "/content", {"includeBlockContent": "true"}) or {}).get("content") or "")

    def attachments(self, folder, message) -> list:
        return (self._in(self._message(folder, message) + "/attachmentinfo") or {}).get("attachments") or []

    def attachment(self, folder, message, attachment) -> bytes:
        if not ID.fullmatch(str(attachment)):
            raise Unavailable("not_found")
        return self._in(f"{self._message(folder, message)}/attachments/{attachment}", raw=True)
