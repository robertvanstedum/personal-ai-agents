"""#600: the Curator briefing and AI Observations run on Sundays only, and the installer moves a host off the old lines."""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SETUP = ROOT / "scripts/setup_ec2_cron.sh"
CURATOR = "run_curator_cron_ec2.sh"
INTELLIGENCE = "run_intelligence_cron_ec2.sh"
FAKE_CRONTAB = """#!/bin/bash
# crontab -l prints the stored table; crontab - replaces it from stdin. Every write is counted.
# FIRST_LIST_FAILS makes only the first listing fail, as "exit code|message".
if [ "$1" = "-l" ]; then
  if [ -n "$FIRST_LIST_FAILS" ] && [ ! -e "$CRON_STORE.listed" ]; then
    touch "$CRON_STORE.listed"
    [ -z "${FIRST_LIST_FAILS#*|}" ] || echo "${FIRST_LIST_FAILS#*|}" >&2
    exit "${FIRST_LIST_FAILS%%|*}"
  fi
  [ -f "$CRON_STORE" ] || { echo "no crontab for tester" >&2; exit 1; }
  cat "$CRON_STORE"; exit 0
fi
cat > "$CRON_STORE.new" && mv "$CRON_STORE.new" "$CRON_STORE"
echo write >> "$CRON_STORE.writes"
"""


def _setup(tmp_path, existing: bytes | None, first_list_fails: str = ""):
    """Run the installer on a disposable table (None: no table). Returns the run, the table's bytes, the write count."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    fake = bin_dir / "crontab"
    fake.write_text(FAKE_CRONTAB)
    fake.chmod(0o755)
    scripts = tmp_path / "scripts"
    scripts.mkdir(exist_ok=True)
    for name in (CURATOR, INTELLIGENCE):
        (scripts / name).write_text("#!/bin/bash\n")
    store = tmp_path / "crontab.txt"
    for leftover in (store, tmp_path / "crontab.txt.writes", tmp_path / "crontab.txt.listed"):
        leftover.unlink(missing_ok=True)
    if existing is not None:
        store.write_bytes(existing)
    text = SETUP.read_text().replace("/opt/minimoi/scripts", str(scripts)).replace("/opt/minimoi/logs", str(tmp_path / "logs"))
    script = tmp_path / "setup.sh"
    script.write_text(text)
    run = subprocess.run(["bash", str(script)], capture_output=True, text=True, errors="replace",
                         env={**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "CRON_STORE": str(store),
                              "FIRST_LIST_FAILS": first_list_fails})
    writes = tmp_path / "crontab.txt.writes"
    return run, store.read_bytes() if store.exists() else None, len(writes.read_text().split()) if writes.exists() else 0


def _run(tmp_path, existing: str) -> list[str]:
    run, table, _writes = _setup(tmp_path, existing.encode())
    assert run.returncode == 0, run.stderr
    return [line for line in table.decode().splitlines() if line.strip()]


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


def test_a_second_run_writes_nothing(tmp_path):
    _, first, writes = _setup(tmp_path, b"40 4 * * * /opt/other/job.sh\n")
    assert writes == 1
    run, second, writes = _setup(tmp_path, first)
    assert run.returncode == 0 and second == first and writes == 0


def test_a_confirmed_absent_table_gets_both_lines_in_one_write(tmp_path):
    run, table, writes = _setup(tmp_path, None)
    assert run.returncode == 0, run.stderr
    assert len(table.splitlines()) == 2 and writes == 1


@pytest.mark.parametrize("failure", ["2|", "1|", "1|crontab: cannot open your crontab: Permission denied",
                                     "1|no crontab for tester could be opened"])
def test_a_table_that_cannot_be_read_stops_the_setup_and_no_job_is_lost(tmp_path, failure):
    other = b"40 4 * * * /opt/other/job.sh # unrelated\n"
    run, table, writes = _setup(tmp_path, other, first_list_fails=failure)
    assert run.returncode == 1 and "nothing was changed" in run.stderr
    assert table == other and writes == 0


def test_the_exact_weekly_line_does_not_hide_an_older_daily_one(tmp_path):
    _, weekly, _ = _setup(tmp_path, None)
    daily = f"0 * * * * /x/{CURATOR} >> /x/log 2>&1\n".encode()
    for table in (daily + weekly, weekly + daily):
        run, result, writes = _setup(tmp_path, table)
        assert run.returncode == 0, run.stderr
        assert sorted(result.splitlines()) == sorted(weekly.splitlines()) and writes == 1


@pytest.mark.parametrize("command", [
    f"/x/{CURATOR}", f"bash /x/{CURATOR}", f"/usr/bin/flock -n /tmp/lock /x/{CURATOR}", f"cd /x && ./{CURATOR}",
    f"HOME=/x nice -n 10 '/x/{CURATOR}'"])
@pytest.mark.parametrize("when", ["0 * * * *", "@daily", "  5\t6 * * 1-5"])
def test_other_forms_of_the_same_job_are_replaced(tmp_path, when, command):
    lines = _run(tmp_path, f"{when} {command} >> /x/log 2>&1\n")
    assert _schedule(lines, CURATOR) == ["0 * * * 0"] and len(lines) == 2


def test_every_other_line_is_kept_byte_for_byte_and_in_its_place(tmp_path):
    before = (b"# a note about run_curator_cron_ec2.sh\n\nMAILTO=\"\"\n  40  4\t* * * /opt/other/job.sh   \\n \xff\n"
              + f"7 7 * * * cp /x/{CURATOR} /backup/\n8 8 * * * bash /opt/check.sh /x/{INTELLIGENCE}\n"
                f"9 9 * * * /x/{CURATOR}.old\n".encode())
    after = b"CRON_TZ=America/Chicago\n15 6 * * * /opt/last.sh"      # no newline at the end
    run, table, _ = _setup(tmp_path, before + f"0 * * * * /x/{CURATOR}\n15 * * * * /x/{INTELLIGENCE}\n".encode() + after)
    assert run.returncode == 0, run.stderr
    assert table.startswith(before) and table.endswith(after + b"\n")
    managed = table[len(before):-len(after) - 1].splitlines()
    assert [line[:11] for line in managed] == [b"0 * * * 0 /", b"15 * * * 0 "]
    assert run.stderr.count("NOTICE: kept, check by hand") == 3


def test_the_job_register_expects_a_weekly_run():
    jobs = {job["id"]: job for job in json.loads((ROOT / "config/scheduled_jobs.json").read_text())["jobs"]}
    for job_id in ("curator-daily", "intelligence-daily"):       # ids kept: other records name them
        job = jobs[job_id]
        assert job["expected_every_s"] == 604800 and job["missed_after_s"] > 604800
        assert "Sundays" in job["schedule"]["text"] and "weekly" in job["name"]
