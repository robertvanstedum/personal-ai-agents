"""R06 registry and live enroll. All HTTP is faked. No token in assertions."""
import json
import os
import stat

import pytest

from core.shared_files.broker import Context
from core.shared_files.dropbox_live import DropboxLive
from core.shared_files.host_dropbox import FLAG, REGISTRY_ENV, TOKEN_ENV, enroll, enabled, registry
from core.shared_files.register import load


def _registry():
    return {
        "owner": "fixture",
        "app": "MiniMoi Working Files",
        "account": "dbid:aa",
        "workspaces": [
            {
                "workspace": "Planning",
                "root": "MiniMoi/planning-studio",
                "folder_id": "id:plan",
                "grants": {"MC": ["read", "create", "revise"], "CoS": ["read", "create", "revise"]},
            },
            {
                "workspace": "Professional",
                "root": "MiniMoi/minimoi-private/professional",
                "folder_id": "id:prof",
                "grants": {"MC": ["read", "create", "revise"], "CoS": ["read", "create", "revise"]},
            },
        ],
    }


def _write(tmp_path, data=None, mode=0o600):
    path = tmp_path / "registry.json"
    path.write_text(json.dumps(data or _registry()))
    token = tmp_path / "token"
    token.write_text("secret-token")
    os.chmod(token, mode)
    return path, token


def test_load_two_roots_and_deny_builders(tmp_path):
    path, _ = _write(tmp_path)
    reg = load(path)
    assert set(reg["approved"]) == {"Planning", "Professional"}
    assert ("MC", "Planning") in reg["grants"]
    assert ("Grok", "Planning") not in reg["grants"]
    bad = _registry()
    bad["workspaces"][0]["grants"]["Grok"] = ["read"]
    (tmp_path / "bad.json").write_text(json.dumps(bad))
    with pytest.raises(PermissionError):
        load(tmp_path / "bad.json")


def test_flag_off_and_world_readable_token_fail_closed(tmp_path):
    path, token = _write(tmp_path)
    assert enabled({}) is False
    with pytest.raises(PermissionError):
        enroll({REGISTRY_ENV: str(path), TOKEN_ENV: str(token)})
    os.chmod(token, stat.S_IRUSR | stat.S_IRGRP)
    with pytest.raises(PermissionError):
        enroll({FLAG: "1", REGISTRY_ENV: str(path), TOKEN_ENV: str(token)})


class FakeHTTP:
    def __init__(self, shared=False, account="dbid:aa"):
        self.shared = shared
        self.account = account
        self.calls = []

    def __call__(self, url, token, payload, *, content, arg=None):
        assert token == "secret-token"
        self.calls.append(url)
        if url.endswith("users/get_current_account"):
            return json.dumps({"account_id": self.account}).encode(), "{}"
        if url.endswith("files/get_metadata"):
            path = (payload or {}).get("path")
            ident = "id:plan" if "planning" in path or path == "/planning-studio" else "id:prof"
            sharing = {"read_only": False} if self.shared else None
            return json.dumps({".tag": "folder", "id": ident, "sharing_info": sharing}).encode(), "{}"
        if url.endswith("sharing/list_shared_links"):
            links = [{"url": "https://example.invalid"}] if self.shared else []
            return json.dumps({"links": links, "has_more": False}).encode(), "{}"
        if url.endswith("files/list_folder"):
            return json.dumps({"entries": [{"id": "id:a", "rev": "r1", ".tag": "file"}],
                               "cursor": "c1", "has_more": False}).encode(), "{}"
        raise AssertionError(url)


def test_enroll_verifies_both_folders(tmp_path):
    path, token = _write(tmp_path)
    env = {FLAG: "1", REGISTRY_ENV: str(path), TOKEN_ENV: str(token)}
    assert registry(env)["account"] == "dbid:aa"
    receipt = enroll(env, transport=DropboxLive("secret-token", post=FakeHTTP()))
    assert receipt["workspaces"] == ["Planning", "Professional"]
    assert receipt["folder_ids"]["Planning"] == "id:plan"
    assert Context("Grok", owner="fixture").actor == "Grok"


def test_enroll_refuses_incomplete_sharing_evidence(tmp_path):
    from core.shared_files.dropbox_adapter import Folder, Gap
    folder = Folder("dbid:synthetic", "MiniMoi Working Files", "id:demo",
                    "MiniMoi/planning-studio", "Planning")

    def post(url, token, payload, **kw):
        if url.endswith("users/get_current_account"):
            data = {"account_id": "dbid:synthetic"}
        elif url.endswith("files/get_metadata"):
            data = {".tag": "folder", "id": "id:demo"}
        elif url.endswith("sharing/list_shared_links"):
            data = post.links
        else:
            raise AssertionError("unexpected request")
        return json.dumps(data).encode(), {}

    for links in ({}, {"links": [], "has_more": True}):
        post.links = links
        with pytest.raises((PermissionError, Gap)):
            DropboxLive("fixture", post=post).enroll(folder)


def test_load_rejects_the_short_app_name(tmp_path):
    bad = _registry()
    bad["app"] = "MiniMoi"
    (tmp_path / "short.json").write_text(json.dumps(bad))
    with pytest.raises(PermissionError):
        load(tmp_path / "short.json")


def test_enroll_refuses_shared_links_and_wrong_account(tmp_path):
    path, token = _write(tmp_path)
    env = {FLAG: "1", REGISTRY_ENV: str(path), TOKEN_ENV: str(token)}
    with pytest.raises(PermissionError):
        enroll(env, transport=DropboxLive("secret-token", post=FakeHTTP(shared=True)))
    with pytest.raises(PermissionError):
        enroll(env, transport=DropboxLive("secret-token", post=FakeHTTP(account="dbid:other")))


def test_discover_lists_folder_ids(tmp_path):
    live = DropboxLive("secret-token", post=FakeHTTP())
    found = live.discover("dbid:aa")
    assert found["workspaces"]["Planning"]["folder_id"] == "id:plan"
    assert found["workspaces"]["Professional"]["root"].endswith("professional")


def test_live_coverage_never_claims_complete(tmp_path):
    folder = load(_write(tmp_path)[0])["approved"]["Planning"]
    live = DropboxLive("secret-token", post=FakeHTTP())
    proof = live.coverage(folder, None, "c1")
    assert proof.complete is False and proof.end == "c1"
    assert proof.chains["id:a"] == ("r1",)
