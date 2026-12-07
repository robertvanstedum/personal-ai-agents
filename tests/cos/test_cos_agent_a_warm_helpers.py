"""The image build step that keeps OpenClaw's helper threads alive between turns changes exactly two known lines, or
changes nothing and fails the build."""
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "docker/cos-agent-a/keep-helpers-warm.mjs"
PLACEMENT = "const WORKER_PLACEMENT_RECONCILE_INTERVAL_MS = 6e4;"
EXECUTION = "const IDLE_EXECUTION_MS = 6e4;"

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="needs node")


def _dist(tmp_path, placement=PLACEMENT, execution=EXECUTION):
    (tmp_path / "server-worker-placement-startup-Ab1.mjs").write_text(f"let a;\n{placement}\nlet b;\n")
    (tmp_path / "openclaw-agent-execution-Cd2.mjs").write_text(f"{execution}\n")
    (tmp_path / "other-Ef3.mjs").write_text(f"{EXECUTION}\n")
    return {p.name: p.read_text() for p in tmp_path.iterdir()}


def _run(dist):
    return subprocess.run(["node", str(SCRIPT), str(dist)], capture_output=True, text=True, timeout=60)


@needs_node
def test_it_changes_only_the_two_lines(tmp_path):
    before = _dist(tmp_path)
    done = _run(tmp_path)
    assert done.returncode == 0, done.stderr
    assert (tmp_path / "server-worker-placement-startup-Ab1.mjs").read_text() == "let a;\n" + PLACEMENT.replace("6e4", "864e5") + "\nlet b;\n"
    assert (tmp_path / "openclaw-agent-execution-Cd2.mjs").read_text() == EXECUTION.replace("6e4", "18e5") + "\n"
    assert (tmp_path / "other-Ef3.mjs").read_text() == before["other-Ef3.mjs"]


@needs_node
@pytest.mark.parametrize("changed", [
    {"execution": "const IDLE_EXECUTION_MS = 9e4;"},
    {"placement": "const RENAMED = 6e4;"},
    {"placement": f"{PLACEMENT}\n{PLACEMENT}"},
])
def test_a_different_openclaw_fails_the_build_and_writes_nothing(tmp_path, changed):
    before = _dist(tmp_path, **changed)
    done = _run(tmp_path)
    assert done.returncode != 0 and "OpenClaw has changed" in done.stderr
    assert {p.name: p.read_text() for p in tmp_path.iterdir()} == before


def test_the_image_runs_it():
    dockerfile = (ROOT / "docker/Dockerfile.cos-agent-a").read_text()
    assert "RUN node /opt/minimoi/cos-agent-a/keep-helpers-warm.mjs /app/dist" in dockerfile
