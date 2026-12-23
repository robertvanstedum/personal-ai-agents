"""Dropbox PKCE consent. Fake token HTTP only. No live Dropbox, no printed secrets."""
import json
import os
import stat
from urllib.parse import parse_qs, urlparse

import pytest

from core.shared_files.dropbox_oauth import (
    APP_KEY_ENV, APP_KEY_FILE_ENV, AUTHORIZE, REDIRECT, SCOPES, STORE_ENV, TOKEN,
    access_token, app_key, authorize_url, begin, exchange_code, finish, pkce,
    refresh_access,
)
from core.shared_files.host_dropbox import FLAG, TOKEN_ENV, _token, enroll
from core.shared_files.secret_store import FileSecretStore, MemorySecretStore, SecretRefused
from tests.shared_files.test_dropbox_register import FakeHTTP, _write


def test_authorize_url_is_offline_pkce():
    url = authorize_url(client_id="key", redirect_uri=REDIRECT, state="st", challenge="ch")
    parts = urlparse(url)
    q = parse_qs(parts.query)
    assert url.startswith(AUTHORIZE)
    assert q["token_access_type"] == ["offline"]
    assert q["code_challenge_method"] == ["S256"]
    assert q["code_challenge"] == ["ch"]
    assert q["redirect_uri"] == [REDIRECT]
    assert "files.metadata.read" in q["scope"][0]
    assert "sharing.read" in q["scope"][0]
    assert SCOPES.split()[0] == "account_info.read"


def test_app_key_file_must_be_owner_only(tmp_path):
    path = tmp_path / "app-key"
    path.write_text("appkey")
    os.chmod(path, 0o644)
    with pytest.raises(SecretRefused):
        app_key({APP_KEY_FILE_ENV: str(path)})
    os.chmod(path, 0o600)
    assert app_key({"MINIMOI_DROPBOX_APP_KEY_FILE": str(path)}) == "appkey"


def test_exchange_requires_refresh_token():
    def post(url, body):
        assert url == TOKEN
        return json.dumps({"access_token": "a", "expires_in": 14400}).encode()
    with pytest.raises(SecretRefused):
        exchange_code(client_id="k", redirect_uri=REDIRECT, code="c", verifier="v", post=post)


def test_exchange_and_refresh_keep_offline_grant():
    calls = []

    def post(url, body):
        calls.append(body.decode())
        if "grant_type=authorization_code" in body.decode():
            return json.dumps({
                "access_token": "a1", "refresh_token": "r1", "expires_in": 14400,
                "account_id": "dbid:aa",
            }).encode()
        return json.dumps({"access_token": "a2", "expires_in": 14400}).encode()

    first = exchange_code(client_id="k", redirect_uri=REDIRECT, code="c", verifier="v",
                          now=1_000, post=post)
    assert first["refresh_token"] == "r1" and first["access_token"] == "a1"
    assert first["account_id"] == "dbid:aa" and first["expires_at"] == 1_000 + 14400
    second = refresh_access(first, client_id="k", now=2_000, post=post)
    assert second["refresh_token"] == "r1" and second["access_token"] == "a2"
    assert "code_verifier=v" in calls[0]


def test_finish_rejects_wrong_state():
    session = {"client_id": "k", "redirect_uri": REDIRECT, "verifier": "v", "state": "one"}
    with pytest.raises(SecretRefused):
        finish(session, code="c", state="two")


def test_file_store_refuses_group_readable(tmp_path):
    path = tmp_path / "oauth.json"
    store = FileSecretStore(path)
    store.write({"refresh_token": "r", "access_token": "a"})
    assert oct(path.stat().st_mode & 0o777) == "0o600"
    os.chmod(path, stat.S_IRUSR | stat.S_IRGRP)
    with pytest.raises(SecretRefused):
        store.read()


def test_access_token_refreshes_near_expiry(tmp_path, monkeypatch):
    monkeypatch.setenv(APP_KEY_ENV, "appkey")
    store = MemorySecretStore()
    store.write({"refresh_token": "r", "access_token": "old", "expires_at": 5000})

    def post(url, body):
        return json.dumps({"access_token": "new", "refresh_token": "r", "expires_in": 14400}).encode()

    env = {APP_KEY_ENV: "appkey"}
    assert access_token(env, now=1, post=post, store=store) == "old"
    assert access_token(env, now=4960, post=post, store=store) == "new"
    assert store.read()["access_token"] == "new"


def test_enroll_uses_oauth_store_when_flag_on(tmp_path, monkeypatch):
    path, _token_file = _write(tmp_path)
    store_path = tmp_path / "oauth.json"
    FileSecretStore(store_path).write({
        "refresh_token": "r", "access_token": "secret-token", "expires_at": 9_999_999_999,
    })
    env = {
        FLAG: "1",
        "MINIMOI_DROPBOX_REGISTRY": str(path),
        STORE_ENV: str(store_path),
        APP_KEY_ENV: "appkey",
    }
    monkeypatch.delenv(TOKEN_ENV, raising=False)
    assert _token(env) == "secret-token"
    receipt = enroll(env, transport=__import__("core.shared_files.dropbox_live", fromlist=["DropboxLive"]).DropboxLive(
        "secret-token", post=FakeHTTP()))
    assert receipt["workspaces"] == ["Planning", "Professional"]


def test_app_key_uses_keychain_when_role_unset(monkeypatch):
    monkeypatch.delenv(APP_KEY_ENV, raising=False)
    monkeypatch.delenv(APP_KEY_FILE_ENV, raising=False)
    monkeypatch.delenv("MINIMOI_ROLE", raising=False)
    monkeypatch.setattr("core.get_secret._from_keyring", lambda service, account: "fromchain" if (service, account) == ("dropbox", "app_key") else None)
    assert app_key({}) == "fromchain"


def test_begin_builds_a_localhost_session(monkeypatch):
    monkeypatch.setenv(APP_KEY_ENV, "appkey")
    session = begin()
    assert session["redirect_uri"] == REDIRECT
    assert "code_challenge=" in session["url"]
    verifier, challenge = pkce()
    assert verifier and challenge and verifier != challenge
