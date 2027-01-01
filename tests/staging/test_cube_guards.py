"""The setup of the stop file and the witness on staging (scripts/staging/cube_guards.sh): safe to run again, and never over what is there."""
import json
import os
from pathlib import Path
import subprocess
import sys

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "scripts/staging/cube_guards.sh"
DOCKER = """#!/bin/sh
echo "$@" >> "$STAGING_ROOT/docker.log"
case "$1" in
 exec) case "$*" in *access_witness.py*) echo "witness created with 2 changes";; esac;;
 cp) printf '{"schema":"minimoi.access-witness.v1","no":2,"at":"2027-01-01T08:00:00Z","changes":[1,2]}' > "$4";;
esac
"""


def run(tmp_path, *args):
    (tmp_path / "bin").mkdir(exist_ok=True)
    fake = tmp_path / "bin/docker"
    fake.write_text(DOCKER)
    fake.chmod(0o755)
    env = {**os.environ, "STAGING_ROOT": str(tmp_path), "PYTHON": sys.executable, "PATH": f"{tmp_path}/bin:{os.environ['PATH']}"}
    return subprocess.run(["bash", str(SCRIPT), *args], env=env, capture_output=True, text=True)


def test_it_makes_both_once_and_a_second_run_keeps_a_stop_and_the_witness(tmp_path):
    first = run(tmp_path, "prepare")
    assert first.returncode == 0 and "witness: 2 changes" in first.stdout, first.stderr
    assert (tmp_path / "cube-witness").stat().st_mode & 0o777 == 0o700            # clone_container's --mount-own asks for it
    stop = [str(tmp_path / "cube-tools/stop")]
    assert subprocess.run([*stop, "set", "installation", "--by", "owner"], capture_output=True).returncode == 0
    (tmp_path / "cube-witness/access.json").write_text('{"no": 9, "at": "later"}')
    again = run(tmp_path, "prepare")
    assert again.returncode == 0 and "witness: 9 changes" in again.stdout and '"installation"' in again.stdout
    assert (tmp_path / "docker.log").read_text().count("access_witness.py") == 1
    assert subprocess.run([*stop, "lift", "installation", "--by", "owner"], capture_output=True).returncode == 0
    assert json.loads((tmp_path / "cube-stop/stops.json").read_text())["stops"] == []


def test_a_damaged_stop_file_is_never_replaced(tmp_path):
    assert run(tmp_path, "prepare").returncode == 0
    (tmp_path / "cube-stop/stops.json").write_text("{")
    again = run(tmp_path, "prepare")
    assert again.returncode == 1 and "put it right first" in again.stderr
    assert (tmp_path / "cube-stop/stops.json").read_text() == "{"


def test_only_the_portal_may_write_the_witness(tmp_path):
    portal, scheduler = run(tmp_path, "options", "minimoi-portal").stdout, run(tmp_path, "options", "minimoi-cos-scheduler").stdout
    assert "--mount-own" in portal and "--mount-own" not in scheduler
    for text in (portal, scheduler):
        assert "MINIMOI_STOP_FILE=/run/cube-stop/stops.json" in text and "MINIMOI_GRANT_WITNESS_FILE=/run/cube-witness/access.json" in text
    assert run(tmp_path, "options", "minimoi-mc-agent").returncode == 2
