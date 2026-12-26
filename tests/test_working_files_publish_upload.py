"""The publisher's upload route: files go to the store over its API, never through the store's local folder.

Issue 977. A fake store stands in for the API; no network is used.
"""
import hashlib
import importlib.util
import json
import os
import stat
from pathlib import Path
from urllib.parse import parse_qs

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("wfp_upload", ROOT / "scripts/operations/working_files_publish.py")
wfp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wfp)

BASE = "/MiniMoi/planning-studio"


def store_hash(data: bytes) -> str:
    blocks = b"".join(hashlib.sha256(data[i:i + wfp.BLOCK]).digest() for i in range(0, len(data), wfp.BLOCK))
    return hashlib.sha256(blocks).hexdigest()


class FakeStore:
    def __init__(self):
        self.files, self.calls, self.fail, self.renewed = {}, [], {}, 0

    def send(self, url, headers, body):
        name = url.rsplit("/2/", 1)[-1] if "/2/" in url else "token"
        self.calls.append(name)
        if name in self.fail:
            return self.fail[name], b'{"error_summary": "path/conflict/file/..."}', None
        if name == "token":
            assert parse_qs(body.decode())["client_id"] == ["app-key"]
            self.renewed += 1
            return 200, json.dumps({"access_token": "fresh", "expires_in": 14400}).encode(), None
        assert headers["Authorization"] in ("Bearer fresh", "Bearer current")
        if name == "files/list_folder":
            assert json.loads(body)["path"] == BASE and json.loads(body)["recursive"] is True
            if not self.files:
                return 409, b'{"error_summary": "path/not_found/.."}', None
            entries = [{".tag": "file", "path_display": p, "content_hash": store_hash(d)} for p, d in self.files.items()]
            entries.append({".tag": "folder", "path_display": BASE + "/initiatives"})
            return 200, json.dumps({"entries": entries, "has_more": False}).encode(), None
        if name == "files/upload":
            arg = json.loads(headers["Dropbox-API-Arg"])
            assert arg["mode"] == "overwrite" and arg["path"].startswith(BASE + "/")
            self.files[arg["path"]] = body
            return 200, json.dumps({"content_hash": store_hash(body)}).encode(), None
        if name == "files/delete_v2":
            del self.files[json.loads(body)["path"]]
            return 200, b"{}", None
        raise AssertionError(name)


def _no_network(*_a, **_k):
    raise AssertionError("a test reached for the network")


@pytest.fixture
def desk(tmp_path, monkeypatch):
    monkeypatch.setattr(wfp, "HOME", tmp_path / "wf-home")
    monkeypatch.setattr(wfp, "_send", _no_network)
    src = tmp_path / "planning"
    approved = src / "initiatives" / "INIT-2026-0099-harbor"
    (approved / "docs").mkdir(parents=True)
    (approved / "docs" / "SPEC_v1.md").write_text("spec one\n")
    (approved / "notes.md").write_text("notes\n")
    (approved / "api_token.txt").write_text("not for publishing\n")
    secrets = tmp_path / "secrets"
    secrets.mkdir()
    consent, key = secrets / "write-consent.json", secrets / "app-key"
    consent.write_text(json.dumps({"refresh_token": "r", "access_token": "current", "expires_at": 4102444800}))
    key.write_text("app-key\n")
    os.chmod(consent, 0o600), os.chmod(key, 0o600)
    path = tmp_path / "manifest.json"

    def write(**change):
        path.write_text(json.dumps(dict({"source": str(src), "folders": ["initiatives/INIT-2026-0099-harbor"],
                                         "upload": {"consent": str(consent), "app_key_file": str(key),
                                                    "path": BASE}}, **change)))
        return path
    fake = FakeStore()

    def run(**kw):
        manifest = wfp.load_manifest(write())
        return wfp.publish_upload(manifest, store=wfp.Store(manifest["upload"], send=fake.send, sleep=lambda _s: None), **kw)
    return {"src": src, "approved": approved, "write": write, "fake": fake, "run": run, "consent": consent, "key": key}


def test_first_run_uploads_every_approved_file_and_the_marker_last_then_nothing_but_the_marker(desk):
    out = desk["run"]()
    fake = desk["fake"]
    assert (out["files"], out["copied"], out["route"]) == (2, 2, "upload")
    assert sorted(fake.files) == [BASE + "/" + wfp.MARKER, BASE + "/initiatives/INIT-2026-0099-harbor/docs/SPEC_v1.md",
                                  BASE + "/initiatives/INIT-2026-0099-harbor/notes.md"]
    assert fake.calls[0] == "files/list_folder" and fake.calls[-1] == "files/upload"
    assert not any("token" in p for p in fake.files)                       # the never-publish rules still hold
    fake.calls.clear()
    assert desk["run"]()["copied"] == 0
    assert fake.calls == ["files/list_folder", "files/upload"]             # only the marker goes again


def test_a_quick_same_size_edit_is_seen_because_content_is_compared(desk):
    desk["run"]()
    doc = desk["approved"] / "notes.md"
    before = doc.stat()
    doc.write_text("NOTES\n")
    os.utime(doc, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert desk["run"]()["copied"] == 1
    assert desk["fake"].files[BASE + "/initiatives/INIT-2026-0099-harbor/notes.md"] == b"NOTES\n"


def test_a_store_that_cannot_be_listed_changes_nothing_and_the_failure_names_the_step(desk, capsys, monkeypatch):
    desk["run"]()
    fake, kept = desk["fake"], dict(desk["fake"].files)
    (desk["approved"] / "notes.md").write_text("changed\n")
    fake.fail["files/list_folder"] = 500
    with pytest.raises(wfp.StoreError) as caught:
        desk["run"](prune=True)
    assert caught.value.step == "list the store" and fake.files == kept
    monkeypatch.setattr(wfp, "_send", fake.send)
    wfp.main(["--manifest", str(desk["write"]())])
    said = capsys.readouterr()
    said = said.out + said.err + (wfp.HOME / "status.json").read_text()
    assert "upload failed at step 'list the store': HTTP 500" in said
    assert "INIT-2026-0099" not in said and "notes.md" not in said


def test_removal_only_with_prune_and_never_after_an_incomplete_scan(desk):
    desk["run"]()
    fake = desk["fake"]
    gone = BASE + "/initiatives/INIT-2026-0099-harbor/notes.md"
    (desk["approved"] / "notes.md").unlink()
    out = desk["run"]()
    assert out["no_longer_in_source"] == 1 and gone in fake.files
    os.rename(desk["approved"], desk["approved"].with_name("moved"))
    kept = dict(fake.files)
    with pytest.raises(wfp.Refused):
        desk["run"](prune=True)
    assert fake.files == kept
    os.rename(desk["approved"].with_name("moved"), desk["approved"])
    assert desk["run"](prune=True)["removed"] == 1 and gone not in fake.files


def test_an_expired_consent_is_renewed_and_kept_private(desk):
    desk["consent"].write_text(json.dumps({"refresh_token": "r", "access_token": "old", "expires_at": 1}))
    os.chmod(desk["consent"], 0o600)
    desk["run"]()
    assert desk["fake"].renewed == 1
    assert json.loads(desk["consent"].read_text())["access_token"] == "fresh"
    assert stat.S_IMODE(desk["consent"].stat().st_mode) == 0o600


def test_a_consent_file_others_can_read_is_refused_before_anything_is_sent(desk):
    os.chmod(desk["consent"], 0o644)
    with pytest.raises(wfp.Refused):
        desk["run"]()
    assert desk["fake"].calls == []


def test_the_manifest_takes_a_folder_or_an_upload_never_both_and_no_path_that_climbs(desk, tmp_path):
    (tmp_path / "store").mkdir()
    with pytest.raises(wfp.Refused):
        wfp.load_manifest(desk["write"](destination=str(tmp_path / "store")))
    for bad in ("/MiniMoi/../other", "MiniMoi", "/MiniMoi/"):
        with pytest.raises(wfp.Refused):
            wfp.load_manifest(desk["write"](upload={"consent": str(desk["consent"]),
                                                    "app_key_file": str(desk["key"]), "path": bad}))


def test_the_store_content_hash_matches_the_stores_published_rule():
    # One block: sha256 of the sha256 digest of the content.
    assert wfp.both_ids.__doc__ and store_hash(b"abc") == hashlib.sha256(hashlib.sha256(b"abc").digest()).hexdigest()
