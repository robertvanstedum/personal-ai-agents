"""The browser-side call tests no other Python test starts. Two of them failed from 7 Nov to 30 Dec 2026 unseen, because
nothing in the suite ran them. A new .mjs here must be started by a Python test: the second test says so."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
HERE = Path(__file__).resolve().parent
SCRIPTS = ("test_binding_integrated", "test_confirm_by_voice", "test_controller_no_change", "test_playback_drain",
           "test_response_binding", "test_session_a3", "test_voice_quiet_check", "test_voice_stall_watch",
           "test_voice_text_latency", "test_walk_session_keepalive")


@pytest.mark.parametrize("name", SCRIPTS)
def test_page_script(name):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    done = subprocess.run([node, f"tests/realtime_voice/{name}.mjs"], cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, (done.stdout + done.stderr)[-3000:]


def test_every_page_script_is_started_by_a_python_test():
    started = {f"{name}.mjs" for name in SCRIPTS}
    for path in [*HERE.glob("*.py"), *(ROOT / "tests").glob("*.py")]:
        code = re.sub(r'""".*?"""', "", path.read_text(encoding="utf-8"), flags=re.S)
        started |= set(re.findall(r'["/](test_\w+\.mjs)"', code))
    assert {p.name for p in HERE.glob("*.mjs")} <= started
