"""Dev's refresh step for MC's repository copy (scripts/staging/mc_repo_refresh.sh).

A stand-in ``docker`` runs the inner script on this machine with the mounts mapped to temporary folders; the "origin" is a
local repository. The rule that matters: the host never runs git in the copy, which MC can write to.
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
    print("sha256:fake"); sys.exit(0)
open(os.environ["DOCKER_LOG"], "w").write(json.dumps(a))
env = dict(os.environ)
for i, x in enumerate(a):
    if x == "-v":
        src, dst = a[i + 1].split(":")[:2]
        env[{"/repo": "R", "/work": "W"}[dst]] = src
    if x == "-e":
        k, v = a[i + 1].split("=", 1)
        if k != "HOME":
            env[k] = v
sys.exit(subprocess.run(["/bin/sh", "-c", a[-1]], env=env).returncode)
"""


def git(*args, cwd):
    return subprocess.run([GIT, "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


def commit(src, name, body):
    (src / name).write_text(body)
    git("add", "-A", cwd=src)
    git("commit", "-qm", name, cwd=src)
    return git("rev-parse", "HEAD", cwd=src)


@pytest.fixture
def host(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    git("init", "-q", "-b", "main", cwd=src)
    commit(src, "README.md", "one\n")
    mc = tmp_path / "mc"
    (mc / "work").mkdir(parents=True)
    git("clone", "-q", f"file://{src}", str(mc / "repo"), cwd=tmp_path)
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for name, body in {"docker": FAKE_DOCKER, "timeout": '#!/bin/sh\nshift\nexec "$@"\n', "systemctl": "#!/bin/sh\nexit 0\n"}.items():
        (bin_ / name).write_text(body)
        (bin_ / name).chmod(0o755)
    env = dict(os.environ, PATH=f"{bin_}:{os.environ['PATH']}", MINIMOI_MC_DIR=str(mc), DOCKER_LOG=str(tmp_path / "docker.json"),
               MINIMOI_ETC=str(tmp_path / "etc"), MINIMOI_MC_SCRIPT_DIR=str(tmp_path / "scripts"), SYSTEMCTL=str(bin_ / "systemctl"))
    return type("Host", (), {"src": src, "mc": mc, "repo": mc / "repo", "env": env, "tmp": tmp_path})


def run(host, action="refresh"):
    return subprocess.run(["bash", str(SCRIPT), action], env=host.env, capture_output=True, text=True)


def status(host):
    return dict(part.split("=", 1) for part in (host.mc / "work/REPO_COPY_STATUS.txt").read_text().split())


def test_moves_the_copy_to_the_tip_of_main(host):
    sha = commit(host.src, "two.md", "two\n")
    done = run(host)
    assert done.returncode == 0, done.stderr
    assert git("rev-parse", "HEAD", cwd=host.repo) == sha
    assert status(host) | {"at": ""} == {"status": "ok", "commit": sha, "wanted": sha, "dirty": "0", "at": ""}
    commit(host.src, "three.md", "three\n")
    assert run(host).returncode == 0 and (host.repo / "three.md").exists()      # again, from a detached head


def test_a_local_change_in_the_way_is_kept_and_reported(host):
    old = git("rev-parse", "HEAD", cwd=host.repo)
    sha = commit(host.src, "README.md", "two\n")
    (host.repo / "README.md").write_text("written by the agent\n")
    done = run(host)
    assert done.returncode == 1
    assert (host.repo / "README.md").read_text() == "written by the agent\n"
    assert status(host) | {"at": ""} == {"status": "skipped", "commit": old, "wanted": sha, "dirty": "1", "at": ""}


def test_hold_freezes_the_copy(host):
    old = git("rev-parse", "HEAD", cwd=host.repo)
    commit(host.src, "two.md", "two\n")
    (host.mc / "repo-refresh.hold").touch()
    assert run(host).returncode == 0
    assert git("rev-parse", "HEAD", cwd=host.repo) == old
    assert status(host)["status"] == "held"


def test_a_hook_in_the_copy_does_not_run(host):
    mark = host.tmp / "ran"
    for name in ("post-checkout", "reference-transaction"):
        hook = host.repo / ".git/hooks" / name
        hook.write_text(f"#!/bin/sh\ntouch '{mark}'\n")
        hook.chmod(0o755)
    commit(host.src, "two.md", "two\n")
    assert run(host).returncode == 0
    assert not mark.exists()


def test_git_runs_only_in_a_confined_container(host):
    assert run(host).returncode == 0
    argv = json.loads(Path(host.env["DOCKER_LOG"]).read_text())
    assert argv[0] == "run" and argv[argv.index("--user") + 1] == f"{os.getuid()}:{os.getgid()}"
    for flag in ("--rm", "--read-only", "no-new-privileges"):
        assert flag in argv
    assert argv[argv.index("--cap-drop") + 1] == "ALL"
    assert [argv[i + 1] for i, x in enumerate(argv) if x == "-v"] == [f"{host.repo}:/repo", f"{host.mc}/work:/work"]
    host_part = SCRIPT.read_text().split("INNER='", 1)
    outside = host_part[0] + host_part[1].split("\n'\n", 1)[1]
    assert not [line for line in outside.splitlines() if line.strip().startswith(("git ", "runuser "))]


def test_install_writes_the_timer_and_copies_the_script(host):
    assert run(host, "install").returncode == 0
    units = host.tmp / "etc/systemd/system"
    assert "OnCalendar=*:0/15" in (units / "minimoi-mc-repo-refresh.timer").read_text()
    assert f"ExecStart={host.tmp}/scripts/mc_repo_refresh.sh refresh" in (units / "minimoi-mc-repo-refresh.service").read_text()
    assert (host.tmp / "scripts/mc_repo_refresh.sh").read_text() == SCRIPT.read_text()
    assert run(host, "remove").returncode == 0 and not (units / "minimoi-mc-repo-refresh.timer").exists()
