"""scripts/mc_host/install_builder_tests.sh against a fake runner folder: installs the reviewed files over exactly the
expected ones, refuses anything else with nothing changed, and puts the old files back."""
import hashlib
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/mc_host/install_builder_tests.sh"
OLD_RUNNER = REPO / "tests/mc_delegation_runner/fixtures/installed_runner_be0d9b34.py"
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


def test_install_then_restore(home):
    h, pkg = home
    before = (sha(pkg / "runner.py"), sha(pkg / "commands.py"))
    out = run(h)
    assert out.returncode == 0, out.stdout + out.stderr
    assert sha(pkg / "commands.py") == sha(REPO / "core/mc_delegation_runner/commands.py")
    assert "test_python=test_python" in (pkg / "runner.py").read_text()
    assert run(h).stdout.strip().endswith("already installed; nothing to do")
    (backup,) = (h / "minimoi-runtime/runner-dev").glob("backup-builder-tests-*")
    assert (sha(backup / "runner.py"), sha(backup / "commands.py")) == before
    out = run(h, "--restore")
    assert out.returncode == 0 and (sha(pkg / "runner.py"), sha(pkg / "commands.py")) == before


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
