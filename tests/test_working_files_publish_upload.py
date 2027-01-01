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


NOT_FOUND = {"error_summary": "path/not_found/..", "error": {".tag": "path", "path": {".tag": "not_found"}}}


class FakeStore:
    def __init__(self):
        self.files, self.calls, self.fail, self.renewed, self.script = {}, [], {}, 0, {}

    def send(self, url, headers, body):
        name = url.rsplit("/2/", 1)[-1] if "/2/" in url else "token"
        self.calls.append(name)
        if self.script.get(name):
            return self.script[name].pop(0)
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
                return 409, json.dumps(NOT_FOUND).encode(), None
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

    def run(folders=None, **kw):
        manifest = wfp.load_manifest(write(**({"folders": folders} if folders else {})))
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


# ---- Codex's review of pull request 1002, 26 December: four findings and the checks it asked to keep ----

HARBOR = "initiatives/INIT-2026-0099-harbor"


def _said(capsys):
    out = capsys.readouterr()
    return out.out + out.err + (wfp.HOME / "status.json").read_text()


def test_prune_never_reaches_outside_the_approved_folders(desk):
    """Finding 1: a sibling under the same store path was removed by prune."""
    desk["run"]()
    fake = desk["fake"]
    outside = [BASE + "/initiatives/unselected/keep.md", BASE + "/" + HARBOR + "-2/keep.md",
               BASE + "/" + HARBOR + ".md", BASE + "/top-level.md", BASE + "/INITIATIVES/Unselected/Keep2.md"]
    for path in outside:
        fake.files[path] = b"someone else's\n"
    fake.files[BASE + "/" + HARBOR + "/old.md"] = b"really removed by the owner\n"
    out = desk["run"](prune=True)
    assert out["removed"] == 1 and BASE + "/" + HARBOR + "/old.md" not in fake.files
    assert all(path in fake.files for path in outside)
    assert BASE + "/" + wfp.MARKER in fake.files


def test_a_folder_taken_off_the_manifest_is_left_in_the_store_even_with_prune(desk):
    other = desk["src"] / "initiatives" / "INIT-2026-0098-pier"
    other.mkdir()
    (other / "plan.md").write_text("pier\n")
    desk["run"](folders=[HARBOR, "initiatives/INIT-2026-0098-pier"])
    fake = desk["fake"]
    assert BASE + "/initiatives/INIT-2026-0098-pier/plan.md" in fake.files
    out = desk["run"](folders=[HARBOR], prune=True)
    assert out["removed"] == 0 and out["no_longer_in_source"] == 0
    assert BASE + "/initiatives/INIT-2026-0098-pier/plan.md" in fake.files


@pytest.mark.parametrize("which", ["consent", "key"])
@pytest.mark.parametrize("mode", [0o644, 0o640, 0o400, 0o700])
def test_both_private_files_must_be_exactly_0600_before_the_first_request_even_for_a_dry_run(desk, which, mode):
    """Finding 2: a 0644 app key passed a dry run while the token was still current."""
    os.chmod(desk[which], mode)
    with pytest.raises(wfp.Refused):
        desk["run"](dry_run=True)
    assert desk["fake"].calls == []


def test_a_private_file_that_is_a_link_is_refused(desk, tmp_path):
    real = tmp_path / "elsewhere"
    real.write_text(desk["key"].read_text())
    os.chmod(real, 0o600)
    desk["key"].unlink()
    os.symlink(real, desk["key"])
    with pytest.raises(wfp.Refused):
        desk["run"]()
    assert desk["fake"].calls == []


def test_a_renewed_consent_is_private_even_when_an_old_readable_temporary_file_lies_beside_it(desk):
    """Finding 2: a pre-existing 0644 temporary file left the renewed consent readable by others."""
    desk["consent"].write_text(json.dumps({"refresh_token": "r", "access_token": "old", "expires_at": 1}))
    os.chmod(desk["consent"], 0o600)
    stale = desk["consent"].with_name("." + desk["consent"].name + ".tmp")
    stale.write_text("left by an earlier run")
    os.chmod(stale, 0o644)
    desk["run"](dry_run=True)                                   # a dry run renews too
    assert json.loads(desk["consent"].read_text())["access_token"] == "fresh"
    assert stat.S_IMODE(desk["consent"].stat().st_mode) == 0o600
    left = sorted(p.name for p in desk["consent"].parent.iterdir())
    assert left == sorted([desk["consent"].name, desk["key"].name, stale.name])   # no new temporary file stays


def test_a_failed_renewal_leaves_the_old_consent_and_no_temporary_file(desk, monkeypatch):
    desk["consent"].write_text(json.dumps({"refresh_token": "r", "access_token": "old", "expires_at": 1}))
    os.chmod(desk["consent"], 0o600)

    def refuse(_a, _b):
        raise PermissionError(1, "refused")
    monkeypatch.setattr(os, "replace", refuse)
    with pytest.raises(PermissionError):
        desk["run"]()
    assert json.loads(desk["consent"].read_text())["access_token"] == "old"
    assert sorted(p.name for p in desk["consent"].parent.iterdir()) == sorted([desk["consent"].name, desk["key"].name])


def test_a_redirect_is_a_fixed_failure_and_no_second_request_is_made():
    """Finding 3: the two-host rule was checked on the first address only. A local server stands in."""
    import http.server
    import threading
    seen = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append(self.path)
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if self.path == "/first":
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.1:%d/second" % self.server.server_address[1])
                self.end_headers()
            else:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"{}")

        def log_message(self, *_a):
            pass
    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    here = "http://127.0.0.1:%d/" % server.server_address[1]
    try:
        with pytest.raises(wfp.StoreError) as caught:
            wfp._send(here + "first", {}, b"x", hosts=(here,))
    finally:
        server.shutdown()
        server.server_close()
    assert (caught.value.step, caught.value.why) == ("reach the store", "redirect refused")
    assert seen == ["/first"]


def test_an_address_outside_the_two_store_hosts_is_never_asked():
    for url in ("https://example.invalid/2/files/upload", "https://api.dropboxapi.com.example.invalid/2/x",
                "http://api.dropboxapi.com/2/x"):
        with pytest.raises(wfp.StoreError) as caught:
            wfp._send(url, {}, b"")
        assert caught.value.why == "host refused"


@pytest.mark.parametrize("answer, reason", [
    (b'{"error_summary": "path/conflict/fixture/folder/example.md"}', "HTTP 409 conflict"),
    (b'{"error_summary": "fixture/folder/example.md is odd"}', "HTTP 409 other"),
    (b"<html>fixture/folder/example.md</html>", "HTTP 409 other"),
    (b'["fixture/folder/example.md"]', "HTTP 409 other"),
])
def test_a_failure_carries_only_a_known_reason_never_the_stores_own_text(desk, capsys, monkeypatch, answer, reason):
    """Finding 4: the store's error text, which can quote a path, reached the status file."""
    desk["fake"].script["files/list_folder"] = [(409, answer, None)]
    monkeypatch.setattr(wfp, "_send", desk["fake"].send)
    assert wfp.main(["--manifest", str(desk["write"]())]) != 0
    said = _said(capsys)
    assert "upload failed at step 'list the store': " + reason in said
    assert "example.md" not in said and "fixture" not in said and "Traceback" not in said


@pytest.mark.parametrize("page", [
    b"not json", b"[]", b'{"entries": "x", "has_more": false}', b'{"entries": []}',
    b'{"entries": [], "has_more": true}', b'{"entries": [{".tag": "file", "path_display": "/MiniMoi/planning-studio/a.md"}], "has_more": false}',
    b'{"entries": [{".tag": "file", "path_display": "/elsewhere/a.md", "content_hash": "x"}], "has_more": false}',
    b'{"entries": ["x"], "has_more": false}',
])
def test_a_listing_page_that_is_not_whole_stops_the_run_before_any_write(desk, capsys, monkeypatch, page):
    desk["run"]()
    fake, kept = desk["fake"], dict(desk["fake"].files)
    (desk["approved"] / "notes.md").write_text("changed\n")
    fake.calls.clear()
    fake.script["files/list_folder"] = [(200, page, None)]
    monkeypatch.setattr(wfp, "_send", fake.send)
    assert wfp.main(["--manifest", str(desk["write"]()), "--prune"]) != 0
    said = _said(capsys)
    assert "upload failed at step 'list the store': " in said and "Traceback" not in said
    assert fake.files == kept and "files/upload" not in fake.calls and "files/delete_v2" not in fake.calls


def test_a_malformed_renewal_answer_is_a_fixed_failure(desk, capsys, monkeypatch):
    desk["consent"].write_text(json.dumps({"refresh_token": "r", "access_token": "old", "expires_at": 1}))
    os.chmod(desk["consent"], 0o600)
    desk["fake"].script["token"] = [(200, b'{"no": "token"}', None)]
    monkeypatch.setattr(wfp, "_send", desk["fake"].send)
    assert wfp.main(["--manifest", str(desk["write"]())]) != 0
    assert "upload failed at step 'renew the consent': malformed answer" in _said(capsys)
    assert json.loads(desk["consent"].read_text())["access_token"] == "old"


def test_a_pause_asked_by_the_store_then_a_listing_in_two_pages(desk):
    """Kept from Codex's own checks: HTTP 429, then a two-page listing."""
    desk["run"]()
    fake, slept = desk["fake"], []
    paths = sorted(p for p in fake.files if not p.endswith(wfp.MARKER))
    entry = lambda p: {".tag": "file", "path_display": p, "content_hash": store_hash(fake.files[p])}
    fake.script["files/list_folder"] = [
        (429, b"{}", "7"),
        (200, json.dumps({"entries": [entry(paths[0])], "has_more": True, "cursor": "c1"}).encode(), None)]
    fake.script["files/list_folder/continue"] = [
        (200, json.dumps({"entries": [entry(paths[1])], "has_more": False}).encode(), None)]
    manifest = wfp.load_manifest(desk["write"]())
    out = wfp.publish_upload(manifest, store=wfp.Store(manifest["upload"], send=fake.send, sleep=slept.append))
    assert out["copied"] == 0 and slept == [7.0]


def test_the_store_hash_of_empty_and_block_boundary_files(tmp_path):
    for size in (0, wfp.BLOCK - 1, wfp.BLOCK, wfp.BLOCK + 1):
        data = b"k" * size
        path = tmp_path / ("f%d" % size)
        path.write_bytes(data)
        assert wfp.both_ids(path) == (hashlib.sha256(data).hexdigest(), store_hash(data))
    assert store_hash(b"") == hashlib.sha256(b"").hexdigest()


def test_an_edit_between_identification_and_sending_is_refused_and_no_marker_is_written(desk, monkeypatch):
    real = wfp.both_ids

    def identify_then_edit(path):
        ids = real(path)
        if Path(path).name == "notes.md":
            Path(path).write_text("saved again\n")
        return ids
    monkeypatch.setattr(wfp, "both_ids", identify_then_edit)
    with pytest.raises(wfp.Refused):
        desk["run"]()
    assert BASE + "/" + wfp.MARKER not in desk["fake"].files


def test_the_publishers_consent_asks_only_for_listing_and_writing():
    import ast
    source = (ROOT / "scripts/dropbox_oauth_authorize.py").read_text()
    values = [node.value.value for node in ast.parse(source).body if isinstance(node, ast.Assign)
              and [getattr(t, "id", None) for t in node.targets] == ["PUBLISH_SCOPES"]]
    assert values == ["files.metadata.read files.content.write"]
    assert 'elif "--publish" in sys.argv[1:]:' in source and "begin(scopes=PUBLISH_SCOPES)" in source
    # Not in core/: that folder is copied into the services' images, so a constant there would release them.
    assert "PUBLISH_SCOPES" not in (ROOT / "core/shared_files/dropbox_oauth.py").read_text()


# ---- Codex's additional checks at 311b78882: four cases where a malformed answer did not stop the run ----

def _writes(fake):
    return [c for c in fake.calls if c in ("files/upload", "files/delete_v2")]


@pytest.mark.parametrize("answer", [
    {"error_summary": "path/conflict/not_found/...", "error": {".tag": "path", "path": {".tag": "conflict"}}},
    {"error_summary": "path/not_found/.."},                                              # no structured error
    {"error_summary": "path/not_found/..", "error": {".tag": "path", "path": {".tag": "not_found", "x": 1}}},
    {"error_summary": "path/not_found/..", "error": {".tag": "other"}},
    {"error_summary": "not_found", "error": "path/not_found"},
])
@pytest.mark.parametrize("prune", [False, True])
def test_only_an_unambiguous_missing_store_path_counts_as_an_empty_store(desk, answer, prune):
    """Check 1: a 409 whose summary merely contained "not_found" was taken for an empty store and uploads ran."""
    desk["fake"].script["files/list_folder"] = [(409, json.dumps(answer).encode(), None)]
    with pytest.raises(wfp.StoreError) as caught:
        desk["run"](prune=prune)
    assert caught.value.step == "list the store" and _writes(desk["fake"]) == [] and desk["fake"].files == {}


def test_the_plain_missing_store_path_still_means_a_first_publish(desk):
    desk["fake"].script["files/list_folder"] = [(409, json.dumps(NOT_FOUND).encode(), None)]
    assert desk["run"]()["copied"] == 2


@pytest.mark.parametrize("bad", ["", "abc", "G" * 64, "A" * 64, "a" * 63, "a" * 65, None, 5])
@pytest.mark.parametrize("page", [1, 2])
def test_a_file_entry_without_a_proper_content_hash_stops_the_run_before_any_change(desk, bad, page):
    """Check 2: an entry with an empty content hash let prune delete a file and the marker go out."""
    desk["run"]()
    fake = desk["fake"]
    old = BASE + "/" + HARBOR + "/old.md"
    fake.files[old] = b"in the store only\n"
    kept = dict(fake.files)
    good = [{".tag": "file", "path_display": p, "content_hash": store_hash(d)} for p, d in kept.items() if p != old]
    broken = {".tag": "file", "path_display": old, "content_hash": bad}
    if page == 1:
        fake.script["files/list_folder"] = [(200, json.dumps({"entries": good + [broken], "has_more": False}).encode(), None)]
    else:
        fake.script["files/list_folder"] = [(200, json.dumps({"entries": good, "has_more": True, "cursor": "c"}).encode(), None)]
        fake.script["files/list_folder/continue"] = [(200, json.dumps({"entries": [broken], "has_more": False}).encode(), None)]
    (desk["approved"] / "notes.md").write_text("changed\n")
    fake.calls.clear()
    with pytest.raises(wfp.StoreError) as caught:
        desk["run"](prune=True)
    assert (caught.value.step, caught.value.why) == ("list the store", "incomplete listing")
    assert _writes(fake) == [] and fake.files == kept


@pytest.mark.parametrize("answer", [
    {"access_token": "", "expires_in": 3600}, {"access_token": None, "expires_in": 3600},
    {"access_token": 7, "expires_in": 3600}, {"access_token": " padded ", "expires_in": 3600},
    {"access_token": "fresh"}, {"access_token": "fresh", "expires_in": 0}, {"access_token": "fresh", "expires_in": 59},
    {"access_token": "fresh", "expires_in": "3600"}, {"access_token": "fresh", "expires_in": True},
    {"access_token": "fresh", "expires_in": None}, ["fresh"], "fresh",
])
@pytest.mark.parametrize("dry_run", [False, True])
def test_a_renewal_answer_that_is_not_whole_leaves_the_consent_as_it_was_and_asks_the_store_nothing(desk, answer, dry_run):
    """Check 3: an empty or null token replaced the consent file, and "None" was sent as a token."""
    desk["consent"].write_text(json.dumps({"refresh_token": "r", "access_token": "old", "expires_at": 1}))
    os.chmod(desk["consent"], 0o600)
    before = desk["consent"].read_bytes()
    desk["fake"].script["token"] = [(200, json.dumps(answer).encode(), None)]
    with pytest.raises(wfp.StoreError) as caught:
        desk["run"](dry_run=dry_run)
    assert (caught.value.step, caught.value.why) == ("renew the consent", "malformed answer")
    assert desk["consent"].read_bytes() == before and desk["fake"].calls == ["token"]
    assert sorted(p.name for p in desk["consent"].parent.iterdir()) == sorted([desk["consent"].name, desk["key"].name])


@pytest.mark.parametrize("answer", [{}, {"content_hash": "0" * 64}, {"content_hash": ""}, {"content_hash": None}])
def test_success_is_reported_only_when_the_store_confirms_the_markers_content(desk, capsys, monkeypatch, answer):
    """Check 4: an unchanged run whose marker upload answered {} reported success with the old marker in place."""
    desk["run"]()
    fake = desk["fake"]
    old_marker = fake.files[BASE + "/" + wfp.MARKER]
    fake.script["files/upload"] = [(200, json.dumps(answer).encode(), None)]
    with pytest.raises(wfp.StoreError) as caught:
        desk["run"]()
    assert (caught.value.step, caught.value.why) == ("upload the marker", "the store did not confirm the content")
    assert fake.files[BASE + "/" + wfp.MARKER] == old_marker
    fake.script["files/upload"] = [(200, json.dumps(answer).encode(), None)]
    monkeypatch.setattr(wfp, "_send", fake.send)
    assert wfp.main(["--manifest", str(desk["write"]())]) != 0
    said = _said(capsys)
    assert "ok=False" in said and "upload failed at step 'upload the marker': the store did not confirm the content" in said


def test_a_file_upload_the_store_does_not_confirm_stops_the_run_before_the_marker(desk):
    desk["fake"].script["files/upload"] = [(200, b"{}", None)]
    with pytest.raises(wfp.StoreError) as caught:
        desk["run"]()
    assert caught.value.step == "upload a file" and BASE + "/" + wfp.MARKER not in desk["fake"].files


def test_the_publishers_own_hash_of_bytes_agrees_with_its_hash_of_files(tmp_path):
    for size in (0, 1, wfp.BLOCK, wfp.BLOCK + 1):
        path = tmp_path / ("b%d" % size)
        path.write_bytes(b"z" * size)
        assert wfp.store_hash(b"z" * size) == wfp.both_ids(path)[1] == store_hash(b"z" * size)


def test_the_whole_source_takes_new_folders_and_a_checkout_only_by_name(desk):
    (desk["src"] / "START.md").write_text("top\n")
    (desk["src"] / "career" / "checkout" / ".git").mkdir(parents=True)
    (desk["src"] / "career" / "checkout" / "cv.md").write_text("made up\n")
    assert not any("cv.md" in p for p in (desk["run"](["."]), desk["fake"].files)[1])
    assert BASE + "/START.md" in desk["fake"].files
    desk["run"]([".", "career/checkout"])
    assert BASE + "/career/checkout/cv.md" in desk["fake"].files
    (desk["src"] / "START.md").unlink()
    assert desk["run"](["."])["no_longer_in_source"] == 2          # never the marker
    desk["run"]([".", "career/checkout"], prune=True)
    assert BASE + "/" + wfp.MARKER in desk["fake"].files and BASE + "/START.md" not in desk["fake"].files


def test_an_untouched_file_is_not_read_again_and_a_changed_one_is(desk, monkeypatch):
    doc = desk["approved"] / "notes.md"
    for path in (doc, desk["approved"] / "docs" / "SPEC_v1.md"):
        os.utime(path, (1_000_000, 1_000_000))
    real = wfp.time.time
    monkeypatch.setattr(wfp.time, "time", lambda: real() + 60)     # the change time is a minute ago
    desk["run"]()
    read = []
    both = wfp.both_ids
    monkeypatch.setattr(wfp, "both_ids", lambda path: read.append(path.name) or both(path))
    assert desk["run"]()["copied"] == 0 and read == []
    doc.write_text("edited\n")
    assert desk["run"]()["copied"] == 1 and read == ["notes.md"]


def test_a_second_manifest_is_published_on_its_own_and_its_failure_stops_nothing(desk, monkeypatch, capsys):
    done = []
    monkeypatch.setattr(wfp, "publish_upload", lambda m, *, home, **kw: done.append((m["upload"]["path"], home.name)) or {"files": 1})
    home = wfp.HOME
    (home / "manifest.d").mkdir(parents=True)
    (home / "manifest.json").write_text(desk["write"]().read_text())
    (home / "manifest.d" / "broken.json").write_text("{}")
    (home / "manifest.d" / "second.json").write_text(desk["write"](folders=["."]).read_text())
    assert wfp.main([]) == 1
    assert [d[1] for d in done] == [home.name, "second"]
    assert json.loads((home / "status.json").read_text())["ok"] and json.loads((home / "status-second.json").read_text())["ok"]
    assert json.loads((home / "status-broken.json").read_text())["ok"] is False
    done.clear()
    assert wfp.main(["--manifest", str(home / "manifest.d" / "second.json")]) == 0 and len(done) == 1


def test_a_part_that_lies_elsewhere_leaves_the_first_publish_time_alone(desk, tmp_path):
    desk["run"]()
    before = desk["fake"].files[BASE + "/" + wfp.MARKER]
    far = tmp_path / "elsewhere" / "initiatives" / "INIT-2026-0036-pier"
    far.mkdir(parents=True)
    (far / "PLAN.md").write_text("made up\n")
    manifest = wfp.load_manifest(desk["write"](source=str(tmp_path / "elsewhere"), folders=["initiatives/INIT-2026-0036-pier"], marker=False))
    out = wfp.publish_upload(manifest, home=tmp_path / "second",
                             store=wfp.Store(manifest["upload"], send=desk["fake"].send, sleep=lambda _s: None))
    assert out["copied"] == 1 and BASE + "/initiatives/INIT-2026-0036-pier/PLAN.md" in desk["fake"].files
    assert desk["fake"].files[BASE + "/" + wfp.MARKER] == before and BASE + "/initiatives/INIT-2026-0099-harbor/notes.md" in desk["fake"].files


def test_a_paper_named_exactly_may_hold_a_word_but_a_key_file_never_goes(desk):
    paper = "TOKEN_BILLING_CONCEPT.md"
    for name in (paper, "TOKEN_OTHER.md"):
        (desk["approved"] / name).write_text("made up\n")
    manifest = wfp.load_manifest(desk["write"](names_ok=[paper]))
    names = {rel.rsplit("/", 1)[-1] for rel in wfp.walk(manifest)[0]}
    assert paper in names and "TOKEN_OTHER.md" not in names and "api_token.txt" not in names
    for bad in ("*token*", "a/b.md", "token.json", "deploy.pem", "prod.env", ""):
        with pytest.raises(wfp.Refused):
            wfp.load_manifest(desk["write"](names_ok=[bad]))


def test_a_line_that_drops_for_a_moment_does_not_end_the_upload(desk, monkeypatch):
    real, drops = desk["fake"].send, [2]

    def send(url, headers, body):
        if url.endswith("files/upload") and drops[0]:
            drops[0] -= 1
            raise wfp.StoreError("reach the store", "unreachable")
        return real(url, headers, body)
    monkeypatch.setattr(desk["fake"], "send", send)
    assert desk["run"]()["copied"] == 2
    drops[0] = 99
    (desk["approved"] / "notes.md").write_text("again\n")
    with pytest.raises(wfp.StoreError):
        desk["run"]()
    assert drops[0] == 96                                         # three tries, then it says so
