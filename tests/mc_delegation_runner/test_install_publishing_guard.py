"""The production runner installer refuses code that would stop draft pull requests (10 Dec 2026)."""
import io
import os
import pathlib
import subprocess
import tarfile

import pytest

SCRIPT = pathlib.Path(__file__).resolve().parents[2] / "scripts/mc_host/install_delegation_runner.sh"


def _install(tmp_path, publish_source, **extra):
    """Run the installer with git, security and launchctl replaced; ``git archive`` yields ``publish_source``."""
    archive = tmp_path / "code.tar"
    with tarfile.open(archive, "w") as tar:
        data = publish_source.encode()
        info = tarfile.TarInfo("core/mc_delegation_runner/publish.py")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    stubs = tmp_path / "bin"
    stubs.mkdir()
    git = '#!/bin/bash\ncase "$3" in archive) cat "%s";; rev-parse) echo abc1234;; esac\n' % archive
    for name, body in {"git": git, "security": "#!/bin/bash\nexit 0\n", "launchctl": "#!/bin/bash\nexit 0\n"}.items():
        (stubs / name).write_text(body)
        (stubs / name).chmod(0o755)
    home = tmp_path / "home"
    (home / "Library/LaunchAgents").mkdir(parents=True)
    (home / "minimoi-runtime/runner-prod/mirrors/personal-ai-agents.git").mkdir(parents=True)
    env = {"HOME": str(home), "PATH": f"{stubs}:/usr/bin:/bin", **extra}
    run = subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60)
    return run, home / "minimoi-runtime/runner-prod/bundle"


def test_refuses_code_that_no_longer_publishes(tmp_path):
    run, bundle = _install(tmp_path, 'return {"state": "refused", "code": "trusted_publisher_required"}\n')
    assert run.returncode == 3, run.stderr
    assert "does not open draft pull requests" in run.stderr
    assert not bundle.exists()


@pytest.mark.parametrize("source,extra", [
    ("publishes = True\n", {}),
    ('code = "trusted_publisher_required"\n', {"MINIMOI_ALLOW_NO_PUBLISH": "1"}),
])
def test_installs_when_it_publishes_or_when_told_to(tmp_path, source, extra):
    run, bundle = _install(tmp_path, source, **extra)
    assert run.returncode == 0, run.stderr
    assert (bundle / "run_runner.py").exists()
