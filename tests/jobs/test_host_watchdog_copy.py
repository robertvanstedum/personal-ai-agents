"""The watchdog's reports reach the folder the portal really reads (scripts/jobs/host_watchdog.sh), 1 January 2027."""
from pathlib import Path
import subprocess

SCRIPT = (Path(__file__).resolve().parents[2] / "scripts/jobs/host_watchdog.sh").read_text()


def run(tmp_path, over, code=0):
    """The script's own ``report``, with a stand-in for the judge that writes one report into the volume."""
    volume, other = tmp_path / "volume", tmp_path / "over"
    volume.mkdir(exist_ok=True)
    other.mkdir(exist_ok=True)
    (other / "health-dev.json").write_text("old")
    body = SCRIPT[SCRIPT.index("report() {"):]
    body = body[:body.index("\n}\n") + 3].replace("/usr/bin/python3 -I -B", "sh")
    judge = tmp_path / "judge.sh"
    judge.write_text(f'echo new > "$MINIMOI_JOBS_HEALTH_DIR/health-dev.json"; exit {code}\n')
    folder = {"other": other, "same": volume, "none": ""}[over]
    done = subprocess.run(["sh", "-euc", f'MINIMOI_JOBS_HEALTH_DIR="{volume}"; export MINIMOI_JOBS_HEALTH_DIR; over="{folder}"\n{body}\nreport "{judge}"'])
    return done.returncode, (volume / "health-dev.json").read_text().strip(), (other / "health-dev.json").read_text().strip()


def test_a_folder_mounted_over_the_volume_gets_the_report_too(tmp_path):
    assert run(tmp_path, "other") == (0, "new", "new")
    assert not list((tmp_path / "over").glob(".*"))


def test_one_place_stays_one_place_and_the_judges_own_result_is_kept(tmp_path):
    assert run(tmp_path, "none") == (0, "new", "old")
    assert run(tmp_path, "same", code=3) == (3, "new", "old")
    assert run(tmp_path, "other", code=3) == (3, "new", "new")


def test_both_modes_go_through_it():
    assert SCRIPT.count('report "$tools/scripts/jobs/') == 2 and "exec /usr/bin/python3" not in SCRIPT
