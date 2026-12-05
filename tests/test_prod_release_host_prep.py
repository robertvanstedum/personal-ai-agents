"""The production host steps around the 4 Dec 2026 release (scripts/operations/prod_release_host_prep.sh): keeping Chief
of Staff's waiting items before her scheduler is recreated with the new volume, the #788 switch, and a read-only check.
A fake docker stands in for the host; nothing real is touched."""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "operations" / "prod_release_host_prep.sh"

# $FAKE/container is the scheduler's filesystem; $FAKE/mounts lists its mount destinations; $FAKE/calls logs every call.
FAKE_DOCKER = r"""#!/bin/bash
echo "$*" >> "$FAKE/calls"
case "$1" in
  inspect)
    [[ -f "$FAKE/no-container" ]] && exit 1
    if [[ "$2" == -f ]]; then cat "$FAKE/mounts" 2>/dev/null; fi; exit 0 ;;
  cp)
    src=${2#minimoi-cos-scheduler:}
    [[ -d "$FAKE/container$src" ]] || { echo "Could not find the file" >&2; exit 1; }
    cp -Rp "$FAKE/container$src" "$3"; exit 0 ;;
  exec)
    if [[ "$2" == minimoi-cos-scheduler ]]; then find "$FAKE/container/app/data/pending-actions" -type f 2>/dev/null | wc -l; exit 0; fi
    echo t; exit 0 ;;
  ps) echo minimoi-portal; exit 0 ;;
esac
exit 9
"""


def setup(tmp_path, items=None, mounts=""):
    fake, root = tmp_path / "fake", tmp_path / "root"
    fake.mkdir(parents=True)
    root.mkdir(parents=True)
    (root / "scripts").mkdir()
    docker = fake / "docker"
    docker.write_text(FAKE_DOCKER)
    docker.chmod(0o755)
    (fake / "mounts").write_text(mounts)
    for rel, text in (items or {}).items():
        path = fake / "container" / "app" / "data" / "pending-actions" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    env = dict(os.environ, MINIMOI_ROOT=str(root), MINIMOI_DOCKER=str(docker), FAKE=str(fake))
    return root, fake, env


def run(env, *args):
    return subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, env=env)


def test_her_items_are_copied_out_before_the_recreate(tmp_path):
    root, fake, env = setup(tmp_path, {"cosc-1/a-1.json": '{"id": "a-1"}', "cosc-2/a-2.json": '{"id": "a-2"}'})
    done = run(env, "keep-cos-pending")
    assert done.returncode == 0, done.stderr
    keep = root / "cos_pending_actions"
    assert (keep / "cosc-1" / "a-1.json").read_text() == '{"id": "a-1"}'
    assert (keep / "cosc-2" / "a-2.json").exists()
    assert oct(keep.stat().st_mode & 0o777) == "0o700"
    assert "kept 2 file(s)" in done.stdout
    assert not [p for p in root.iterdir() if p.name.startswith(".cos-pending-keep")]     # its temp folder is gone
    again = run(env, "keep-cos-pending")                                                  # a second run before merging
    assert again.returncode == 0 and "kept 2 file(s)" in again.stdout


def test_a_differing_file_is_never_overwritten(tmp_path):
    root, fake, env = setup(tmp_path, {"cosc-1/a-1.json": "new", "cosc-1/a-2.json": "two"})
    keep = root / "cos_pending_actions" / "cosc-1"
    keep.mkdir(parents=True)
    (keep / "a-1.json").write_text("older")
    done = run(env, "keep-cos-pending")
    assert done.returncode == 2 and "differs, not overwritten: cosc-1/a-1.json" in done.stderr
    assert (keep / "a-1.json").read_text() == "older" and not (keep / "a-2.json").exists()


def test_nothing_saved_is_not_an_error_and_a_mounted_folder_is_left_alone(tmp_path):
    root, fake, env = setup(tmp_path)
    done = run(env, "keep-cos-pending")
    assert done.returncode == 0 and "nothing to keep" in done.stdout
    root, fake, env = setup(tmp_path / "b", {"cosc-1/a-1.json": "x"}, mounts="/app/data/cos-voice /app/data/pending-actions ")
    done = run(env, "keep-cos-pending")
    assert done.returncode == 2 and "already mounts" in done.stderr
    assert "cp " not in (fake / "calls").read_text()


def test_the_switch_is_set_with_a_backup_and_nothing_else_changes(tmp_path):
    root, fake, env = setup(tmp_path)
    (root / ".env").write_text("A=1\nMINIMOI_OWNER_WAITING=0\nSECRET=s3cr3t\n")
    (root / ".env").chmod(0o600)
    done = run(env, "owner-waiting", "on")
    assert done.returncode == 0, done.stderr
    assert (root / ".env").read_text() == "A=1\nSECRET=s3cr3t\nMINIMOI_OWNER_WAITING=1\n"
    assert oct((root / ".env").stat().st_mode & 0o777) == "0o600"
    (backup,) = root.glob(".env.bak-owner-waiting-*")
    assert backup.read_text() == "A=1\nMINIMOI_OWNER_WAITING=0\nSECRET=s3cr3t\n"
    assert "s3cr3t" not in done.stdout + done.stderr
    assert run(env, "owner-waiting", "maybe").returncode == 2


def test_check_is_read_only_and_prints_no_secret(tmp_path):
    root, fake, env = setup(tmp_path, {"cosc-1/a-1.json": "x"})
    (root / ".env").write_text("MINIMOI_SUPERVISION=1\nMINIMOI_PUSH_VAPID_PUBLIC=pub-key-value\nMINIMOI_SECRET=s3cr3t\n")
    before = sorted(p.relative_to(root) for p in root.rglob("*"))
    done = run(env, "check")
    assert done.returncode == 0, done.stderr
    assert "env MINIMOI_SUPERVISION: 1" in done.stdout and "env MINIMOI_OWNER_WAITING: unset" in done.stdout
    assert "MINIMOI_PUSH_VAPID_PUBLIC: set" in done.stdout and "pub-key-value" not in done.stdout
    assert "s3cr3t" not in done.stdout
    assert "in the container only (no volume), 1 file(s) in the container" in done.stdout
    assert sorted(p.relative_to(root) for p in root.rglob("*")) == before
    calls = (fake / "calls").read_text()
    assert not [c for c in calls.splitlines() if c.split()[0] in ("cp", "run", "rm", "compose", "stop", "restart")]


def test_it_never_deploys():
    text = SCRIPT.read_text()
    assert subprocess.run(["bash", "-n", str(SCRIPT)]).returncode == 0
    for word in ("compose", "deploy_scoped_release", " pull", "docker run", "restart"):
        assert word not in "\n".join(l for l in text.splitlines() if not l.lstrip().startswith("#")), word
