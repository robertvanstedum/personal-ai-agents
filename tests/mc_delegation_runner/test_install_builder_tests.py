"""scripts/mc_host/install_builder_tests.sh against a fake runner folder: installs the reviewed files over exactly the
expected ones, refuses anything else with nothing changed, and puts the old files back."""
import hashlib
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/mc_host/install_builder_tests.sh"
OLD_RUNNER = REPO / "tests/mc_delegation_runner/fixtures/installed_runner_64dc69e7.py"
pytestmark = pytest.mark.skipif(shutil.which("zsh") is None or shutil.which("patch") is None, reason="zsh and patch")


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def old_commands():
    return subprocess.run(["git", "show", "49f0d5bf:core/mc_delegation_runner/commands.py"], cwd=REPO, check=True,
                          capture_output=True).stdout


@pytest.fixture
def home(tmp_path):
    pkg = tmp_path / "minimoi-runtime/runner-dev/bundle/core/mc_delegation_runner"
    pkg.mkdir(parents=True)
    (tmp_path / "minimoi-runtime/runner-dev/work").mkdir()
    shutil.copy(OLD_RUNNER, pkg / "runner.py")
    (pkg / "commands.py").write_bytes(old_commands())
    return tmp_path, pkg


def run(home, *args):
    return subprocess.run(["zsh", str(SCRIPT), "dev", *args, "--no-restart"], env={"HOME": str(home), "PATH": "/usr/bin:/bin"},
                          capture_output=True, text=True)


def source_sha(name):
    """The sandbox commit's file (the script installs from SOURCE, not from the working tree)."""
    import hashlib
    src = next(l.split("=", 1)[1] for l in SCRIPT.read_text().splitlines() if l.startswith("SOURCE="))
    data = subprocess.run(["git", "show", f"{src}:core/mc_delegation_runner/{name}"], cwd=REPO, check=True,
                          capture_output=True).stdout
    return hashlib.sha256(data).hexdigest()


def constants():
    return dict(line.split("=", 1) for line in SCRIPT.read_text().splitlines() if line.startswith(("FROM_", "TO_")))


def test_the_scripts_hashes_are_the_files_it_installs_and_finds(home):
    h, pkg = home
    c = constants()
    assert c["FROM_RUNNER"] == sha(OLD_RUNNER) and c["FROM_COMMANDS"] == sha(pkg / "commands.py")
    assert c["TO_COMMANDS"] == source_sha("commands.py")
    assert c["TO_PYTEST"] == source_sha("builder_pytest.py")


def test_install_then_restore(home):
    h, pkg = home
    before = (sha(pkg / "runner.py"), sha(pkg / "commands.py"))
    out = run(h)
    assert out.returncode == 0, out.stdout + out.stderr
    assert sha(pkg / "commands.py") == source_sha("commands.py")
    assert "test_python=test_python" in (pkg / "runner.py").read_text()
    assert sha(pkg / "builder_pytest.py") == source_sha("builder_pytest.py")
    assert run(h).stdout.strip().endswith("already installed; nothing to do")
    (backup,) = (h / "minimoi-runtime/runner-dev").glob("backup-builder-tests-*")
    assert (sha(backup / "runner.py"), sha(backup / "commands.py")) == before
    out = run(h, "--restore")
    assert out.returncode == 0 and (sha(pkg / "runner.py"), sha(pkg / "commands.py")) == before
    assert not (pkg / "builder_pytest.py").exists()


def test_another_installed_version_or_a_busy_runner_changes_nothing(home):
    h, pkg = home
    (pkg / "runner.py").write_text((pkg / "runner.py").read_text() + "\n# changed\n")
    before = (sha(pkg / "runner.py"), sha(pkg / "commands.py"))
    out = run(h)
    assert out.returncode == 1 and "not the expected version" in out.stdout
    assert (sha(pkg / "runner.py"), sha(pkg / "commands.py")) == before
    shutil.copy(OLD_RUNNER, pkg / "runner.py")
    (h / "minimoi-runtime/runner-dev/work/job-g1").mkdir()
    out = run(h)
    assert out.returncode == 1 and "holds a job" in out.stdout and sha(pkg / "runner.py") == sha(OLD_RUNNER)
    assert not list((h / "minimoi-runtime/runner-dev").glob("backup-builder-tests-*"))


def test_check_changes_nothing(home):
    h, pkg = home
    before = (sha(pkg / "runner.py"), sha(pkg / "commands.py"))
    out = run(h, "--check")
    assert out.returncode == 0 and "would install" in out.stdout
    assert (sha(pkg / "runner.py"), sha(pkg / "commands.py")) == before


def test_a_failure_halfway_puts_the_old_files_back(home):
    h, pkg = home
    before = (sha(pkg / "runner.py"), sha(pkg / "commands.py"))
    (pkg / "runner.py.new").mkdir()                       # the last move fails: a folder cannot replace runner.py
    out = run(h)
    assert out.returncode == 1 and "old files are back" in out.stdout, out.stdout + out.stderr
    assert (sha(pkg / "runner.py"), sha(pkg / "commands.py")) == before and not (pkg / "builder_pytest.py").exists()
    assert not list(pkg.glob("*.new"))


def test_a_claimed_job_without_a_workspace_counts_as_busy_and_an_old_one_does_not(home):
    h, pkg = home
    art = h / "minimoi-runtime/runner-dev/artifacts"
    art.mkdir()
    (art / "old-g1.stage.json").write_text('{"stage": "started", "pgid": 1}')
    os.utime(art / "old-g1.stage.json", (0, 0))           # a stage left by a job long gone
    (art / "done-g1.stage.json").write_text('{"stage": "artifacts", "status": "completed"}')
    assert run(h, "--check").returncode == 0
    (art / "new-g1.stage.json").write_text('{"stage": "preparing"}')
    out = run(h)
    assert out.returncode == 1 and "holds a job" in out.stdout and sha(pkg / "runner.py") == sha(OLD_RUNNER)


def test_restore_without_a_backup_changes_nothing(home):
    h, pkg = home
    assert run(h).returncode == 0
    for b in (h / "minimoi-runtime/runner-dev").glob("backup-builder-tests-*"):
        shutil.rmtree(b)
    out = run(h, "--restore")
    assert out.returncode == 1 and "no sound backup" in out.stdout
    assert sha(pkg / "builder_pytest.py") == source_sha("builder_pytest.py")


def earlier_versions():
    text = SCRIPT.read_text()
    block = text[text.index("EARLIER=(") + 9:text.index(")", text.index("EARLIER=("))]
    return [tuple(x.split(":")) for x in block.split()]


@pytest.mark.parametrize("version", ["84adfe9b", "178d1f28"])          # v0.2 on both runners, v0.3 on staging
def test_an_earlier_version_is_upgraded_and_put_back_as_it_was(home, version):
    h, pkg = home
    c = constants()
    assert run(h).returncode == 0
    for name in ("commands.py", "builder_pytest.py"):
        (pkg / name).write_bytes(subprocess.run(["git", "show", f"{version}:core/mc_delegation_runner/{name}"], cwd=REPO,
                                                check=True, capture_output=True).stdout)
    assert (sha(pkg / "commands.py"), sha(pkg / "builder_pytest.py")) in earlier_versions()
    for b in (h / "minimoi-runtime/runner-dev").glob("backup-builder-tests-*"):
        shutil.rmtree(b)
    before = (sha(pkg / "runner.py"), sha(pkg / "commands.py"), sha(pkg / "builder_pytest.py"))
    out = run(h)
    assert out.returncode == 0, out.stdout + out.stderr
    assert sha(pkg / "commands.py") == c["TO_COMMANDS"] == source_sha("commands.py")
    assert sha(pkg / "builder_pytest.py") == c["TO_PYTEST"] and sha(pkg / "runner.py") == before[0]
    assert run(h, "--restore").returncode == 0
    assert (sha(pkg / "runner.py"), sha(pkg / "commands.py"), sha(pkg / "builder_pytest.py")) == before
