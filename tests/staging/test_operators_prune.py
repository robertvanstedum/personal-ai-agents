"""scripts/staging/operators_prune.sh: old source checkouts leave the per-deploy folders, and nothing else does.

Runs the real script on a temporary STAGING_ROOT with real git checkouts and a stand-in ``docker`` that prints canned
answers. The rule that matters: a dry run, a doubt or a folder in use never loses a file.
"""
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/staging/operators_prune.sh"
pytestmark = pytest.mark.skipif(not shutil.which("git") or not shutil.which("realpath"), reason="needs git and realpath")

FAKE_DOCKER = """#!/bin/sh
[ -z "${DOCKER_DOWN:-}" ] || { echo "cannot connect" >&2; exit 1; }
case "$1" in
  ps) echo c1 ;;
  inspect) [ -z "${INSPECT_FAILS:-}" ] || exit 1; cat "$DOCKER_PATHS" ;;
  *) exit 9 ;;
esac
"""


def git(*args, cwd):
    return subprocess.run(["git", "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


class Host:
    def __init__(self, tmp):
        self.tmp, self.root = tmp, tmp / "staging"
        self.ops = self.root / "operators"
        self.ops.mkdir(parents=True)
        (self.root / "state").mkdir()
        (tmp / "bin").mkdir()
        (tmp / "bin/docker").write_text(FAKE_DOCKER)
        (tmp / "bin/docker").chmod(0o755)
        self.paths = tmp / "paths.txt"
        self.paths.write_text("\n")

    def checkout(self, name, sub="src"):
        path = self.ops / name / sub
        path.mkdir(parents=True)
        (path.parent / "deploy.log").write_text("log\n")
        git("init", "-q", cwd=path)
        (path / "code.py").write_text("x = 1\n")
        git("add", "-A", cwd=path)
        git("commit", "-qm", "c", cwd=path)
        return path

    def age(self, name, days=5):
        then = time.time() - days * 86400
        for folder, dirs, files in os.walk(self.ops / name, topdown=False):
            for entry in [*files, *dirs, "."]:
                os.utime(Path(folder) / entry, (then, then), follow_symlinks=False)

    def run(self, *args, **env):
        return subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, timeout=60, env={
            **os.environ, "PATH": f"{self.tmp / 'bin'}:{os.environ['PATH']}", "STAGING_ROOT": str(self.root),
            "STAGING_RELEASE_DIR": str(self.tmp / "release"), "DOCKER_PATHS": str(self.paths), **env})


@pytest.fixture
def host(tmp_path):
    return Host(tmp_path)


def test_a_dry_run_lists_and_removes_nothing(host):
    src = host.checkout("old")
    host.age("old")
    r = host.run()
    assert r.returncode == 0, r.stderr
    assert "would remove old/src (commit=" in r.stdout
    assert "would remove 1 checkouts" in r.stdout
    assert src.is_dir() and not (host.ops / "old/SOURCE_REMOVED").exists()
    assert "would remove old/src" in host.run().stdout                      # looking does not make the folder look new


def test_apply_removes_the_checkouts_and_records_each_commit(host):
    commits = {git("rev-parse", "--short=9", "HEAD", cwd=host.checkout("old", s)) for s in ("src", "src2", "src-fix")}
    host.age("old")
    r = host.run("--apply")
    assert r.returncode == 0, r.stderr
    assert sorted(p.name for p in (host.ops / "old").iterdir()) == ["SOURCE_REMOVED", "deploy.log"]
    lines = (host.ops / "old/SOURCE_REMOVED").read_text().splitlines()
    assert len(lines) == 3 and all(re.fullmatch(r"commit=[0-9a-f]{9} removed \d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", x) for x in lines)
    assert {x.split()[0][7:] for x in lines} == commits
    assert "total: removed 3 checkouts" in r.stdout


def test_what_is_new_kept_or_not_a_source_checkout_stays(host):
    host.checkout("new")
    kept, other_name = host.checkout("kept"), host.checkout("names", "source")
    plain = host.ops / "plain/src"
    plain.mkdir(parents=True)
    (plain / "notes.txt").write_text("not a checkout\n")
    for name in ("kept", "names", "plain"):
        host.age(name)
    r = host.run("--apply", "--keep", "kept")
    assert r.returncode == 0 and "removed 0 checkouts" in r.stdout
    assert (host.ops / "new/src").is_dir() and kept.is_dir() and other_name.is_dir() and (plain / "notes.txt").exists()
    assert "keep    new (changed in the last 2 days)" in r.stdout and "keep    kept (--keep)" in r.stdout
    assert "removed new/src" in host.run("--apply", "--older-than-days", "0", "--only", "n*").stdout
    assert kept.is_dir() and other_name.is_dir()


def test_a_folder_in_use_stays(host):
    names = ("mounted", "composed", "configured", "released", "pinned", "portal", "mounted-not")
    for name in names:
        host.checkout(name)
        host.age(name)
    host.paths.write_text(f"{host.ops}/mounted/data\n{host.ops}/composed/src\n/x/a.yml,{host.ops}/configured/src/b.yml\n")
    (host.root / "state/mc.release").write_text(f"{host.ops}/released/src")          # no newline at the end
    (host.root / "state/portal.release").write_text(f"{host.ops}/portal/src\n")
    r = host.run("--apply", STAGING_RELEASE_DIR=str(host.ops / "pinned/src"))
    assert r.returncode == 0, r.stderr
    assert {n for n in names if (host.ops / n / "src").is_dir()} == set(names) - {"mounted-not"}      # a longer name is another folder


def test_symlinks_are_never_followed(host):
    outside = host.checkout("real")
    away = host.tmp / "away"
    shutil.move(str(outside), away)
    (host.ops / "linked").mkdir()
    (host.ops / "linked/src").symlink_to(away)
    (host.ops / "folder-link").symlink_to(host.tmp)
    inner = host.checkout("inner")
    (inner / "link").symlink_to(away)
    for name in ("linked", "inner"):
        host.age(name)
    r = host.run("--apply")
    assert r.returncode == 0 and not inner.exists()
    assert (away / "code.py").exists() and (host.ops / "linked/src").is_symlink()


def test_an_operators_folder_that_leads_elsewhere_is_refused(host):
    src = host.checkout("old")
    host.age("old")
    host.ops.rename(host.tmp / "elsewhere")
    host.ops.symlink_to(host.tmp / "elsewhere")
    r = host.run("--apply")
    assert r.returncode == 1 and "leads outside" in r.stderr and src.is_dir()


@pytest.mark.parametrize("broken", ["DOCKER_DOWN", "INSPECT_FAILS"])
def test_without_docker_nothing_is_removed(host, broken):
    src = host.checkout("old")
    host.age("old")
    r = host.run("--apply", **{broken: "1"})
    assert r.returncode == 1 and "nothing removed" in r.stderr and src.is_dir()
    dry = host.run(**{broken: "1"})
    assert dry.returncode == 0 and "WARNING" in dry.stdout and src.is_dir()


def test_a_checkout_others_depend_on_or_that_cannot_be_read_stays(host):
    main, damaged = host.checkout("main"), host.checkout("damaged")
    git("worktree", "add", "-q", str(host.tmp / "linked-worktree"), cwd=main)
    (damaged / ".git/HEAD").unlink()
    for name in ("main", "damaged"):
        host.age(name)
    r = host.run("--apply")
    assert r.returncode == 0 and main.is_dir() and damaged.is_dir()
    assert "other git worktrees depend on it" in r.stdout and "commit could not be read" in r.stdout


@pytest.mark.parametrize("args", [("--older-than-days", "x"), ("--older-than-days",), ("--keep",), ("--force",)])
def test_a_wrong_option_is_refused(host, args):
    assert host.run("--apply", *args).returncode == 1


def test_a_checkout_with_edited_files_stays_unless_asked(host):
    src = host.checkout("old")
    (src / "code.py").write_text("x = 2\n")                # an edit that exists nowhere else
    (src / "build.log").write_text("untracked\n")          # untracked files are not edits
    host.age("old")
    r = host.run("--apply")
    assert r.returncode == 0, r.stderr
    assert "keep    old/src (edited tracked files: 1" in r.stdout and src.is_dir()
    assert not (host.ops / "old/SOURCE_REMOVED").exists()
    host.age("old")
    r = host.run("--apply", "--with-edited")
    assert r.returncode == 0 and "edited tracked files: 1" in r.stdout and not src.exists()
