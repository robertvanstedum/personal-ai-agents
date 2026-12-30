"""A failed planning health check reaches the owner once per incident (issue 1061)."""
import json
import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from core.jobs import health, registry, status
from scripts.jobs import daily_health, planning_health, watchdog
from scripts.operations import host_script_parity as parity

REPO = Path(__file__).resolve().parents[2]
T0 = datetime(2026, 12, 30, 0, 0, tzinfo=timezone.utc)
IDS = ("planning-writer", "planning-reconcile")
BAD = {"writer": "failed", "reconciliation": "failed", "code": "check_failed", "stage": "refresh", "reason": "git_failed"}
GOOD = {"writer": "ok", "reconciliation": "ok", "code": "checked"}


class Host:
    """The five-minute runner and the hourly watchdog on one folder, with the shipped registry's planning entries."""

    def __init__(self, tmp, monkeypatch, host="ec2"):
        self.root, self.host, self.now, self.sent = tmp / "jobs", host, T0, []
        doc = json.loads((REPO / "config/scheduled_jobs.json").read_text())
        doc["jobs"] = [j for j in doc["jobs"] if j["id"].startswith(IDS)]
        self.registry = tmp / "scheduled_jobs.json"
        self.registry.write_text(json.dumps(doc))
        outer = self

        class Clock(datetime):
            @classmethod
            def now(cls, tz=None):
                return outer.now
        monkeypatch.setattr(planning_health, "datetime", Clock)

    def run(self, reply, minutes=5):
        self.now += timedelta(minutes=minutes)
        return planning_health.run(self.root, self.host, self.registry, check=lambda: dict(reply))

    def watch(self):
        self.now += timedelta(seconds=30)
        return watchdog.run(jobs_root=self.root, host=self.host, registry_path=self.registry, now=lambda: self.now,
                            sender=lambda text: self.sent.append(text) or "sent", out=open(os.devnull, "w"))


@pytest.fixture
def host(tmp_path, monkeypatch):
    return Host(tmp_path, monkeypatch)


def test_shipped_entries_are_watched_and_tell_after_fifteen_minutes():
    reg = registry.load(REPO / "config/scheduled_jobs.json")
    for job_id in IDS + tuple(i + "-dev" for i in IDS):
        job = reg.get(job_id)
        assert job.failed_after_s == 900 and not job.optional and not job.retired
        assert job.evidence == {"kind": "status_file"}


def test_a_failed_run_says_that_nobody_was_told(host):
    assert host.run(BAD) == 1
    doc = status.read_status(host.root, "planning-writer.json", "planning-writer")
    assert (doc["state"], doc["alert"]) == ("failed", "not_sent")
    host.run(GOOD)
    assert status.read_status(host.root, "planning-writer.json")["alert"] == "not_needed"


def test_one_failed_run_does_not_page(host):
    host.run(GOOD)
    host.run(BAD)
    host.watch()
    assert host.sent == []
    items = health.read_report(host.root, "ec2")["items"]
    assert {(i["id"], i["light"], i["code"]) for i in items} == {(i, "yellow", "failing") for i in IDS}


def test_an_incident_is_told_once_and_its_recovery_once(host):
    host.run(GOOD)
    for _ in range(5):                                  # five hours of failed runs, judged hourly
        for _ in range(12):
            host.run(BAD)
        host.watch()
    assert len(host.sent) == 2 and all("last run failed" in t for t in host.sent)
    host.run(GOOD)
    host.watch()
    assert len(host.sent) == 4 and all("recovered" in t for t in host.sent[2:])
    for _ in range(6):                                  # a new incident is new
        host.run(BAD)
    host.watch()
    assert len(host.sent) == 6


def test_a_check_made_during_a_run_is_the_same_incident(host):
    host.run(GOOD)
    for _ in range(12):
        host.run(BAD)
    job = registry.load(host.registry).get("planning-writer")
    status.start_run(host.root, job, "in-progress", host.now)
    host.watch()                                        # told as missed: the run in progress hides the failed one
    host.run(BAD)
    host.watch()
    assert len([t for t in host.sent if "planning-writer " in t]) == 1


def test_a_never_successful_job_is_red_at_once(host):
    host.run(BAD)
    host.watch()
    assert len(host.sent) == 2


def test_the_shared_health_words_count_and_name_them(host):
    """The current-state block takes count_words, and MC's job-health block words, from this one overview."""
    host.run(GOOD)
    for _ in range(12):
        host.run(BAD)
    host.watch()
    seen = health.overview(host.root, ["ec2"], host.now)
    assert health.count_words(seen["items"]) == "2 needs action"
    text = health.words(seen["items"])
    assert "Planning Studio writer (ec2): last run failed, not working for 1 h" in text
    assert "Planning Studio receipt reconciliation (ec2)" in text


def test_partner_blocks_show_a_failed_planning_job(host):
    from core import current_state
    from minimoi_portal.guild_ui import jobs_health
    host.run(GOOD)
    for _ in range(12):
        host.run(BAD)
    host.watch()
    load = lambda: registry.load(host.registry)  # noqa: E731
    seen = current_state._jobs(host.root, host.now, load)
    assert seen["counts"] == "2 needs action"
    block = jobs_health.block("owner", environ={"MINIMOI_SUPERVISION_OWNER": "owner"}, now=host.now, root=str(host.root),
                              registry_loader=load)
    assert "Planning Studio writer (ec2): last run failed" in block


def test_stagings_failure_is_told_by_productions_daily_check(tmp_path, monkeypatch):
    """Staging's own watchdog sends nothing; its report reaches production, which tells it once a day."""
    dev = Host(tmp_path, monkeypatch, "dev")
    dev.run(GOOD)
    for _ in range(12):
        dev.run(BAD)
    dev.watch()
    daily = daily_health.build(registry.load(dev.registry), dev.root, dev.now)
    sent = []
    told, _ = daily_health.notify(daily, {}, lambda t: sent.append(t) or "sent", dev.now)
    assert len(sent) == 2 and all("(dev): last run failed" in t for t in sent)
    dev.run(BAD)
    daily = daily_health.build(registry.load(dev.registry), dev.root, dev.now)
    daily_health.notify(daily, told, lambda t: sent.append(t) or "sent", dev.now)
    assert len(sent) == 2


# ---- the installed unit --------------------------------------------------------------------------------------------

def test_parity_reports_a_unit_that_runs_another_copy(tmp_path):
    manifest = tmp_path / "m.json"
    manifest.write_text(json.dumps({"format": parity.FORMAT, "commit": "c", "files": {}}))
    unit, script = tmp_path / "x.service", "/opt/minimoi/jobs-tools/scripts/jobs/planning_health.py"
    units = {str(unit): script}
    assert parity.check(manifest, units)["ok"]                                  # no writer on this host
    unit.write_text("[Service]\nExecStart=/usr/bin/python3 /opt/minimoi/operators/old/source/planning_health.py\n")
    assert parity.check(manifest, units)["mismatched"] == [str(unit)]
    unit.write_text(f"[Service]\nExecStart=/usr/bin/python3 -I -B {script}\n")
    assert parity.check(manifest, units)["ok"]
    drop = tmp_path / "x.service.d"
    drop.mkdir()
    (drop / "o.conf").write_text("[Service]\nExecStart=\nExecStart=/usr/bin/python3 /opt/old.py\n")
    assert not parity.check(manifest, units)["ok"]


@pytest.mark.parametrize("host_id,tools,jobs", [
    ("ec2", "/opt/minimoi/jobs-tools", "/opt/minimoi/jobs"),
    ("dev", "/opt/minimoi-staging/jobs-tools", "/opt/minimoi-staging/data/jobs")])
def test_the_installer_points_the_unit_at_the_shipped_script(tmp_path, host_id, tools, jobs):
    fake, calls = tmp_path / "systemctl", tmp_path / "calls"
    fake.write_text(f'#!/bin/sh\necho "$@" >> {calls}\n')
    fake.chmod(0o755)
    here = tmp_path / "tools"
    copy = tmp_path / "install.sh"
    copy.write_text((REPO / "scripts/jobs/install_host_watchdog.sh").read_text().replace(tools, str(here)))
    env = dict(os.environ, MINIMOI_ETC=str(tmp_path / "etc"), SYSTEMCTL=str(fake))
    install = lambda: subprocess.run(["/bin/sh", str(copy), host_id, "--planning-health"], env=env,  # noqa: E731
                                     capture_output=True, text=True)
    assert install().returncode == 1 and not calls.exists()                     # the tools are not there yet
    script = here / "scripts/jobs/planning_health.py"
    script.parent.mkdir(parents=True)
    script.write_text("")
    units = tmp_path / "etc/systemd/system"
    units.mkdir(parents=True, exist_ok=True)
    unit = units / "minimoi-team-repository-health.service"
    unit.write_text("old")
    for _ in range(2):
        done = install()
        assert done.returncode == 0, done.stderr
    assert (units / "minimoi-team-repository-health.service.replaced").read_text() == "old"
    assert parity.unit_runs(unit, str(script))
    assert f"MINIMOI_JOBS_HOST={host_id} MINIMOI_JOBS_ROOT={jobs}\n" in unit.read_text()
    assert "OnCalendar=*-*-* *:00/5:00" in (units / "minimoi-team-repository-health.timer").read_text()
    assert "enable --now minimoi-team-repository-health.timer" in calls.read_text()


def test_the_runner_is_python39_syntax():
    import ast
    for rel in ("scripts/jobs/planning_health.py", "scripts/operations/host_script_parity.py"):
        ast.parse((REPO / rel).read_text(), rel, feature_version=(3, 9))
