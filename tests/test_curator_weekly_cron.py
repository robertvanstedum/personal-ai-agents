"""#600: the Curator briefing and AI Observations run on Sundays only, and the installer moves a host off the old lines."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SETUP = ROOT / "scripts/setup_ec2_cron.sh"
FAKE_CRONTAB = """#!/bin/bash
# crontab -l prints the stored table; crontab - replaces it from stdin.
if [ "$1" = "-l" ]; then [ -f "$CRON_STORE" ] && cat "$CRON_STORE"; exit 0; fi
cat > "$CRON_STORE.new" && mv "$CRON_STORE.new" "$CRON_STORE"
"""


def _run(tmp_path, existing: str) -> list[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    fake = bin_dir / "crontab"
    fake.write_text(FAKE_CRONTAB)
    fake.chmod(0o755)
    scripts = tmp_path / "scripts"
    scripts.mkdir(exist_ok=True)
    for name in ("run_curator_cron_ec2.sh", "run_intelligence_cron_ec2.sh"):
        (scripts / name).write_text("#!/bin/bash\n")
    store = tmp_path / "crontab.txt"
    store.write_text(existing)
    text = SETUP.read_text().replace("/opt/minimoi/scripts", str(scripts)).replace("/opt/minimoi/logs", str(tmp_path / "logs"))
    script = tmp_path / "setup.sh"
    script.write_text(text)
    run = subprocess.run(["bash", str(script)], capture_output=True, text=True,
                         env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "CRON_STORE": str(store)})
    assert run.returncode == 0, run.stderr
    return [line for line in store.read_text().splitlines() if line.strip()]


def _schedule(lines: list[str], script: str) -> list[str]:
    return [" ".join(line.split()[:5]) for line in lines if script in line]


def test_a_new_host_gets_the_sunday_lines(tmp_path):
    lines = _run(tmp_path, "")
    assert _schedule(lines, "run_curator_cron_ec2.sh") == ["0 * * * 0"]
    assert _schedule(lines, "run_intelligence_cron_ec2.sh") == ["15 * * * 0"]


def test_a_host_on_the_daily_lines_is_moved_and_other_jobs_are_kept(tmp_path):
    other = "40 4 * * * /opt/other/job.sh # unrelated"
    old = "\n".join(["0 * * * * /x/run_curator_cron_ec2.sh >> /x/curator_cron.log 2>&1", other,
                     "15 * * * * /x/run_intelligence_cron_ec2.sh >> /x/intelligence_cron.log 2>&1"]) + "\n"
    lines = _run(tmp_path, old)
    assert _schedule(lines, "run_curator_cron_ec2.sh") == ["0 * * * 0"]
    assert _schedule(lines, "run_intelligence_cron_ec2.sh") == ["15 * * * 0"]
    assert other in lines and len(lines) == 3


def test_a_second_run_changes_nothing(tmp_path):
    first = _run(tmp_path, "")
    assert _run(tmp_path, "\n".join(first) + "\n") == first


def test_the_job_register_expects_a_weekly_run():
    jobs = {job["id"]: job for job in json.loads((ROOT / "config/scheduled_jobs.json").read_text())["jobs"]}
    for job_id in ("curator-daily", "intelligence-daily"):       # ids kept: other records name them
        job = jobs[job_id]
        assert job["expected_every_s"] == 604800 and job["missed_after_s"] > 604800
        assert "Sundays" in job["schedule"]["text"] and "weekly" in job["name"]
