"""Production's refresh step for MC's repository copy (scripts/operations/mc_repo_refresh.sh).

A stand-in ``docker`` runs the inner script on this machine with the mounts mapped to temporary folders; the public
repository is a local one. The copy is writable by MC: no git on the host reads it, and the host writes nothing into it.
"""
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/operations/mc_repo_refresh.sh"
GIT = shutil.which("git")

FAKE_DOCKER = """#!/usr/bin/env python3
import json, os, subprocess, sys
a = sys.argv[1:]
if a[0] == "inspect":
    if os.environ.get("NO_CONTAINER"): sys.exit(1)
    print("sha256:fake"); sys.exit(0)
if a[0] == "rm":
    sys.exit(0)
if os.environ.get("DOCKER_FAILS"): sys.exit(int(os.environ["DOCKER_FAILS"]))
open(os.environ["DOCKER_LOG"], "w").write(json.dumps(a))
open(os.environ["DOCKER_LOG"] + ".all", "a").write(json.dumps(a) + "\\n")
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
    for name, body in {"docker": FAKE_DOCKER, "git": FAKE_GIT, "timeout": '#!/bin/sh\nshift 3\nexec "$@"\n', "flock": "#!/bin/sh\nexit 0\n"}.items():
        (bin_ / name).write_text(body)
        (bin_ / name).chmod(0o755)
    env = dict(os.environ, PATH=f"{bin_}:{os.environ['PATH']}", MINIMOI_MC_DIR=str(mc), MINIMOI_MC_REPO_URL=f"file://{src}",
               DOCKER_LOG=str(tmp_path / "docker.json"), GIT_LOG=str(tmp_path / "git.log"),
               MINIMOI_ETC=str(tmp_path / "etc"), MINIMOI_ROOT="/opt/minimoi")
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


@pytest.mark.parametrize("state", ["on_a_branch", "packed_refs", "detached"])
def test_a_first_run_on_a_copy_behind_main_catches_up_by_itself(host, state):
    if state == "packed_refs":
        git("pack-refs", "--all", cwd=host.repo)
    if state == "detached":
        git("checkout", "-q", "--detach", cwd=host.repo)             # as a release left it
    sha = commit(host.src, {"README.md": "two\n", "two.md": "two\n", "old/gone.md": None})
    done = run(host)
    assert done.returncode == 0, done.stdout + done.stderr
    assert head(host) == sha and (host.repo / "two.md").exists() and not (host.repo / "old/gone.md").exists()


@pytest.mark.parametrize("text", ["*\n", "ref: refs/heads/../../x\n", "f" * 40 + "\n", "--upload-pack=x\n"])
def test_a_commit_the_copy_cannot_vouch_for_only_skips(host, text):
    commit(host.src, {"README.md": "two\n"})
    (host.repo / ".git/HEAD").write_text(text)
    assert run(host).returncode == 1
    assert status(host)["reason"] == "local_changes" and (host.repo / "README.md").read_text() == "one\n"


def test_a_local_change_on_the_first_run_is_kept(host):
    commit(host.src, {"README.md": "two\n"})
    (host.repo / "README.md").write_text("written by the agent\n")
    assert run(host).returncode == 1
    assert (host.repo / "README.md").read_text() == "written by the agent\n"


def test_the_deploy_names_the_released_commit(host):
    released = commit(host.src, {"README.md": "two\n"})
    commit(host.src, {"README.md": "three\n"})
    host.env["MINIMOI_MC_REPO_REF"] = released
    done = run(host)
    assert done.returncode == 0, done.stdout + done.stderr
    assert head(host) == released and status(host)["wanted"] == released == status(host)["commit"]


def test_a_new_empty_copy_is_filled(host):
    shutil.rmtree(host.repo)
    host.repo.mkdir()
    host.env["MINIMOI_MC_REFRESH_IMAGE"] = "registry/minimoi/cos-scheduler:mc-agent-v9"
    host.env["NO_CONTAINER"] = "1"
    done = run(host)
    assert done.returncode == 0, done.stdout + done.stderr
    assert head(host) == host.first and (host.repo / "old/gone.md").exists()
    assert "registry/minimoi/cos-scheduler:mc-agent-v9" in json.loads(Path(host.env["DOCKER_LOG"]).read_text())


@pytest.mark.parametrize("code", ["125", "137"])
def test_a_container_that_cannot_run_is_still_recorded(host, code):
    assert run(host).returncode == 0
    commit(host.src, {"two.md": "two\n"})
    host.env["DOCKER_FAILS"] = code
    assert run(host).returncode == int(code)
    assert status(host)["status"] == "skipped" and status(host)["reason"] == f"container_{code}"
    assert status(host)["commit"] == host.first


@pytest.mark.parametrize("docker_fails", ["", "125"])
def test_a_link_planted_as_the_status_file_is_replaced_not_followed(host, docker_fails):
    assert run(host).returncode == 0
    victim = host.tmp / "victim"
    victim.write_text("keep\n")
    record = host.mc / "work/REPO_COPY_STATUS.txt"
    record.unlink()
    record.symlink_to(victim)
    host.env["DOCKER_FAILS"] = docker_fails
    run(host)
    assert victim.read_text() == "keep\n" and not record.is_symlink() and record.read_text().startswith("status=")


def test_an_image_that_cannot_be_named_is_recorded(host):
    host.env["NO_CONTAINER"] = "1"
    assert run(host).returncode == 1
    assert status(host)["status"] == "skipped" and status(host)["reason"] == "no_image"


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
        "--memory", "512m", "-e", "HOME=/tmp", "-e", "HELD=0", "-e", f"BASES={host.first} ", "-e", "PREV=unknown", "-e", f"WANT={host.first}",
        "-e", "REASON=", "-v", f"{store}:/source:ro", "-v", f"{host.repo}:/repo", "-v", f"{host.mc}/work:/work",
        "--entrypoint", "/bin/sh"]
    # The first run's read of the copy's commit is confined the same way, and sees the copy read-only.
    reader = json.loads(Path(host.env["DOCKER_LOG"] + ".all").read_text().splitlines()[0])
    assert reader[:22] == argv[:22] and reader[22:24] == ["-v", f"{host.repo}:/repo:ro"]


def test_install_cron_writes_the_schedule_and_takes_out_the_earlier_line(host):
    cron = host.tmp / "etc/cron.d"
    cron.mkdir(parents=True)
    old = cron / "minimoi-mc-judgment"
    keep = "50 4 * * * root /opt/minimoi/scripts/deploy_mc_container_ec2.sh collect >> /opt/minimoi/logs/c.log 2>&1\n"
    old.write_text("CRON_TZ=America/Chicago\n40 4 * * * root /usr/sbin/runuser -u ec2-user -- /usr/bin/env "
                   f"HOME=/home/ec2-user git -C {host.repo} pull -q --ff-only >> /opt/minimoi/logs/r.log 2>&1\n" + keep)
    for _ in range(2):
        done = run(host, "install-cron")
        assert done.returncode == 0, done.stderr
        assert old.read_text() == "CRON_TZ=America/Chicago\n" + keep
        assert (cron / "minimoi-mc-repo-refresh").read_text() == (
            "CRON_TZ=America/Chicago\n40 4 * * * root /bin/bash /opt/minimoi/scripts/mc_repo_refresh.sh refresh nightly "
            ">> /opt/minimoi/logs/mc-repo-refresh.log 2>&1\n")
    assert sorted(p.name for p in cron.iterdir()) == ["minimoi-mc-judgment", "minimoi-mc-repo-refresh"]


def test_a_host_without_a_copy_gets_no_schedule(host):
    shutil.rmtree(host.repo)
    (host.tmp / "etc/cron.d").mkdir(parents=True)
    assert run(host, "install-cron").returncode == 3 and not list((host.tmp / "etc/cron.d").iterdir())


def test_the_deploy_and_the_release_script_run_no_git_in_the_copy():
    workflow = (ROOT / ".github/workflows/deploy.yml").read_text()
    release = (ROOT / "scripts/operations/deploy_mc_container_ec2.sh").read_text()
    assert 'MINIMOI_MC_REPO_REF=${{ github.sha }} /bin/bash /opt/minimoi/scripts/mc_repo_refresh.sh refresh' in workflow
    for text in (workflow, release):
        assert "git -C $R" not in text and 'git -C %s' not in text and "git clone" not in text
    entries = json.loads((ROOT / "config/host_scripts.json").read_text())["entries"]
    assert {"host": "/opt/minimoi/scripts/mc_repo_refresh.sh", "repo": "scripts/operations/mc_repo_refresh.sh",
            "ship": True, "mode": "0755"} in entries


@pytest.mark.parametrize("code, word", [(0, "installed"), (3, "not_set_up"), (1, "failed")])
def test_the_deploys_cron_step_reports_the_schedule(tmp_path, code, word):
    from scripts.operations import host_script_parity as parity
    stub = tmp_path / "s.sh"
    assert parity.install_mc_repo_refresh(str(stub)) == "not_shipped"
    stub.write_text(f"exit {code}\n")
    assert parity.install_mc_repo_refresh(str(stub)) == word


@pytest.mark.parametrize("work", ["branch", "stash", "commit_on_main", "detached_commit"])
@pytest.mark.parametrize("first_run", [True, False])
def test_work_only_the_copys_git_holds_is_not_destroyed(host, work, first_run):
    if not first_run:
        assert run(host).returncode == 0
        git("checkout", "-q", "-B", "main", cwd=host.repo)
    if work == "branch":                                              # a commit of its own, on a branch not checked out
        git("checkout", "-q", "-b", "mine", cwd=host.repo)
        git("commit", "-q", "--allow-empty", "-m", "mine", cwd=host.repo)
        git("checkout", "-q", "-" if first_run else host.first, cwd=host.repo)
    if work == "stash":
        (host.repo / "README.md").write_text("mine\n")
        git("stash", "-q", cwd=host.repo)
    if work in ("commit_on_main", "detached_commit"):
        if work == "detached_commit":
            git("checkout", "-q", "--detach", cwd=host.repo)
        git("commit", "-q", "--allow-empty", "-m", "mine", cwd=host.repo)
    kept = git("for-each-ref", cwd=host.repo), head(host)
    commit(host.src, {"two.md": "two\n"})
    done = run(host)
    assert done.returncode == 1, done.stdout + done.stderr
    assert status(host)["reason"] == "local_commits" and not (host.repo / "two.md").exists()
    assert (git("for-each-ref", cwd=host.repo), head(host)) == kept


@pytest.mark.parametrize("attributes, body", [("* text eol=crlf\n", "a\r\n"), ("* ident\n", "$Id: mine $\n")])
def test_attributes_in_the_copy_cannot_hide_an_edit(host, attributes, body):
    sha = commit(host.src, {"note.md": "a\n" if "crlf" in attributes else "$Id$\n"})
    assert run(host).returncode == 0 and head(host) == sha
    (host.repo / ".gitattributes").write_text(attributes)
    (host.repo / "note.md").write_bytes(body.encode())
    commit(host.src, {"note.md": "two\n"})
    assert run(host).returncode == 1
    assert (host.repo / "note.md").read_bytes() == body.encode()


def test_skipped_runs_do_not_grow_the_record_of_cut_off_runs(host):
    assert run(host).returncode == 0
    store = host.mc / "repo-source.git"
    half = commit(host.src, {"README.md": "two\n"})
    (store / "pending").write_text(half + "\n")
    (host.repo / "README.md").write_text("two\n")
    (host.repo / ".gitignore").write_text("mine\n")
    for n in range(6):
        commit(host.src, {"README.md": f"{n}\n"})
        assert run(host).returncode == 1
    assert (store / "pending").read_text() == half + "\n"
    (host.repo / ".gitignore").write_text("ignored/\n")
    done = run(host)
    assert done.returncode == 0, done.stdout + done.stderr


def test_a_folder_at_the_status_path_is_not_reported_as_written(host):
    record = host.mc / "work/REPO_COPY_STATUS.txt"
    record.mkdir()
    assert run(host).returncode == 3
    assert record.is_dir() and not list(record.iterdir())


def test_only_a_successful_nightly_run_marks_the_nightly_run(host):
    mark = host.mc / "repo-refresh.nightly"
    assert run(host).returncode == 0 and not mark.exists()
    nightly = lambda: subprocess.run(["bash", str(SCRIPT), "refresh", "nightly"], env=host.env, capture_output=True, text=True)
    host.env["MINIMOI_MC_REPO_URL"] = "file:///nowhere"
    assert nightly().returncode == 1 and not mark.exists()
    host.env["MINIMOI_MC_REPO_URL"] = f"file://{host.src}"
    assert nightly().returncode == 0 and mark.exists()


@pytest.mark.parametrize("refresh_rc, mounted_folder, ok", [(0, True, True), (1, True, True), (1, False, False)])
def test_the_release_scripts_first_copy(tmp_path, refresh_rc, mounted_folder, ok):
    text = (ROOT / "scripts/operations/deploy_mc_container_ec2.sh").read_text()
    body = "first_repo_copy() {" + text.split("first_repo_copy() {", 1)[1].split("\n}\n", 1)[0] + "\n}\n"
    mc = tmp_path / "mc"
    (mc / "repo").mkdir(parents=True)
    if mounted_folder:
        (mc / "repo/prototype-lab").mkdir()
    stub = tmp_path / "refresh.sh"
    stub.write_text(f'echo "$1 $MINIMOI_MC_REFRESH_IMAGE" >> {tmp_path}/calls\n[ "$1" = refresh ] || exit 0\nexit {refresh_rc}\n')
    script = f'set -euo pipefail\ndie() {{ exit 9; }}\nlog() {{ :; }}\nMC_DIR={mc} REPO_REFRESH={stub} REGISTRY=reg\n{body}first_repo_copy v1\n'
    done = subprocess.run(["bash", "-c", script], capture_output=True, text=True)
    assert (done.returncode == 0) is ok, done.stderr
    assert (tmp_path / "calls").read_text().startswith("refresh reg/minimoi/cos-scheduler:v1\n")


@pytest.mark.parametrize("work", ["tag", "worktree", "main_then_detached"])
def test_work_held_anywhere_in_the_copys_git_is_kept(host, work):
    if work != "main_then_detached":                                  # tags and worktrees: once a fresh .git exists
        assert run(host).returncode == 0
        git("checkout", "-q", "--detach", cwd=host.repo)
    before = git("rev-parse", "HEAD", cwd=host.repo)
    if work == "worktree":
        git("worktree", "add", "-q", "--detach", str(host.tmp / "wt"), cwd=host.repo)
        git("commit", "-q", "--allow-empty", "-m", "mine", cwd=host.tmp / "wt")
        mine = git("rev-parse", "HEAD", cwd=host.tmp / "wt")
    else:
        git("commit", "-q", "--allow-empty", "-m", "mine", cwd=host.repo)
        mine = git("rev-parse", "HEAD", cwd=host.repo)
        if work == "tag":
            git("tag", "mine", cwd=host.repo)
        git("checkout", "-q", "--detach", before, cwd=host.repo)
    commit(host.src, {"two.md": "two\n"})
    done = run(host)
    assert done.returncode == 1, done.stdout + done.stderr
    assert status(host)["reason"] == "local_commits"
    assert git("cat-file", "-t", mine, cwd=host.repo) == "commit"


@pytest.mark.parametrize("first_run", [True, False])
@pytest.mark.parametrize("state", ["empty_branch", "orphan_branch", "no_head"])
def test_a_git_folder_with_nothing_of_its_own_does_not_stick(host, state, first_run):
    if not first_run:
        assert run(host).returncode == 0
    if state == "empty_branch":
        git("checkout", "-q", "-b", "idea", cwd=host.repo)
    if state == "orphan_branch":
        git("symbolic-ref", "HEAD", "refs/heads/nothing", cwd=host.repo)
    if state == "no_head":
        (host.repo / ".git/HEAD").unlink()
    sha = commit(host.src, {"two.md": "two\n"})
    done = run(host)
    assert done.returncode == 0, done.stdout + done.stderr
    assert head(host) == sha


def test_a_first_run_with_a_stale_main_and_a_newer_detached_head_applies(host):
    newer = commit(host.src, {"README.md": "two\n"})                  # as production is: releases left HEAD ahead of main
    git("fetch", "-q", "origin", cwd=host.repo)
    git("checkout", "-q", "--detach", newer, cwd=host.repo)
    sha = commit(host.src, {"two.md": "two\n"})
    done = run(host)
    assert done.returncode == 0, done.stdout + done.stderr
    assert head(host) == sha and not (host.repo / ".git.old").exists()


def test_what_a_cut_off_run_left_beside_the_git_folder_is_cleared(host):
    for name in (".git.new", ".git.old"):
        (host.repo / name).mkdir()
        (host.repo / name / "x").write_text("x\n")
    assert run(host).returncode == 0
    assert not (host.repo / ".git.new").exists() and not (host.repo / ".git.old").exists()
    assert status(host)["untracked"] == "0"


@pytest.mark.parametrize("mode", [0o500, 0o000])
def test_a_locked_folder_inside_the_git_folder_does_not_stick(host, mode):
    locked = host.repo / ".git/locked"
    locked.mkdir()
    (locked / "x").write_text("x\n")
    locked.chmod(mode)
    for n in range(2):
        commit(host.src, {"two.md": f"{n}\n"})
        done = run(host)
        assert done.returncode == 0, done.stdout + done.stderr
        assert not (host.repo / ".git.old").exists() and not (host.repo / ".git/locked").exists()
