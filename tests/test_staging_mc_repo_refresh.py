"""Dev's refresh step for MC's repository copy (scripts/staging/mc_repo_refresh.sh).

A stand-in ``docker`` runs the inner script on this machine with the mounts mapped to temporary folders; the public
repository is a local one. The rule that matters: nothing MC can write in its copy is ever trusted.
"""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/staging/mc_repo_refresh.sh"
GIT = shutil.which("git")

FAKE_DOCKER = """#!/usr/bin/env python3
import json, os, subprocess, sys
a = sys.argv[1:]
if a[0] == "inspect":
    if os.environ.get("NO_CONTAINER"): sys.exit(1)
    print("sha256:fake"); sys.exit(0)
if a[0] == "rm":
    sys.exit(0)
open(os.environ["DOCKER_LOG"], "w").write(json.dumps(a))
env = dict(os.environ)
for i, x in enumerate(a):
    if x == "-v":
        src, dst = a[i + 1].split(":")[:2]
        env[{"/repo": "R", "/work": "W", "/source": "S"}[dst]] = src
    if x == "-e":
        k, v = a[i + 1].split("=", 1)
        if k != "HOME":
            env[k] = v
sys.exit(subprocess.run(["/bin/sh", "-c", a[-1]], env=env).returncode)
"""
# The host's git, logged: it may only ever work on the store MC cannot see.
FAKE_GIT = f'#!/bin/sh\n[ -n "${{R:-}}" ] || echo "$*" >> "$GIT_LOG"\nexec {GIT} "$@"\n'


def git(*args, cwd):
    return subprocess.run([GIT, "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


def commit(src, files, msg="c"):
    for name, body in files.items():
        p = src / name
        if body is None:
            p.unlink()
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(body)
    git("add", "-A", cwd=src)
    git("commit", "-qm", msg, cwd=src)
    return git("rev-parse", "HEAD", cwd=src)


@pytest.fixture
def host(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    git("init", "-q", "-b", "main", cwd=src)
    first = commit(src, {"README.md": "one\n", "old/gone.md": "old\n", ".gitignore": "ignored/\n"})
    mc = tmp_path / "mc"
    (mc / "work").mkdir(parents=True)
    git("clone", "-q", f"file://{src}", str(mc / "repo"), cwd=tmp_path)
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for name, body in {"docker": FAKE_DOCKER, "git": FAKE_GIT, "timeout": '#!/bin/sh\nshift 3\nexec "$@"\n', "systemctl": "#!/bin/sh\nexit 0\n"}.items():
        (bin_ / name).write_text(body)
        (bin_ / name).chmod(0o755)
    env = dict(os.environ, PATH=f"{bin_}:{os.environ['PATH']}", MINIMOI_MC_DIR=str(mc), MINIMOI_MC_REPO_URL=f"file://{src}",
               DOCKER_LOG=str(tmp_path / "docker.json"), GIT_LOG=str(tmp_path / "git.log"),
               MINIMOI_ETC=str(tmp_path / "etc"), MINIMOI_MC_SCRIPT_DIR=str(tmp_path / "scripts"), SYSTEMCTL=str(bin_ / "systemctl"))
    return type("Host", (), {"src": src, "first": first, "mc": mc, "repo": mc / "repo", "env": env, "tmp": tmp_path})


def run(host, action="refresh"):
    return subprocess.run(["bash", str(SCRIPT), action], env=host.env, capture_output=True, text=True)


def status(host):
    return dict(part.split("=", 1) for part in (host.mc / "work/REPO_COPY_STATUS.txt").read_text().split())


def head(host):
    return (host.repo / ".git/HEAD").read_text().strip()


def test_follows_main_including_new_and_removed_files(host):
    assert run(host).returncode == 0
    sha = commit(host.src, {"new/two.md": "two\n", "old/gone.md": None, "README.md": "1\n"})
    done = run(host)
    assert done.returncode == 0, done.stdout + done.stderr
    assert head(host) == sha and (host.repo / "new/two.md").read_text() == "two\n"
    assert not (host.repo / "old/gone.md").exists() and (host.repo / "README.md").read_text() == "1\n"
    assert status(host) | {"at": ""} == {"status": "ok", "commit": sha, "wanted": sha, "dirty": "0", "untracked": "0", "reason": "none", "at": ""}
    assert git("status", "--porcelain", cwd=host.repo) == ""            # the fresh .git is a coherent clone
    assert git("log", "--format=%H", "-1", cwd=host.repo) == sha


@pytest.mark.parametrize("name", ["README.md", "two.md"])
def test_a_local_change_is_kept_and_reported(host, name):
    assert run(host).returncode == 0
    sha = commit(host.src, {"README.md": "two\n", "two.md": "two\n"})
    (host.repo / name).write_text("written by the agent\n")
    assert run(host).returncode == 1
    assert (host.repo / name).read_text() == "written by the agent\n"
    assert status(host) | {"at": "", "untracked": ""} == {"status": "skipped", "commit": host.first, "wanted": sha, "dirty": "1",
                                                           "untracked": "", "reason": "local_changes", "at": ""}


def test_nothing_in_the_copys_git_folder_can_hide_or_run_anything(host):
    assert run(host).returncode == 0
    mark = host.tmp / "ran"
    git("config", "filter.x.smudge", f"touch '{mark}'; cat", cwd=host.repo)
    git("config", "filter.x.clean", f"touch '{mark}'; cat", cwd=host.repo)
    (host.repo / ".git/info/attributes").write_text("* filter=x\n")
    (host.repo / ".git/info/exclude").write_text("hidden.md\n")
    git("remote", "add", "origin", "file:///nowhere", cwd=host.repo)
    for hook in ("post-checkout", "reference-transaction", "post-index-change"):
        p = host.repo / ".git/hooks" / hook
        p.write_text(f"#!/bin/sh\ntouch '{mark}'\n")
        p.chmod(0o755)
    (host.repo / "hidden.md").write_text("x\n")
    sha = commit(host.src, {"README.md": "two\n"})
    assert run(host).returncode == 0
    assert not mark.exists() and head(host) == sha and status(host)["untracked"] == "1"
    git("update-index", "--assume-unchanged", "README.md", cwd=host.repo)
    (host.repo / "README.md").write_text("tampered\n")
    assert run(host).returncode == 1 and status(host)["dirty"] == "1"


def test_a_run_cut_off_half_way_finishes_next_time(host):
    assert run(host).returncode == 0
    sha = commit(host.src, {"README.md": "two\n", "two.md": "two\n", "old/gone.md": None})
    (host.repo / "README.md").write_text("two\n")
    (host.repo / "old/gone.md").unlink()
    assert run(host).returncode == 0 and head(host) == sha and (host.repo / "two.md").exists()


@pytest.mark.parametrize("change, mine, theirs", [
    ("old/gone.md", "old/gone.md", {"old/gone.md": None}),                      # edited, and main removes it
    ("two.md/keep.txt", "two.md/keep.txt", {"two.md": "two\n"}),                # a folder where main adds a file
    ("notes", "notes", {"notes/a.md": "a\n"}),                                   # a file where main adds a folder
])
def test_nothing_of_the_agents_is_removed_to_make_room(host, change, mine, theirs):
    assert run(host).returncode == 0
    commit(host.src, theirs)
    (host.repo / change).parent.mkdir(parents=True, exist_ok=True)
    (host.repo / change).write_text("mine\n")
    done = run(host)
    assert done.returncode == 1 and f"changed: {mine}" in done.stdout
    assert (host.repo / mine).read_text() == "mine\n" and status(host)["dirty"] == "1"


def test_a_git_folder_naming_the_wanted_commit_is_still_replaced(host):
    assert run(host).returncode == 0
    sha = commit(host.src, {"two.md": "two\n"})
    (host.repo / ".git/HEAD").write_text(sha + "\n")
    (host.repo / ".git/planted").write_text("x\n")
    assert run(host).returncode == 0 and not (host.repo / ".git/planted").exists()


def test_a_cut_off_run_followed_by_a_newer_main_still_finishes(host):
    assert run(host).returncode == 0
    half = commit(host.src, {"README.md": "two\n"})
    store = host.mc / "repo-source.git"
    (store / "pending").write_text(half + "\n")                                  # recorded before the copy was touched
    (host.repo / "README.md").write_text("two\n")                                # ... and cut off after this file
    sha = commit(host.src, {"README.md": "three\n"})
    done = run(host)
    assert done.returncode == 0, done.stdout + done.stderr
    assert head(host) == sha and not (store / "pending").exists()


def test_a_first_run_behind_main_catches_up_when_the_operator_names_the_commit(host):
    sha = commit(host.src, {"README.md": "two\n"})
    assert run(host).returncode == 1 and status(host)["reason"] == "local_changes"
    (host.mc / "repo-source.git/pending").write_text(host.first + "\n")
    done = run(host)
    assert done.returncode == 0, done.stdout + done.stderr
    assert head(host) == sha


def test_hold_freezes_the_copy(host):
    assert run(host).returncode == 0
    commit(host.src, {"two.md": "two\n"})
    (host.mc / "repo-refresh.hold").touch()
    assert run(host).returncode == 0
    assert not (host.repo / "two.md").exists() and status(host)["status"] == "held"


def test_a_failed_fetch_and_a_missing_container_are_said(host):
    assert run(host).returncode == 0
    host.env["NO_CONTAINER"] = "1"
    host.env["MINIMOI_MC_REPO_URL"] = "file:///nowhere"
    assert run(host).returncode == 1
    assert status(host)["reason"] == "fetch_failed" and status(host)["commit"] == host.first


def test_host_git_never_touches_the_copy_and_the_container_is_confined(host):
    assert run(host).returncode == 0
    calls = (host.tmp / "git.log").read_text().splitlines()
    store = f"{host.mc}/repo-source.git"
    assert calls and all(store in c and f"{host.repo}/" not in c and not c.startswith("-C") for c in calls)
    argv = json.loads(Path(host.env["DOCKER_LOG"]).read_text())
    options = argv[:argv.index("-c")]
    assert options[:-1] == [
        "run", "--rm", "--init", "--name", "minimoi-mc-repo-refresh", "--network", "none", "--user", f"{os.getuid()}:{os.getgid()}",
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--read-only", "--tmpfs", "/tmp", "--pids-limit", "100",
        "--memory", "512m", "-e", "HOME=/tmp", "-e", "HELD=0", "-e", "BASES=", "-e", "PREV=unknown", "-e", f"WANT={host.first}",
        "-e", "REASON=", "-v", f"{store}:/source:ro", "-v", f"{host.repo}:/repo", "-v", f"{host.mc}/work:/work",
        "--entrypoint", "/bin/sh"]


def test_install_writes_the_timer_and_copies_the_script(host):
    assert run(host, "install").returncode == 0
    units = host.tmp / "etc/systemd/system"
    assert "OnCalendar=*:0/15" in (units / "minimoi-mc-repo-refresh.timer").read_text()
    assert f"ExecStart={host.tmp}/scripts/mc_repo_refresh.sh refresh" in (units / "minimoi-mc-repo-refresh.service").read_text()
    assert (host.tmp / "scripts/mc_repo_refresh.sh").read_text() == SCRIPT.read_text()
    assert run(host, "remove").returncode == 0 and not (units / "minimoi-mc-repo-refresh.timer").exists()
