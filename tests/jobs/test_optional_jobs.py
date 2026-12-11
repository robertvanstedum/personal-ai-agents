"""Optional jobs (Robert, 29 Nov 2026): the Dropbox tier is an extra copy, S3 is the main backup. An optional job's
problems are visible as watch, never red, never escalated after 24 h, never paged."""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from core.jobs import health, judge, registry

REPO = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 11, 29, 12, 0, tzinfo=timezone.utc)


def _job(tmp_path, optional, failed=True):
    log = tmp_path / "backup_dropbox.log"
    log.write_text("start\nERROR: rclone not found\n" if failed else "ok\n")
    # The log's file time is pinned to NOW: with today's time the judge reads clock skew.
    os.utime(log, (NOW.timestamp() - 60,) * 2)
    raw = {"schema_version": 1, "jobs": [{
        "id": "backup-dropbox", "name": "Dropbox tier", "host": "ec2",
        "schedule": {"text": "weekly", "kind": "interval", "every_s": 604800},
        "expected_every_s": 604800, "missed_after_s": 1209600, "stuck_after_s": 7200, "grace_s": 86400,
        "evidence": {"kind": "mtime", "path": str(log), "fail_marker": "ERROR"},
        "active_from": "2026-11-13T15:00:00Z", "owner": "robert", "runbook": "OPERATIONS.md", "optional": optional}]}
    path = tmp_path / "jobs.json"
    path.write_text(json.dumps(raw))
    return registry.load(path).jobs[0]


def test_the_dropbox_tier_is_optional_in_the_registry():
    job = registry.load(REPO / "config" / "scheduled_jobs.json").get("backup-dropbox")
    assert job.optional is True
    others = [j.id for j in registry.load(REPO / "config" / "scheduled_jobs.json").jobs if j.optional]
    assert others == ["backup-dropbox"]                 # S3 and local backups stay fully alerting


def test_a_failed_optional_job_is_yellow_not_red(tmp_path):
    _, verdict = health.observe(_job(tmp_path, True), {}, NOW)
    assert (verdict.state, verdict.code) == ("yellow", "optional_failed")


def test_the_same_failure_is_red_when_not_optional(tmp_path):
    _, verdict = health.observe(_job(tmp_path, False), {}, NOW)
    assert verdict.state == "red"


def test_a_healthy_optional_job_is_unchanged(tmp_path):
    _, verdict = health.observe(_job(tmp_path, True, failed=False), {}, NOW)
    assert verdict.state == "green"


@pytest.mark.parametrize("light,code", [("yellow", "optional_failed"), ("red", "failed"), ("yellow", "late")])
def test_an_optional_item_never_needs_action_even_after_days(light, code):
    item = {"light": light, "code": code, "optional": True, "off_for_s": 30 * 86400}
    assert health.severity(item) == health.WATCH


def test_a_non_optional_yellow_still_escalates_after_a_day():
    assert health.severity({"light": "yellow", "code": "late", "off_for_s": 2 * 86400}) == health.NEEDS_ACTION


def test_optional_must_be_a_boolean(tmp_path):
    job = _job(tmp_path, True)
    raw = json.loads((tmp_path / "jobs.json").read_text())
    raw["jobs"][0]["optional"] = "yes"
    (tmp_path / "jobs.json").write_text(json.dumps(raw))
    with pytest.raises(registry.RegistryError):
        registry.load(tmp_path / "jobs.json")
    assert job.optional


def test_the_host_report_marks_the_item_optional_and_never_red(tmp_path):
    job = _job(tmp_path, True)
    reg = registry.Registry((job,))
    report = health.host_report(reg, "ec2", {}, NOW)
    item = next(i for i in report["items"] if i["id"] == "backup-dropbox")
    assert item["optional"] is True and item["light"] == "yellow" and item["code"] == "optional_failed"
    assert health.severity(item) == health.WATCH
    assert "optional_failed" in health.HOW
