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


@pytest.fixture(autouse=True)
def own_home(tmp_path, monkeypatch):
    """The publisher's own record stays in the test folder, never in the workstation's real one."""
    monkeypatch.setattr(wfp, "HOME", tmp_path / "wf-home")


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


def test_a_refused_operation_is_named_by_its_step_and_never_by_a_path(desk, monkeypatch, capsys):
    """Codex's release review: the log said EPERM and not which operation was refused."""
    path = desk["write"]()

    real = os.replace

    def refuse(a, b):
        if desk["dst"] not in Path(b).parents:
            return real(a, b)                  # the status file, outside the store, is still written
        raise PermissionError(1, "refused", str(desk["dst"] / "PRIVATE-NAME.md"))
    monkeypatch.setattr(os, "replace", refuse)
    with pytest.raises(PermissionError) as caught:
        wfp.publish(wfp.load_manifest(path))
    assert caught.value.step == "replace the store copy with the new copy"
    wfp.main(["--manifest", str(path)])
    said = capsys.readouterr()
    said = said.out + said.err + (wfp.HOME / "status.json").read_text()
    assert "copy failed at step 'replace the store copy with the new copy': PermissionError (EPERM)" in said
    assert "PRIVATE-NAME" not in said and str(desk["dst"]) not in said


def test_store_copies_that_cannot_be_read_are_counted(desk, monkeypatch):
    manifest = wfp.load_manifest(desk["write"]())
    wfp.publish(manifest)
    (wfp.HOME / wfp.LEDGER).unlink()
    real = wfp.content_id

    def refuse(path):
        if desk["dst"] in Path(path).parents and not Path(path).name.endswith(".publishing"):
            raise PermissionError(1, "refused")
        return real(path)
    monkeypatch.setattr(wfp, "content_id", refuse)
    out = wfp.publish(manifest)
    assert out["store_copies_unreadable"] == out["copied"] == out["files"] > 0


def _marker(desk):
    return (desk["dst"] / wfp.MARKER).read_text()


@pytest.mark.parametrize("prune", [False, True])
def test_a_source_folder_that_went_missing_changes_nothing(desk, prune):
    """Codex's case, PR 983: an incomplete scan must not remove published copies or move the marker."""
    manifest = wfp.load_manifest(desk["manifest"])
    wfp.publish(manifest)
    before, marker = published(desk), _marker(desk)
    away = desk["tmp"] / "moved-away"
    desk["approved"].rename(away)
    with pytest.raises(wfp.Refused):
        wfp.publish(manifest, prune=prune)
    assert published(desk) == before and _marker(desk) == marker
    away.rename(desk["approved"])
    assert wfp.publish(manifest, prune=prune)["removed"] == 0


@pytest.mark.parametrize("prune", [False, True])
def test_an_unreadable_nested_folder_changes_nothing(desk, prune):
    manifest = wfp.load_manifest(desk["manifest"])
    wfp.publish(manifest)
    before, marker = published(desk), _marker(desk)
    (desk["approved"] / "notes.txt").write_text("notes, second text\n")
    nested = desk["approved"] / "docs"
    nested.chmod(0)
    try:
        with pytest.raises(wfp.Refused):
            wfp.publish(manifest, prune=prune)
    finally:
        nested.chmod(0o755)
    assert published(desk) == before and _marker(desk) == marker
    assert (desk["dst"] / "initiatives/INIT-2026-0099-harbor/notes.txt").read_text() == "notes\n"


def test_a_folder_that_may_not_be_entered_is_refused_on_an_older_python(desk, monkeypatch):
    """Before Python 3.12 a look inside a folder that may not be entered raises; CI and the workstation run older."""
    manifest = wfp.load_manifest(desk["manifest"])
    wfp.publish(manifest)
    before, marker = published(desk), _marker(desk)
    real = wfp.Path.exists

    def exists(self, *args, **kwargs):
        if self.name == ".git" and self.parent.name == "docs":
            raise PermissionError(13, "Permission denied")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(wfp.Path, "exists", exists)
    with pytest.raises(wfp.Refused, match="a folder could not be read"):
        wfp.publish(manifest)
    assert published(desk) == before and _marker(desk) == marker


def test_a_folder_left_out_by_name_is_not_looked_into(desk, monkeypatch):
    manifest = wfp.load_manifest(desk["manifest"])
    shut = desk["approved"] / sorted(wfp.NEVER_DIRS)[0]
    shut.mkdir()
    real = wfp.Path.exists

    def exists(self, *args, **kwargs):
        if self.parent == shut:
            raise PermissionError(13, "Permission denied")
        return real(self, *args, **kwargs)

    monkeypatch.setattr(wfp.Path, "exists", exists)
    assert wfp.publish(manifest)["left_out"] >= 1        # refused before this fix was ordered so


def test_prune_still_removes_a_file_the_owner_really_removed(desk):
    manifest = wfp.load_manifest(desk["manifest"])
    wfp.publish(manifest)
    (desk["approved"] / "notes.txt").unlink()
    assert wfp.publish(manifest)["no_longer_in_source"] == 1
    out = wfp.publish(manifest, prune=True)
    assert out["removed"] == 1 and not (desk["dst"] / "initiatives/INIT-2026-0099-harbor/notes.txt").exists()
    assert (desk["dst"] / "initiatives/INIT-2026-0099-harbor/docs/SPEC_v1.md").exists()


@pytest.mark.parametrize("times", [(1700000000.1, 1700000000.6), (1700000000.0, 1700000000.0)])
def test_a_quick_edit_of_the_same_size_is_published(desk, times):
    """Codex's case, PR 983: "draft A" then "draft B" within one second, and with equal times."""
    manifest = wfp.load_manifest(desk["manifest"])
    note, there = desk["approved"] / "draft.md", desk["dst"] / "initiatives/INIT-2026-0099-harbor/draft.md"
    note.write_text("draft A")
    os.utime(note, (times[0], times[0]))
    first = wfp.publish(manifest)
    marker = json.loads(_marker(desk))["digest"]
    note.write_text("draft B")
    os.utime(note, (times[1], times[1]))
    out = wfp.publish(manifest)
    assert first["copied"] >= 1 and out["copied"] == 1 and there.read_text() == "draft B"
    assert json.loads(_marker(desk))["digest"] != marker
    assert wfp.publish(manifest)["copied"] == 0


def test_a_quick_edit_is_published_even_when_the_record_is_lost(desk):
    manifest = wfp.load_manifest(desk["manifest"])
    note, there = desk["approved"] / "draft.md", desk["dst"] / "initiatives/INIT-2026-0099-harbor/draft.md"
    note.write_text("draft A")
    os.utime(note, (1700000000, 1700000000))
    wfp.publish(manifest)
    (wfp.HOME / wfp.LEDGER).unlink()
    note.write_text("draft B")
    os.utime(note, (1700000000, 1700000000))
    assert wfp.publish(manifest)["copied"] == 1 and there.read_text() == "draft B"


def test_a_store_copy_changed_behind_the_publisher_is_put_right(desk):
    manifest = wfp.load_manifest(desk["manifest"])
    wfp.publish(manifest)
    there = desk["dst"] / "initiatives/INIT-2026-0099-harbor/notes.txt"
    there.write_text("other\n")
    assert wfp.publish(manifest)["copied"] == 1 and there.read_text() == "notes\n"


def test_an_approved_folder_that_is_a_link_or_behind_one_is_refused(desk):
    real = desk["tmp"] / "elsewhere" / "INIT-2026-0097-linked"
    real.mkdir(parents=True)
    (real / "PLAN.md").write_text("reached through a link\n")
    os.symlink(real, desk["src"] / "initiatives" / "INIT-2026-0097-linked")       # the root itself is a link
    with pytest.raises(wfp.Refused):
        wfp.load_manifest(desk["write"](folders=["initiatives/INIT-2026-0097-linked"]))
    os.symlink(desk["tmp"] / "elsewhere", desk["src"] / "shelf")                  # a link above the root
    with pytest.raises(wfp.Refused):
        wfp.load_manifest(desk["write"](folders=["shelf/INIT-2026-0097-linked"]))
    with pytest.raises(wfp.Refused):                                              # inside the source by a link
        (desk["src"] / "inner").mkdir()
        os.symlink(desk["approved"], desk["src"] / "inner" / "again")
        wfp.load_manifest(desk["write"](folders=["inner/again"]))
    assert published(desk) == []


def test_without_prune_an_unlistable_store_is_counted_from_the_record_and_said(desk, monkeypatch):
    manifest = wfp.load_manifest(desk["manifest"])
    wfp.publish(manifest)
    (desk["approved"] / "notes.txt").unlink()

    def refuse(_manifest, _files):
        raise PermissionError(1, "refused")
    monkeypatch.setattr(wfp, "store_listing", refuse)
    out = wfp.publish(manifest)
    assert out["store_listed"] is False and out["no_longer_in_source"] == 1
    with pytest.raises(wfp.Refused):
        wfp.publish(manifest, prune=True)
    assert (desk["dst"] / "initiatives/INIT-2026-0099-harbor/notes.txt").exists()
