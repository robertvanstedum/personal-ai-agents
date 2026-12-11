"""scripts/mc_host/install_three_builders.sh, on a fake runner that already has the builder sandbox (PR 878)."""
import hashlib
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/mc_host/install_three_builders.sh"
SANDBOX_SCRIPT = REPO / "scripts/mc_host/install_builder_tests.sh"
OLD_RUNNER = REPO / "tests/mc_delegation_runner/fixtures/installed_runner_64dc69e7.py"
PKG = REPO / "core/mc_delegation_runner"
FILES = ("commands.py", "builder_pytest.py", "cost.py", "envelope.py", "dispatcher_adapter.py", "grok_fence.py")


def sha(p):
    return "folder" if p.is_dir() else hashlib.sha256(p.read_bytes()).hexdigest() if p.exists() else "absent"


def show(ref, name):
    return subprocess.run(["git", "show", f"{ref}:core/mc_delegation_runner/{name}"], cwd=REPO, check=True,
                          capture_output=True).stdout


def pinned(script):
    """The commit a script installs from (its SOURCE= line). CI's checkout has that commit but no local branch name
    for it, and origin/main moves on, so every version here comes from a pinned commit."""
    return next(l.split("=", 1)[1] for l in script.read_text().splitlines() if l.startswith("SOURCE="))


SANDBOX = pinned(SANDBOX_SCRIPT)      # the builder sandbox's commit; its other files are main's from before this script
needs_zsh = pytest.mark.skipif(shutil.which("zsh") is None or shutil.which("patch") is None, reason="zsh and patch")


def run(script, home, *args):
    return subprocess.run(["zsh", str(script), "dev", *args, "--no-restart"], env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
                          capture_output=True, text=True)


def arrays():
    text = "\n".join(line.split("#", 1)[0] for line in SCRIPT.read_text().splitlines())    # comments off
    grab = lambda name: text[text.index(f"\n{name}=(") + len(name) + 3:text.index(")", text.index(f"\n{name}=("))].split()
    return grab("FROM"), grab("TO")


@pytest.fixture
def home(tmp_path):
    """A version 1 runner as the staging runner is now: builder tests and the sandbox installed (PR 878)."""
    pkg = tmp_path / "minimoi-runtime/runner-dev/bundle/core/mc_delegation_runner"
    pkg.mkdir(parents=True)
    (tmp_path / "minimoi-runtime/runner-dev/work").mkdir()
    shutil.copy(OLD_RUNNER, pkg / "runner.py")
    (pkg / "commands.py").write_bytes(show("49f0d5bf", "commands.py"))
    for name in ("cost.py", "envelope.py", "dispatcher_adapter.py"):
        (pkg / name).write_bytes(show(SANDBOX, name))
    out = run(SANDBOX_SCRIPT, tmp_path)
    assert out.returncode == 0, out.stdout + out.stderr
    return tmp_path, pkg


def state(pkg):
    return [sha(pkg / f) for f in FILES]


def source():
    return [hashlib.sha256(show(pinned(SCRIPT), f)).hexdigest() for f in FILES]


def test_the_script_s_hashes_are_the_sandbox_version_and_this_checkout():
    frm, to = arrays()
    assert to == source()
    assert frm[:5] == [hashlib.sha256(show(SANDBOX, f)).hexdigest() for f in FILES[:5]] and frm[5] == "absent"


@needs_zsh
def test_install_then_restore(home):
    h, pkg = home
    before, runner = state(pkg), sha(pkg / "runner.py")
    out = run(SCRIPT, h)
    assert out.returncode == 0 and "installed" in out.stdout, out.stdout + out.stderr
    assert state(pkg) == source() and sha(pkg / "runner.py") == runner
    assert run(SCRIPT, h).stdout.strip().endswith("already installed; nothing to do")
    out = run(SCRIPT, h, "--restore")
    assert out.returncode == 0 and "put back" in out.stdout
    assert state(pkg) == before and not (pkg / "grok_fence.py").exists()


@needs_zsh
def test_check_changes_nothing(home):
    h, pkg = home
    before = state(pkg)
    out = run(SCRIPT, h, "--check")
    assert out.returncode == 0 and "would install" in out.stdout and state(pkg) == before


@needs_zsh
@pytest.mark.parametrize("damage", ["runner", "commands"])
def test_an_unexpected_installed_file_stops_it_with_nothing_changed(home, damage):
    h, pkg = home
    target = pkg / ("runner.py" if damage == "runner" else "commands.py")
    target.write_text(target.read_text() + "\n# changed by hand\n")
    before = state(pkg)
    out = run(SCRIPT, h)
    assert out.returncode == 1 and "nothing changed" in out.stdout and state(pkg) == before


@needs_zsh
def test_a_failure_halfway_puts_the_old_files_back(home):
    h, pkg = home
    before = state(pkg)
    (pkg / "grok_fence.py.new").mkdir()                   # the last file's move fails: a folder cannot replace it
    out = run(SCRIPT, h)
    assert out.returncode == 1 and "old files are back" in out.stdout, out.stdout + out.stderr
    assert state(pkg) == before and not list(pkg.glob("*.new"))


@needs_zsh
def test_a_busy_runner_is_left_alone(home):
    h, pkg = home
    (h / "minimoi-runtime/runner-dev/work/job-g1").mkdir()
    before = state(pkg)
    out = run(SCRIPT, h)
    assert out.returncode == 1 and "holds a job" in out.stdout and state(pkg) == before


@needs_zsh
def test_restore_without_a_backup_changes_nothing(home):
    h, pkg = home
    assert run(SCRIPT, h).returncode == 0
    for b in (h / "minimoi-runtime/runner-dev").glob("backup-three-builders-*"):
        shutil.rmtree(b)
    out = run(SCRIPT, h, "--restore")
    assert out.returncode == 1 and "no sound backup" in out.stdout and state(pkg) == source()
