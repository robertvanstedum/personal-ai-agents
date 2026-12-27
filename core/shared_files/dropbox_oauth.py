"""Dropbox OAuth 2 PKCE with offline refresh. Synthetic HTTP in tests.

Consent is owner-browser only. App key comes from env or a 0600 file.
Refresh and access tokens live in FileSecretStore. Staging flag stays off
until enroll is approved separately.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from .register import ALLOWED_APP
from .secret_store import FileSecretStore, SecretRefused

AUTHORIZE = "https://www.dropbox.com/oauth2/authorize"
TOKEN = "https://api.dropboxapi.com/oauth2/token"
REDIRECT = "http://127.0.0.1:18791/oauth/dropbox"
SCOPES = (
    "account_info.read files.metadata.read files.metadata.write "
    "files.content.read files.content.write sharing.read"
)
# Issue 977: the first delivery only reads, so its consent carries no write scope.
READ_SCOPES = "account_info.read files.metadata.read files.content.read sharing.read"
# Issue 977, the workstation publisher's upload route: list the store's files and their content hashes
# (files.metadata.read), upload and remove files (files.content.write). Nothing else: it reads no file content,
# no account details and no sharing settings.
PUBLISH_SCOPES = "files.metadata.read files.content.write"
APP_KEY_ENV = "MINIMOI_DROPBOX_APP_KEY"
APP_KEY_FILE_ENV = "MINIMOI_DROPBOX_APP_KEY_FILE"
STORE_ENV = "MINIMOI_DROPBOX_OAUTH_STORE"
REDIRECT_ENV = "MINIMOI_DROPBOX_REDIRECT"
KEYRING_SERVICE = "dropbox"
KEYRING_APP_KEY = "app_key"


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def pkce() -> tuple[str, str]:
    verifier = _b64(secrets.token_bytes(32))
    challenge = _b64(hashlib.sha256(verifier.encode()).digest())
    return verifier, challenge


def app_key(environ=None) -> str:
    """Env, 0600 file, then the MiniMoi secret chain (Keychain on Mac).

    Named ``MINIMOI_ROLE`` uses ``get_secret(..., environment_scoped=True)`` so
    standby never reads production SSM. Unset role uses Keychain only.
    """
    env = os.environ if environ is None else environ
    raw = (env.get(APP_KEY_ENV) or "").strip()
    if raw and "\n" not in raw:
        return raw
    path = env.get(APP_KEY_FILE_ENV)
    if path:
        p = Path(path)
        if p.is_file() and not (p.stat().st_mode & 0o077):
            key = p.read_text().strip()
            if key and "\n" not in key:
                return key
        raise SecretRefused("dropbox app key was not supplied")
    try:
        from core.get_secret import get_secret, _from_keyring
        role = env.get("MINIMOI_ROLE")
        if role in ("standby", "production"):
            key = get_secret(APP_KEY_ENV, KEYRING_SERVICE, KEYRING_APP_KEY,
                             environment_scoped=True)
        else:
            key = _from_keyring(KEYRING_SERVICE, KEYRING_APP_KEY)
        if isinstance(key, str) and key.strip() and "\n" not in key.strip():
            return key.strip()
    except Exception as exc:
        raise SecretRefused("dropbox app key was not supplied") from exc
    raise SecretRefused("dropbox app key was not supplied")


def authorize_url(*, client_id: str, redirect_uri: str, state: str, challenge: str,
                  scopes: str = SCOPES) -> str:
    if not client_id or not redirect_uri or not state or not challenge:
        raise SecretRefused("oauth session incomplete")
    query = urllib.parse.urlencode({
        "client_id": client_id,
        "response_type": "code",
        "token_access_type": "offline",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "redirect_uri": redirect_uri,
        "state": state,
        "scope": scopes,
    })
    return AUTHORIZE + "?" + query


def _form_post(url, fields, *, post=None):
    if url != TOKEN:
        raise SecretRefused("oauth host refused")
    body = urllib.parse.urlencode(fields).encode()
    if post is not None:
        raw = post(url, body)
        return json.loads(raw.decode())
    req = urllib.request.Request(url, data=body, method="POST")
    req.add_header("Content-Type", "application/x-www-form-urlencoded")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return json.loads(resp.read().decode())
    except (urllib.error.URLError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SecretRefused("oauth token exchange failed") from exc


def _record(payload: dict, *, now: float) -> dict:
    refresh = payload.get("refresh_token")
    access = payload.get("access_token")
    expires = payload.get("expires_in")
    account = payload.get("account_id")
    if not isinstance(refresh, str) or not refresh or not isinstance(access, str) or not access:
        raise SecretRefused("oauth refresh was not issued")
    try:
        lifetime = int(expires)
    except (TypeError, ValueError):
        lifetime = 14400
    if lifetime < 60:
        raise SecretRefused("oauth refresh was not issued")
    out = {
        "app": ALLOWED_APP,
        "refresh_token": refresh,
        "access_token": access,
        "expires_at": int(now) + lifetime,
    }
    if isinstance(account, str) and account.startswith("dbid:"):
        out["account_id"] = account
    return out


def exchange_code(*, client_id: str, redirect_uri: str, code: str, verifier: str,
                  now=None, post=None) -> dict:
    if not code or not verifier:
        raise SecretRefused("oauth session incomplete")
    payload = _form_post(TOKEN, {
        "grant_type": "authorization_code",
        "code": code,
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "code_verifier": verifier,
    }, post=post)
    return _record(payload, now=time.time() if now is None else now)


def refresh_access(record: dict, *, client_id: str, now=None, post=None) -> dict:
    refresh = record.get("refresh_token") if isinstance(record, dict) else None
    if not isinstance(refresh, str) or not refresh:
        raise SecretRefused("oauth refresh was not issued")
    payload = _form_post(TOKEN, {
        "grant_type": "refresh_token",
        "refresh_token": refresh,
        "client_id": client_id,
    }, post=post)
    if not payload.get("refresh_token"):
        payload = dict(payload, refresh_token=refresh)
    return _record(payload, now=time.time() if now is None else now)


def begin(environ=None, *, scopes: str = SCOPES) -> dict:
    env = os.environ if environ is None else environ
    client_id = app_key(env)
    redirect = (env.get(REDIRECT_ENV) or REDIRECT).strip()
    verifier, challenge = pkce()
    state = _b64(secrets.token_bytes(24))
    return {
        "client_id": client_id,
        "redirect_uri": redirect,
        "verifier": verifier,
        "state": state,
        "url": authorize_url(client_id=client_id, redirect_uri=redirect,
                             state=state, challenge=challenge, scopes=scopes),
    }


def finish(session: dict, *, code: str, state: str, now=None, post=None) -> dict:
    if not isinstance(session, dict) or state != session.get("state"):
        raise SecretRefused("oauth state mismatch")
    return exchange_code(
        client_id=session["client_id"], redirect_uri=session["redirect_uri"],
        code=code, verifier=session["verifier"], now=now, post=post)


def access_token(environ=None, *, now=None, post=None, store=None) -> str:
    env = os.environ if environ is None else environ
    clock = time.time() if now is None else now
    if store is None:
        raw = env.get(STORE_ENV)
        if not raw:
            raise SecretRefused("secret missing")
        store = FileSecretStore(raw)
    record = store.read()
    if int(record.get("expires_at") or 0) > clock + 60:
        token = record.get("access_token")
        if isinstance(token, str) and token:
            return token
    fresh = refresh_access(record, client_id=app_key(env), now=clock, post=post)
    store.write(fresh)
    return fresh["access_token"]
