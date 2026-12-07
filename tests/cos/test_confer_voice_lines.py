"""A finished call's live lines leave Confer once its block is shown (the node tests)."""
import shutil
import subprocess
from pathlib import Path

import pytest


def test_confer_voice_lines():
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    run = subprocess.run([node, "--test", str(Path(__file__).with_name("confer_voice_lines.test.mjs"))],
                         capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stdout + run.stderr
