"""uat_cases.sh and the watcher: the automatic staging UAT runs the deployed release's cases, never the cases of the
checkout the watcher was installed from (9 Dec 2026: 28 Nov cases ran against release 7). Offline: a local repo stands
in for GitHub, a temp folder for /opt/minimoi-staging/operators."""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
UAT = ROOT / "scripts" / "uat"


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True).stdout.strip()


def commit(repo, case_title, msg):
    (repo / "tests" / "uat").mkdir(parents=True, exist_ok=True)
    (repo / "docker").mkdir(exist_ok=True)
    (repo / "tests" / "uat" / "staging_uat.py").write_text(f'@case("C1", "{case_title}")\n')
    (repo / "docker" / "Dockerfile.uat").write_text("FROM scratch\n")
    (repo / "README.md").write_text(msg + "\n")
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", msg)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def world(tmp_path):
    """origin (GitHub stand-in) with main and a release branch; the watcher's checkout, cloned at an old commit."""
    origin = tmp_path / "origin"
    origin.mkdir()
    git(origin, "init", "-q", "-b", "main")
    old = commit(origin, "old C1", "28 Nov")
    main = commit(origin, "main C1", "main later")
    git(origin, "checkout", "-q", "-b", "claude/chain-staging-7")
    release = commit(origin, "release C1", "release 7")
    git(origin, "checkout", "-q", "main")
    self_repo = tmp_path / "uat"
    subprocess.run(["git", "clone", "-q", str(origin), str(self_repo)], check=True)
    git(self_repo, "checkout", "-q", "--detach", old)
    # the scripts under test live in the watcher's checkout, as on the host
    (self_repo / "scripts" / "uat").mkdir(parents=True)
    for f in ("uat_cases.sh", "uat_watch.sh", "run_staging_uat.sh"):
        shutil.copy2(UAT / f, self_repo / "scripts" / "uat" / f)
    ops = tmp_path / "operators"
    ops.mkdir()
    env = {**os.environ, "UAT_ROOT": str(tmp_path / "uatroot"), "UAT_OPERATORS_DIR": str(ops),
           "UAT_SELF_REPO": str(self_repo)}
    return {"tmp": tmp_path, "origin": origin, "self": self_repo, "ops": ops, "env": env,
            "old": old, "main": main, "release": release}


def record(ops, name, commit_id, branch, mtime):
    d = ops / name
    d.mkdir()
    f = d / "applied.json"
    f.write_text(json.dumps({"release": name, "branch": branch, "commit": commit_id, "images": {}}))
    os.utime(f, (mtime, mtime))


def cases(w):
    p = subprocess.run(["bash", str(w["self"] / "scripts" / "uat" / "uat_cases.sh")], env=w["env"],
                       capture_output=True, text=True)
    return p.returncode, p.stdout.strip(), p.stderr


def test_the_newest_deploy_record_gives_the_cases_and_the_checkout_stays(world):
    w = world
    record(w["ops"], "slice-old", w["main"], "main", 1_000)
    record(w["ops"], "slice-43cb6655-partners", w["release"], "claude/chain-staging-7", 2_000)
    (w["ops"] / "slice-undone").mkdir()
    (w["ops"] / "slice-undone" / "applied.undone-1.json").write_text(json.dumps({"commit": w["old"]}))
    rc, out, err = cases(w)
    assert rc == 0, err
    folder, sha, frm = out.split(" ", 2)
    assert sha == w["release"] and "claude/chain-staging-7" in frm
    assert (Path(folder) / "tests/uat/staging_uat.py").read_text() == '@case("C1", "release C1")\n'
    assert (Path(folder) / "docker/Dockerfile.uat").exists()
    assert (Path(folder) / ".uat-commit").read_text().strip() == w["release"]
    assert not (Path(folder) / "README.md").exists()            # only what the runner reads
    # the watcher's own checkout is untouched: same commit, same files
    assert git(w["self"], "rev-parse", "HEAD") == w["old"]
    assert "old C1" in (w["self"] / "tests/uat/staging_uat.py").read_text()


def test_a_commit_that_is_not_on_origin_falls_back_to_main_and_says_so(world):
    w = world
    record(w["ops"], "slice-dev-only", "f" * 40, "dev/never-pushed", 2_000)
    rc, out, err = cases(w)
    assert rc == 3, err                                          # a fallback: the watcher must not count it as tested
    assert out.split(" ")[1] == w["main"]
    assert "not on origin" in err and "origin/main in place of" in out


def test_no_record_means_origin_main(world):
    rc, out, err = cases(world)
    assert rc == 0, err
    assert out.split(" ")[1] == world["main"] and "no deploy record" in out


def test_no_network_uses_the_newest_earlier_export_or_runs_nothing(world):
    w = world
    git(w["self"], "remote", "set-url", "origin", str(w["tmp"] / "gone"))
    rc, out, err = cases(w)
    assert rc == 1 and out == "" and "no UAT cases" in err
    # an earlier export exists: it is used, marked STALE
    git(w["self"], "remote", "set-url", "origin", str(w["origin"]))
    record(w["ops"], "slice-a", w["main"], "main", 1_000)
    assert cases(w)[0] == 0
    git(w["origin"], "checkout", "-q", "claude/chain-staging-7")
    newer = commit(w["origin"], "release 8 C1", "release 8")           # made after the clone: only origin has it
    git(w["self"], "remote", "set-url", "origin", str(w["tmp"] / "gone"))
    record(w["ops"], "slice-b", newer, "claude/chain-staging-7", 2_000)
    rc, out, err = cases(w)
    assert rc == 3 and out.split(" ")[1] == w["main"] and "STALE" in out


def test_an_export_is_reused_without_the_network_and_only_the_last_ones_are_kept(world):
    w = world
    w["env"]["UAT_KEEP_CASES"] = "1"
    record(w["ops"], "slice-a", w["main"], "main", 1_000)
    assert cases(w)[0] == 0
    record(w["ops"], "slice-b", w["release"], "claude/chain-staging-7", 2_000)
    assert cases(w)[0] == 0
    left = sorted(p.name for p in (w["tmp"] / "uatroot" / "cases").iterdir() if not p.name.startswith("."))
    assert left == [w["release"]]
    git(w["self"], "remote", "set-url", "origin", str(w["tmp"] / "gone"))
    rc, out, _ = cases(w)                                        # already exported: no fetch needed
    assert rc == 0 and out.split(" ")[1] == w["release"] and "STALE" not in out


def _stub(path, body):
    path.write_text("#!/usr/bin/env bash\n" + body)
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def _watcher(w, tmp_path):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    # $UAT_TEST_EXTRA: one more running container, for the tests of what the fingerprint leaves out.
    _stub(bin_ / "docker", 'case "$1" in ps) echo c1;; inspect) echo "/minimoi-portal sha256:abc"; '
                           '[ -z "${UAT_TEST_EXTRA:-}" ] || echo "$UAT_TEST_EXTRA";; esac\n')
    # stand-ins where the Mac lacks the host's Linux tools
    if shutil.which("flock") is None:
        _stub(bin_ / "flock", 'shift 3; shift; exec "$@"\n')          # flock -n -E 75 LOCK cmd
    if shutil.which("sha256sum") is None:
        _stub(bin_ / "sha256sum", 'shasum -a 256 "$@"\n')
    if subprocess.run(["head", "-n", "-1"], input="a\n", text=True, capture_output=True).returncode != 0:
        _stub(bin_ / "head", 'if [ "$1" = -n ] && [ "${2#-}" != "$2" ]; then\n'           # GNU head -n -K
                             '  awk -v k="${2#-}" \'{a[NR]=$0} END {for (i = 1; i <= NR - k; i++) print a[i]}\'\n'
                             'else exec /usr/bin/head "$@"; fi\n')
    runner = w["self"] / "scripts" / "uat" / "run_staging_uat.sh"
    _stub(runner, 'mkdir -p "$UAT_ROOT/$UAT_RUN_ID"; echo "repo=$UAT_REPO_DIR"\n'
                  'cat "$UAT_REPO_DIR/tests/uat/staging_uat.py"\n')
    env = {**w["env"], "PATH": f"{bin_}:{os.environ['PATH']}", "UAT_STABLE_SECONDS": "0"}
    watch = w["self"] / "scripts" / "uat" / "uat_watch.sh"
    return lambda extra="": subprocess.run(["bash", str(watch)], env={**env, "UAT_TEST_EXTRA": extra}, check=True,
                                           capture_output=True, text=True).stdout


def test_the_watcher_runs_the_release_cases(world, tmp_path):
    w = world
    record(w["ops"], "slice-43cb6655-partners", w["release"], "claude/chain-staging-7", 2_000)
    tick = _watcher(w, tmp_path)
    tick()                                                       # first tick: the set is new, it waits
    out = tick()
    assert f"with the cases at {w['release'][:12]} from release slice-43cb6655-partners" in out
    assert '@case("C1", "release C1")' in out
    assert (w["tmp"] / "uatroot" / ".state" / "tested_hash").exists()
    assert tick() == ""                                          # tested: nothing more until the next deploy


def test_the_vault_feeds_short_lived_container_is_no_deploy(world, tmp_path):
    """Issue 856: the feed starts a container every five minutes. It must not start a run or mark one STALE."""
    w = world
    record(w["ops"], "slice-43cb6655-partners", w["release"], "claude/chain-staging-7", 2_000)
    tick = _watcher(w, tmp_path)
    tick()
    assert "starting UAT run" in tick()
    assert tick("/dev-memory-feed-20261207T2144 sha256:feed") == ""        # the feed is running: still tested
    assert "starting UAT run" not in tick("/minimoi-uat-1 sha256:uat")      # the runner's own container, as before
    for _ in range(2):                                                     # every minute, no deploy: never a new set
        assert "starting UAT run" not in tick("/minimoi-working-files-sync sha256:sync")
    tick("/minimoi-cos sha256:new")                                        # a real change: new set, it waits
    assert "starting UAT run" in tick("/minimoi-cos sha256:new")


def test_a_fallback_run_is_not_counted_as_tested_and_not_repeated(world, tmp_path):
    w = world
    record(w["ops"], "slice-dev-only", "f" * 40, "dev/never-pushed", 2_000)
    tick = _watcher(w, tmp_path)
    tick()
    out = tick()
    assert "FALLBACK" in out and '@case("C1", "main C1")' in out and "not counted as tested" in out
    state = w["tmp"] / "uatroot" / ".state"
    assert not (state / "tested_hash").exists()
    assert list((w["tmp"] / "uatroot").glob("20*Z/CASES_FALLBACK"))
    assert "starting UAT run" not in tick()                     # the same set: no second fallback run
