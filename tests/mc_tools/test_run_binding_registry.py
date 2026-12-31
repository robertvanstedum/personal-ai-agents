"""Runs the plugin's run-binding tests (test_run_binding_registry.mjs) with node, so the suite notices when they fail.
Nothing ran them before: the argument limit went from 64 to 128 KB and the file failed unseen."""
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def test_the_run_binding_registry():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    done = subprocess.run([node, "--test", "tests/mc_tools/test_run_binding_registry.mjs"], cwd=ROOT,
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, (done.stdout + done.stderr)[-3000:]
