"""Issue 977: the workstation publisher copies only the approved folders, one way, and prints no file name."""
import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("wfp", ROOT / "scripts/operations/working_files_publish.py")
wfp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wfp)


@pytest.fixture
def desk(tmp_path):
    src, dst = tmp_path / "planning", tmp_path / "store" / "MiniMoi" / "planning-studio"
    approved = src / "initiatives" / "INIT-2026-0099-harbor"
    (approved / "docs").mkdir(parents=True)
    (approved / "docs" / "SPEC_v1.md").write_text("spec one\n")
    (approved / "notes.txt").write_text("notes\n")
    (approved / ".git").mkdir()
    (approved / ".git" / "config").write_text("[core]\n")
    (approved / ".DS_Store").write_text("x")
    (approved / "api_token.txt").write_text("not for publishing\n")
    (approved / "deploy.pem").write_text("not for publishing\n")
    (approved / "draft.tmp").write_text("temporary\n")
    (approved / "nested-checkout").mkdir()
    (approved / "nested-checkout" / ".git").write_text("gitdir: elsewhere\n")
    (approved / "nested-checkout" / "inside.md").write_text("in a worktree\n")
    outside = src / "initiatives" / "INIT-2026-0001-private"
    outside.mkdir()
    (outside / "PRIVATE.md").write_text("not approved\n")
    os.symlink(outside / "PRIVATE.md", approved / "link.md")
    dst.mkdir(parents=True)
    manifest = tmp_path / "manifest.json"

    def write(**change):
        manifest.write_text(json.dumps(dict({"source": str(src), "destination": str(dst),
                                             "folders": ["initiatives/INIT-2026-0099-harbor"]}, **change)))
        return manifest
    write()
    return {"src": src, "dst": dst, "approved": approved, "manifest": manifest, "write": write, "tmp": tmp_path}


def published(desk):
    return sorted(p.relative_to(desk["dst"]).as_posix() for p in desk["dst"].rglob("*") if p.is_file())


def test_only_approved_ordinary_files_are_copied(desk):
    out = wfp.publish(wfp.load_manifest(desk["manifest"]), clock=lambda: 1234.5)
    assert published(desk) == ["_minimoi_publish.json", "initiatives/INIT-2026-0099-harbor/docs/SPEC_v1.md",
                               "initiatives/INIT-2026-0099-harbor/notes.txt"]
    assert out["files"] == 2 and out["copied"] == 2 and out["left_out"] >= 6
    marker = json.loads((desk["dst"] / "_minimoi_publish.json").read_text())
    assert marker["published"] == 1234.5 and marker["files"] == 2 and len(marker["digest"]) == 64


def test_second_run_copies_only_the_change_and_never_deletes_unasked(desk):
    m = wfp.load_manifest(desk["manifest"])
    wfp.publish(m)
    assert wfp.publish(m)["copied"] == 0
    spec_file = desk["approved"] / "docs" / "SPEC_v1.md"
    spec_file.write_text("spec one, revised and longer\n")
    (desk["approved"] / "notes.txt").unlink()
    out = wfp.publish(m)
    assert out["copied"] == 1 and out["no_longer_in_source"] == 1 and out["removed"] == 0
    assert (desk["dst"] / "initiatives/INIT-2026-0099-harbor/notes.txt").is_file()
    assert (desk["dst"] / "initiatives/INIT-2026-0099-harbor/docs/SPEC_v1.md").read_text().startswith("spec one, revised")
    assert wfp.publish(m, prune=True)["removed"] == 1                 # only on the owner's word
    assert not (desk["dst"] / "initiatives/INIT-2026-0099-harbor/notes.txt").exists()


def test_dry_run_writes_nothing(desk):
    out = wfp.publish(wfp.load_manifest(desk["manifest"]), dry_run=True)
    assert out["copied"] == 2 and published(desk) == []


@pytest.mark.parametrize("change", [
    {"folders": ["../outside"]}, {"folders": ["initiatives/missing"]}, {"folders": []}, {"folders": ["/etc"]},
    {"source": "relative"}, {"destination": "relative"}])
def test_a_manifest_that_reaches_outside_is_refused(desk, change):
    with pytest.raises(wfp.Refused):
        wfp.load_manifest(desk["write"](**change))


def test_overlapping_folders_and_a_checkout_destination_are_refused(desk):
    with pytest.raises(wfp.Refused):
        wfp.load_manifest(desk["write"](destination=str(desk["src"] / "initiatives")))
    (desk["tmp"] / "store" / ".git").mkdir()
    with pytest.raises(wfp.Refused):
        wfp.load_manifest(desk["write"]())


def test_the_command_prints_counts_and_no_file_name(desk):
    env = dict(os.environ, MINIMOI_WF_HOME=str(desk["tmp"] / "home"))
    done = subprocess.run(["/usr/bin/python3", str(ROOT / "scripts/operations/working_files_publish.py"),
                           "--manifest", str(desk["manifest"])], env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert "copied=2" in done.stdout and "ok=True" in done.stdout
    assert "SPEC" not in done.stdout and "INIT-" not in done.stdout and "harbor" not in done.stdout
    status = json.loads((desk["tmp"] / "home" / "status.json").read_text())
    assert status["ok"] is True and status["job"] == "working-files-publish" and "SPEC" not in json.dumps(status)
    missing = subprocess.run(["/usr/bin/python3", str(ROOT / "scripts/operations/working_files_publish.py"),
                              "--manifest", str(desk["tmp"] / "none.json")], env=env, capture_output=True, text=True)
    assert missing.returncode == 1 and "ok=False" in missing.stdout


def test_documents_only_publishes_the_named_kinds_and_nothing_else(desk):
    (desk["approved"] / "run.log").write_text("log\n")
    (desk["approved"] / "tool.py").write_text("code\n")
    (desk["approved"] / "docs" / "PLAN.MD").write_text("upper case\n")
    out = wfp.publish(wfp.load_manifest(desk["write"](include=["*.md"])))
    assert published(desk) == ["_minimoi_publish.json", "initiatives/INIT-2026-0099-harbor/docs/PLAN.MD",
                               "initiatives/INIT-2026-0099-harbor/docs/SPEC_v1.md"]
    assert out["files"] == 2
    (desk["approved"] / "secret_notes.md").write_text("still never published\n")      # the never rules stay on top
    assert wfp.publish(wfp.load_manifest(desk["write"](include=["*.md"])))["files"] == 2
    for bad in ("*.md", [""], [3]):
        with pytest.raises(wfp.Refused):
            wfp.load_manifest(desk["write"](include=bad))


def test_a_refused_replace_leaves_no_half_made_copy(desk, monkeypatch):
    manifest = wfp.load_manifest(desk["write"]())

    def refuse(_a, _b):
        raise PermissionError(1, "refused")
    monkeypatch.setattr(os, "replace", refuse)
    with pytest.raises(PermissionError):
        wfp.publish(manifest)
    assert not list(manifest["destination"].rglob("*.publishing"))
