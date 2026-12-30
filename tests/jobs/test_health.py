"""FF-19 (#537): health on every host. The registry's new fields, the evidence kinds, severity and durations, the
watchdog's health report and alert switch, the daily check for MC, the host installer, and MC's direct health path.
Synthetic files in temp folders; the clock is injected; nothing reaches a network."""
from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from core.jobs import alert, health, registry, status

REPO = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 11, 14, 15, 0, tzinfo=timezone.utc)
H, D = timedelta(hours=1), timedelta(days=1)


def load(name, rel):
    spec = importlib.util.spec_from_file_location(name, REPO / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


wd = load("watchdog_h", "scripts/jobs/watchdog.py")
dh = load("daily_health_h", "scripts/jobs/daily_health.py")


def job(**kw):
    row = {"id": "j", "name": "Job J", "host": "ec2",
           "schedule": {"text": "daily", "kind": "daily", "at": "04:00", "tz": "UTC"},
           "expected_every_s": 86400, "missed_after_s": 180000, "stuck_after_s": 3600, "status_file": "j.json",
           "owner": "robert", "runbook": "x"}
    row.update(kw)
    return row


def reg(*rows):
    return registry.parse({"schema_version": 1, "jobs": list(rows)})


def put(root, j, *, state="ok", finished=NOW - 2 * H, success="auto"):
    started = finished - timedelta(minutes=1)
    suc = (finished if state in ("ok", "warn") else None) if success == "auto" else success
    status.write_status(root, j.status_file, status.build(
        job_id=j.id, host=j.host, run_id="r1", state=state, started_at=started,
        finished_at=None if state == "running" else finished, exit_code=None if state == "running" else 0,
        summary="x", last_success_at=suc))


# ---- registry ------------------------------------------------------------------------------------------------------

def test_shipped_list_covers_every_host_and_marks_rooms_archive_retired():
    r = registry.load()
    assert set(r.hosts()) >= {"mac", "ec2", "dev"}
    archive = r.get("rooms-archive")
    assert archive.retired and archive not in r.for_host("mac")
    assert r.get("mc-github-awareness").status_root == "mc-observations"
    assert {"jobs-watchdog-ec2", "jobs-watchdog-dev", "jobs-daily-health"} <= {j.id for j in r.jobs}


@pytest.mark.parametrize("evidence", [{"kind": "smoke"}, {"kind": "mtime"}, {"kind": "mtime", "path": "rel/x"},
                                      {"kind": "mtime", "path": "/a/../b"}, {"kind": "none"},
                                      {"kind": "mtime", "path": "/x", "fail_marker": "a\nb"}])
def test_bad_evidence_is_refused(evidence):
    with pytest.raises(registry.RegistryError):
        reg(job(evidence=evidence, status_file=None))


def test_status_file_optional_only_without_status_evidence():
    assert reg(job(status_file=None, evidence={"kind": "none", "why": "w"})).jobs[0].status_file is None
    with pytest.raises(registry.RegistryError):
        reg(job(status_file=None))
    with pytest.raises(registry.RegistryError):
        reg(job(retired="yes"))
    with pytest.raises(registry.RegistryError):
        reg(job(status_root="Bad Root"))


# ---- evidence and severity -----------------------------------------------------------------------------------------

def test_mtime_evidence_on_time_late_and_failed(tmp_path):
    log = tmp_path / "x.log"
    log.write_text("started\nall good\n")
    os.utime(log, ((NOW - 2 * H).timestamp(),) * 2)
    j = reg(job(status_file=None, evidence={"kind": "mtime", "path": str(log), "fail_marker": "ERROR"})).jobs[0]
    assert health.observe(j, {}, NOW)[1].code == "ok"
    os.utime(log, ((NOW - 3 * D).timestamp(),) * 2)
    assert health.observe(j, {}, NOW)[1].code == "missed"
    log.write_text("ERROR: repo not found\nRun: git clone\n")
    os.utime(log, ((NOW - 2 * H).timestamp(),) * 2)
    assert health.observe(j, {}, NOW)[1].code == "failed"
    missing = reg(job(status_file=None, active_from="2026-11-10T00:00:00Z",
                      evidence={"kind": "mtime", "path": str(tmp_path / "nope")})).jobs[0]
    assert health.observe(missing, {}, NOW)[1].code == "never_ran"


def test_none_evidence_is_not_tracked_never_healthy():
    j = reg(job(status_file=None, evidence={"kind": "none", "why": "w"})).jobs[0]
    v = health.observe(j, {}, NOW)[1]
    assert (v.state, v.code) == ("unknown", "not_tracked")


def test_status_root_maps_to_another_folder(tmp_path):
    j = reg(job(status_root="mc-observations")).jobs[0]
    put(tmp_path / "obs", j)
    assert health.observe(j, {"jobs": str(tmp_path / "jobs")}, NOW)[1].code == "not_due"       # not mapped: unknown
    assert health.observe(j, {"mc-observations": str(tmp_path / "obs")}, NOW)[1].code == "ok"


def test_severity_and_duration_words():
    assert health.severity({"code": "failed", "light": "red"}) == health.NEEDS_ACTION
    assert health.severity({"code": "late", "light": "yellow"}) == health.WATCH
    assert health.severity({"code": "report_stale", "light": "unknown"}) == health.WATCH
    assert health.severity({"code": "not_due", "light": "unknown"}) == health.FINE
    assert health.duration(2 * 86400 + 5) == "2 days" and health.duration(86400) == "24 h"
    assert health.duration(5 * 3600) == "5 h" and health.duration(30) == "1 min" and health.duration(None) == ""


def test_a_failing_job_is_off_since_its_last_success(tmp_path):
    """"failing 2 days", not just "failed"."""
    j = reg(job(missed_after_s=86400 * 5)).jobs[0]
    status.write_status(tmp_path, j.status_file, status.build(
        job_id="j", host="ec2", run_id="r2", state="failed", started_at=NOW - H, finished_at=NOW - H, exit_code=1,
        summary="x", last_success_at=NOW - 2 * D - H))
    report = health.host_report(reg(job(missed_after_s=86400 * 5)), "ec2", {"jobs": str(tmp_path)}, NOW)
    items = health.daily_items({"ec2": report}, NOW)
    assert items[0]["severity"] == health.NEEDS_ACTION and items[0]["off_for"] == "2 days"
    assert "not working for 2 days" in health.line(items[0])


def test_a_warning_carries_its_start_forward(tmp_path):
    r = reg(job())
    j = r.jobs[0]
    put(tmp_path, j, state="warn")
    first = health.host_report(r, "ec2", {"jobs": str(tmp_path)}, NOW)
    later = health.host_report(r, "ec2", {"jobs": str(tmp_path)}, NOW + 5 * H, previous=first)
    assert later["items"][0]["off_since"] == status.iso(NOW)
    assert health.daily_items({"ec2": later}, NOW + 5 * H)[0]["off_for"] == "5 h"


def test_missing_or_stale_host_reports_are_items_not_silence(tmp_path):
    r = reg(job())
    report = health.host_report(r, "ec2", {"jobs": str(tmp_path)}, NOW - 2 * D)
    items = health.daily_items({"ec2": report}, NOW, expected_hosts=("dev",))
    codes = {(i["host"], i["code"]) for i in items}
    assert ("ec2", "report_stale") in codes and ("dev", "report_missing") in codes


def test_words_all_green_is_one_line():
    assert health.words([], hosts=["ec2"]) == "All watched jobs are green on ec2."


# ---- watchdog ------------------------------------------------------------------------------------------------------

def registry_file(tmp_path, *rows):
    p = tmp_path / "reg.json"
    p.write_text(json.dumps({"schema_version": 1, "jobs": list(rows)}))
    return p


def test_ec2_watchdog_writes_health_for_mc_and_sends_nothing_with_alerts_off(tmp_path):
    jobs, obs = tmp_path / "jobs", tmp_path / "obs"
    gh = job(id="mc-github-awareness", status_file="mc-github-awareness.json", status_root="mc-observations")
    bad = job(id="broken", status_file="broken.json")
    path = registry_file(tmp_path, gh, bad)
    r = registry.load(path)
    put(obs / "jobs", r.get("mc-github-awareness"))
    put(jobs, r.get("broken"), state="failed", success=NOW - 3 * D)
    sent = []
    code = wd.run(jobs_root=jobs, host="ec2", registry_path=path, sender=lambda t: sent.append(t) or "sent",
                  now=lambda: NOW, out=io.StringIO(), err=io.StringIO(),
                  roots=wd.roots_from_env(jobs, {"MINIMOI_JOBS_ROOT_MC_OBSERVATIONS": str(obs / "jobs")}),
                  alerts=False, health_dir=obs / "health")
    assert code == 0 and sent == []
    own = status.read_status(jobs, "jobs-watchdog-ec2.json", "jobs-watchdog-ec2")
    assert own["results"] == {"mc-github-awareness": "ok", "broken": "failed"}
    shared = obs / "health" / "health-ec2.json"
    assert oct(shared.stat().st_mode & 0o777) == "0o644"
    report = health.read_report(obs / "health", "ec2")
    assert report["alerts"] == "off" and {i["id"]: i["code"] for i in report["items"]} == own["results"]
    assert (jobs / "health-ec2.json").is_file()


def test_ec2_watchdog_with_more_jobs_than_a_status_file_holds_still_writes_its_final_status(tmp_path):
    """Production's first run (13 Nov): 24 jobs judged, the contract holds 20 result parts, the final write raised
    StatusError and the watchdog's file stayed "running". Problems stay by name; the rest become counts."""
    jobs = tmp_path / "jobs"
    rows = [job(id=f"fine-{n}", status_file=f"fine-{n}.json") for n in range(20)]
    rows += [job(id="broken", status_file="broken.json"), job(id="silent", status_file="silent.json")]
    rows += [job(id=f"untracked-{n}", evidence={"kind": "none", "why": "x"}, status_file=None) for n in range(3)]
    path = registry_file(tmp_path, *rows)
    r = registry.load(path)
    for n in range(20):
        put(jobs, r.get(f"fine-{n}"))
    put(jobs, r.get("broken"), state="failed", success=NOW - 3 * D)
    err = io.StringIO()
    code = wd.run(jobs_root=jobs, host="ec2", registry_path=path, sender=lambda t: "sent", now=lambda: NOW,
                  out=io.StringIO(), err=err, alerts=False)
    assert code == 0 and err.getvalue() == ""
    own = status.read_status(jobs, "jobs-watchdog-ec2.json", "jobs-watchdog-ec2")
    assert own["state"] == "ok" and own["summary"] == "25 jobs checked"
    assert own["results"]["broken"] == "failed" and own["results"]["jobs-ok"] == "20"
    assert own["results"]["jobs-quiet"] == "4"                         # three not tracked, one not yet due
    assert not any(k.startswith("fine-") for k in own["results"])
    assert len(health.read_report(jobs, "ec2")["items"]) == 25        # the full list stays in the report


def test_fit_results_keeps_every_code_that_fits_and_counts_problems_that_do_not():
    few = {"a": "ok", "b": "failed"}
    assert wd.fit_results(few, 19) == few
    many = {f"p{n}": "missed" for n in range(25)}
    fitted = wd.fit_results(many, 19)
    assert len(fitted) == 19 and fitted["jobs-more"] == "9" and fitted["jobs-ok"] == "0"
    status.build(job_id="x", host="ec2", run_id="r", state="ok", started_at=NOW, finished_at=NOW,
                 results={**fitted, "health-push": "ok"})                # the contract accepts it


def test_the_one_time_production_refresh_is_on_the_list_but_never_judged():
    """#537 first run: vault-production-refresh read "missed". It was the by-hand seed (19 Oct); vault-sync and
    vault-apply carry the records now, and refresh refuses once vault-apply serves."""
    r = registry.load()
    assert r.get("vault-production-refresh").retired
    assert "vault-production-refresh" not in {j.id for j in r.for_host("ec2")}
    assert {"vault-apply"} <= {j.id for j in r.for_host("ec2")} and "vault-sync" in {j.id for j in r.for_host("mac")}


def test_watchdog_id_per_host():
    assert wd.watchdog_id("mac") == "jobs-watchdog" and wd.watchdog_id("dev") == "jobs-watchdog-dev"


# ---- daily check ---------------------------------------------------------------------------------------------------

def daily_setup(tmp_path, state="failed"):
    jobs, folder = tmp_path / "jobs", tmp_path / "health"
    path = registry_file(tmp_path, job(id="broken", status_file="broken.json"),
                         job(id="dev-thing", host="dev", status_file="dev-thing.json"))
    r = registry.load(path)
    put(jobs, r.get("broken"), state=state, success=NOW - 2 * D)
    report = health.host_report(r, "ec2", {"jobs": str(jobs)}, NOW)
    report["alerts"] = "off"
    health.publish(folder, "health-ec2.json", report)
    return jobs, folder, path


def run_daily(jobs, folder, path, sender, now=NOW, **kw):
    out = io.StringIO()
    code = dh.run(jobs_root=jobs, health_dir=folder, registry_path=path, sender=sender, now=lambda: now,
                  out=out, err=io.StringIO(), **kw)
    return code, out.getvalue()


def test_daily_check_reports_every_non_green_item_and_tells_telegram_once(tmp_path):
    jobs, folder, path = daily_setup(tmp_path)
    sent = []
    code, text = run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent")
    assert code == 0 and len(sent) == 1 and "needs action" in sent[0] and "2 days" in sent[0]
    daily = json.loads((folder / "health-daily.json").read_text())
    assert daily["not_reporting"] == ["dev"] and daily["items"][0]["severity"] == "needs action"
    assert "Not reporting here: dev" in text
    run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent", now=NOW + H)
    assert len(sent) == 1                                                       # the same condition: not again
    own = status.read_status(jobs, "jobs-daily-health.json", "jobs-daily-health")
    assert own["results"]["needs_action"] == "1"


def test_only_needs_action_reaches_telegram(tmp_path):
    jobs, folder, path = daily_setup(tmp_path, state="warn")
    r = registry.load(path)
    put(jobs, r.get("broken"), state="warn", finished=NOW - H, success=NOW - H)    # a fresh warning, not a day-old one
    _republish(folder, r, jobs, NOW)
    sent = []
    code, text = run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent")
    assert code == 0 and sent == [] and "[watch]" in text


def test_an_unsent_message_is_retried_and_the_run_warns(tmp_path):
    jobs, folder, path = daily_setup(tmp_path)
    code, _ = run_daily(jobs, folder, path, lambda t: "not_sent")
    assert code == 1
    sent = []
    run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent", now=NOW + H)
    assert len(sent) == 1


def test_a_host_that_alerts_itself_is_not_told_twice(tmp_path):
    # WS3 C0.1: only a recorded send by this host's watchdog counts as "already told" (not alerts: on alone)
    jobs, folder, path = daily_setup(tmp_path)
    doc = json.loads((folder / "health-ec2.json").read_text())
    doc["alerts"] = "on"
    (folder / "health-ec2.json").write_text(json.dumps(doc))
    status.write_json_atomic(jobs, "watchdog-state.json",
                             {"schema_version": 1, "jobs": {"broken": {"condition": "failed", "key": "r1"}}})
    sent = []
    run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent")
    assert sent == []


def test_dev_runs_without_telegram(tmp_path):
    jobs, folder, path = daily_setup(tmp_path)
    sent = []
    code, _ = run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent", notify_on=False, host="dev")
    assert code == 0 and sent == [] and status.read_status(jobs, "jobs-daily-health-dev.json", "jobs-daily-health-dev")


def test_alert_reads_the_token_from_ssm_when_named():
    posted = []
    result = alert.send("hi", env={"MINIMOI_TELEGRAM_SSM_PARAM": "/p", "TELEGRAM_CHAT_ID": "1"},
                        keychain=lambda a: None, ssm=lambda name: "tok" if name == "/p" else None,
                        post=lambda url, payload, t: posted.append(url) or 200)
    assert result == "sent" and posted and "tok" in posted[0]
    assert alert.send("hi", env={"TELEGRAM_CHAT_ID": "1"}, keychain=lambda a: None, ssm=lambda n: "tok") == "not_sent"


# ---- host installer ------------------------------------------------------------------------------------------------

def test_dev_installer_copies_the_tools_and_writes_two_timers(tmp_path):
    calls = tmp_path / "calls"
    fake = tmp_path / "systemctl"
    fake.write_text(f"#!/bin/sh\necho \"$@\" >> {calls}\n")
    fake.chmod(0o755)
    env = dict(os.environ, MINIMOI_ETC=str(tmp_path / "etc"), SYSTEMCTL=str(fake))
    script = (REPO / "scripts/jobs/install_host_watchdog.sh").read_text().replace(
        "tools=/opt/minimoi-staging/jobs-tools", f"tools={tmp_path / 'tools'}")
    copy = tmp_path / "install.sh"
    copy.write_text(script)
    done = subprocess.run(["/bin/sh", str(copy), "dev", "--from", str(REPO)], env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    units = tmp_path / "etc/systemd/system"
    assert "OnCalendar=*-*-* 09:10:00 America/Chicago" in (units / "minimoi-jobs-daily-health.timer").read_text()
    assert "dev watch" in (units / "minimoi-jobs-watchdog.service").read_text()
    assert (tmp_path / "tools/core/jobs/health.py").is_file() and (tmp_path / "tools/config/scheduled_jobs.json").is_file()
    assert "enable --now minimoi-jobs-watchdog.timer minimoi-jobs-daily-health.timer" in calls.read_text()


def test_ec2_installer_needs_the_shipped_tools(tmp_path):
    env = dict(os.environ, MINIMOI_ETC=str(tmp_path / "etc"))
    done = subprocess.run(["/bin/sh", str(REPO / "scripts/jobs/install_host_watchdog.sh"), "ec2"], env=env,
                          capture_output=True, text=True)
    assert done.returncode == 1 and "the deploy ships it" in done.stderr


def test_the_deploy_ships_every_tool_the_installer_copies():
    shipped = {e["repo"] for e in json.loads((REPO / "config/host_scripts.json").read_text())["entries"]
               if e["host"].startswith("/opt/minimoi/jobs-tools/") and e.get("ship")}
    text = (REPO / "scripts/jobs/install_host_watchdog.sh").read_text()
    listed = set(text.split('FILES="', 1)[1].split('"', 1)[0].split())
    assert listed <= shipped and "scripts/jobs/install_host_watchdog.sh" in shipped


def test_parity_install_cron_installs_jobs_health_when_shipped(tmp_path):
    parity = load("parity_h", "scripts/operations/host_script_parity.py")
    assert parity.install_jobs_health(str(tmp_path / "missing.sh")) == "not_shipped"
    ok = tmp_path / "ok.sh"
    ok.write_text("exit 0\n")
    assert parity.install_jobs_health(str(ok)) == "installed"


def test_tools_are_python39_syntax():
    """The hosts run Amazon Linux's python3 (3.9): no newer syntax in what the deploy ships."""
    import ast
    for rel in ("core/jobs/alert.py", "core/jobs/health.py", "core/jobs/judge.py", "core/jobs/registry.py",
                "core/jobs/schedule.py", "core/jobs/status.py", "scripts/jobs/watchdog.py", "scripts/jobs/daily_health.py"):
        ast.parse((REPO / rel).read_text(), rel, feature_version=(3, 9))


# ---- MC's direct health path ---------------------------------------------------------------------------------------

def mc_block(tmp_path, environ, principal="robert"):
    from minimoi_portal.guild_ui import jobs_health
    return jobs_health.block(principal, environ=environ, now=NOW, root=str(tmp_path / "health"),
                             registry_loader=lambda: registry.load(tmp_path / "reg.json"))


def test_mc_block_problems_first_with_durations(tmp_path):
    jobs, folder, path = daily_setup(tmp_path)
    text = mc_block(tmp_path, {"MINIMOI_SUPERVISION_OWNER": "robert"})
    assert text.startswith("[MiniMoi job health") and "[needs action] Job J (ec2)" in text
    assert "not working for 2 days" in text and "No report here from: dev" in text and len(text) <= 2400


def test_mc_block_owner_only_and_switchable(tmp_path):
    daily_setup(tmp_path)
    assert mc_block(tmp_path, {"MINIMOI_SUPERVISION_OWNER": "robert"}, principal="guest") == ""
    assert mc_block(tmp_path, {}) == ""
    assert mc_block(tmp_path, {"MINIMOI_SUPERVISION_OWNER": "robert", "MINIMOI_MC_JOBS_HEALTH": "0"}) == ""


def test_mc_block_never_fails_the_turn(tmp_path):
    from minimoi_portal.guild_ui import jobs_health

    def broken():
        raise RuntimeError("x")
    text = jobs_health.block("robert", environ={"MINIMOI_SUPERVISION_OWNER": "robert"}, registry_loader=broken)
    assert "unverified" in text


def test_mc_turn_context_carries_the_block():
    src = (REPO / "minimoi_portal/guild_ui/api.py").read_text()
    assert "jobs_health.block(principal, environ=feature_environ(), daily_note=not trim or asks_status," in src
    assert "owner_text=owner_text)" in src


@pytest.mark.parametrize("question", ["Check staging-backup", "How are the backups?"])
def test_mc_requested_backup_includes_success(tmp_path, question):
    from minimoi_portal.guild_ui import jobs_health
    r = reg(job(id="staging-backup", name="Dev backup", host="dev"))
    put(tmp_path / "jobs", r.get("staging-backup"))
    report = health.host_report(r, "dev", {"jobs": tmp_path / "jobs"}, NOW)
    status.write_json_atomic(tmp_path / "health", "health-dev.json", report)
    text = jobs_health.block("robert", environ={"MINIMOI_SUPERVISION_OWNER": "robert"}, now=NOW,
                            root=tmp_path / "health", registry_loader=lambda: r, owner_text=question)
    assert "staging-backup (dev): reported result ok" in text
    assert "last success 2026-11-14T13:00:00Z" in text


def test_mc_requested_job_does_not_claim_stale_or_missing_success(tmp_path):
    from minimoi_portal.guild_ui import jobs_health
    r = reg(job(id="staging-backup", host="dev"))
    put(tmp_path / "jobs", r.get("staging-backup"))
    report = health.host_report(r, "dev", {"jobs": tmp_path / "jobs"}, NOW)
    details = jobs_health._requested_details("staging-backup", r, {"dev": report}, NOW + 4 * H)
    assert "stale report; last recorded result ok" in details[0]
    assert "unverified" in jobs_health._requested_details("staging-backup", r, {}, NOW)[0]
    assert jobs_health._requested_details("unrelated question", r, {"dev": report}, NOW) == []


# ---- across hosts: push, pull, silence (FF-19 follow-up) -----------------------------------------------------------

pull_mod = load("pull_health_h", "scripts/jobs/pull_health.py")


class FakeDest:
    puts = []

    def __init__(self, url):
        self.url = url

    def put(self, local, key, replace=False):
        FakeDest.puts.append((self.url, key, replace, json.loads(Path(local).read_text())["host"]))


def test_push_uses_the_pinned_vault_principal_when_present(tmp_path):
    FakeDest.puts = []
    report = tmp_path / "health-mac.json"
    report.write_text(json.dumps({"host": "mac"}))
    assert health.push(report, "s3://minimoi-backups/vault", "mac", dest_factory=FakeDest) == "ok"
    assert FakeDest.puts == [("s3://minimoi-backups/vault", "health/mac/health-mac.json", True, "mac")]

    class Broken(FakeDest):
        def put(self, *a, **k):
            raise RuntimeError("denied")
    assert health.push(report, "s3://b/v", "mac", dest_factory=Broken) == "failed"
    assert health.push(report, "http://elsewhere", "mac", dest_factory=FakeDest) == "failed"


def test_push_on_a_linux_host_uses_the_cli_with_sse(tmp_path):
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0)
    report = tmp_path / "health-dev.json"
    report.write_text("{}")
    # core.memory_backup is importable in this checkout, so hide it to take the Linux hosts' CLI path:
    import builtins
    real = builtins.__import__

    def no_backup(name, *a, **k):
        if name == "core.memory_backup":
            raise ImportError(name)
        return real(name, *a, **k)
    builtins.__import__ = no_backup
    try:
        calls.clear()
        assert health.push(report, "s3://minimoi-backups/vault", "dev", run=run) == "ok"
    finally:
        builtins.__import__ = real
    assert calls[0][:3] == ["aws", "s3", "cp"] and "s3://minimoi-backups/vault/health/dev/health-dev.json" in calls[0]
    assert "--sse" in calls[0] and "AES256" in calls[0]


def test_watchdog_push_failure_warns_but_still_reports(tmp_path):
    jobs = tmp_path / "jobs"
    path = registry_file(tmp_path, job(id="a", host="dev", status_file="a.json"))
    put(jobs, registry.load(path).get("a"))
    original = health.push
    health.push = lambda *a, **k: "failed"
    try:
        code = wd.run(jobs_root=jobs, host="dev", registry_path=path, sender=lambda t: "sent", now=lambda: NOW,
                      out=io.StringIO(), err=io.StringIO(), alerts=False, push_dest="s3://b/v")
    finally:
        health.push = original
    own = status.read_status(jobs, "jobs-watchdog-dev.json", "jobs-watchdog-dev")
    assert code == 1 and own["state"] == "warn" and own["results"]["health-push"] == "failed"
    assert own["summary"] == "1 jobs checked, report not sent to production"
    assert (jobs / "health-dev.json").is_file()


def report_for(host, checked):
    return {"schema_version": 1, "host": host, "checked_at": status.iso(checked), "worst": "green",
            "counts": {}, "items": []}


def test_pull_places_valid_reports_and_refuses_the_rest(tmp_path):
    folder = tmp_path / "health"
    remote = {"health/mac/health-mac.json": report_for("mac", NOW - H),
              "health/dev/health-dev.json": report_for("ec2", NOW)}           # claims another host: refused

    def fetch(key, local):
        if key not in remote:
            return False
        Path(local).write_text(json.dumps(remote[key]))
        return True
    path = registry_file(tmp_path, job(id="m", host="mac", status_file="m.json"), job(id="d", host="dev", status_file="d.json"),
                         job(id="e", status_file="e.json"), job(id="g", host="github", status_file=None,
                                                                evidence={"kind": "none", "why": "w"}))
    out = pull_mod.run(dest="s3://b/v", health_dir=folder, this_host="ec2", registry_path=path, now=NOW, fetch=fetch)
    assert out == {"mac": "ok", "dev": "invalid"}
    assert health.read_report(folder, "mac")["checked_at"] == status.iso(NOW - H)
    remote["health/mac/health-mac.json"] = report_for("mac", NOW + D)                                  # from the future
    assert health.pull("s3://b/v", "mac", folder, NOW, fetch=fetch) == "invalid"
    assert health.pull("s3://b/v", "nope", folder, NOW, fetch=fetch) == "missing"
    assert health.read_report(folder, "mac")["checked_at"] == status.iso(NOW - H)                      # the old copy stays


def test_a_silent_host_reads_no_report_for_n_hours_and_turns_needs_action_after_three_days():
    mac = report_for("mac", NOW - 40 * H)
    dev = report_for("dev", NOW - 5 * H)
    items = {i["host"]: i for i in health.daily_items({"mac": mac, "dev": dev, "ec2": report_for("ec2", NOW)}, NOW)}
    assert items["mac"]["code"] == "report_stale" and items["mac"]["severity"] == "watch"
    assert health.line(items["mac"]) == "[watch] Watchdog report from mac (mac): no new watchdog report, for 40 h"
    assert items["dev"]["severity"] == "watch" and "ec2" not in items          # hourly hosts: stale after 3 h
    gone = health.daily_items({"mac": report_for("mac", NOW - 4 * D)}, NOW)[0]
    assert gone["severity"] == "needs action" and gone["off_for"] == "4 days"
    assert health.daily_items({"mac": report_for("mac", NOW - 20 * H)}, NOW) == []                     # daily Mac: fine


def test_mc_sees_the_macs_pulled_report(tmp_path):
    folder = tmp_path / "health"
    health.publish(folder, "health-mac.json", {**report_for("mac", NOW - 2 * H), "items": [
        {"id": "private-repo-sync", "name": "Private repo sync", "host": "mac", "light": "red", "code": "failed",
         "off_since": status.iso(NOW - 3 * D)}]})
    registry_file(tmp_path, job(id="m", host="mac", status_file="m.json"))
    text = mc_block(tmp_path, {"MINIMOI_SUPERVISION_OWNER": "robert"})
    assert "[needs action] Private repo sync (mac): last run failed, not working for 3 days" in text


def test_the_mac_runtime_pushes_its_report():
    src = (REPO / "scripts/vault/runtime_install.py").read_text()
    assert "'MINIMOI_JOBS_HEALTH_PUSH': cfg['backup_dest']" in src


# ---- WS3 Wave 0a (28 Nov 2026): yellow escalates, open problems repeat daily, recoveries are told ---------------------

def test_yellow_for_more_than_a_day_needs_action():
    base = {"id": "x", "name": "X", "host": "ec2", "light": "yellow", "code": "warn"}
    assert health.severity({**base, "off_for_s": 23 * 3600}) == health.WATCH
    assert health.severity({**base, "off_for_s": 25 * 3600}) == health.NEEDS_ACTION
    assert health.severity({**base, "code": "late", "off_for_s": 25 * 3600}) == health.NEEDS_ACTION
    stale = {**base, "light": "unknown", "code": "report_stale"}
    assert health.severity({**stale, "off_for_s": 25 * 3600}) == health.WATCH       # the 72 h host rule decides
    assert health.severity({**stale, "off_for_s": 73 * 3600}) == health.NEEDS_ACTION


def test_a_long_warning_reaches_telegram_through_the_daily_check(tmp_path):
    jobs, folder, path = tmp_path / "jobs", tmp_path / "health", None
    path = registry_file(tmp_path, job(id="export", status_file="export.json"))
    r = registry.load(path)
    put(jobs, r.get("export"), state="warn", finished=NOW - H, success=NOW - H)
    first = health.host_report(r, "ec2", {"jobs": str(jobs)}, NOW - 30 * H)      # yellow since 30 h ago
    report = health.host_report(r, "ec2", {"jobs": str(jobs)}, NOW, previous=first)
    report["alerts"] = "off"
    health.publish(folder, "health-ec2.json", report)
    sent = []
    run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent")
    assert len(sent) == 1 and "needs action" in sent[0] and "30 h" in sent[0]


def test_an_open_problem_is_repeated_once_a_chicago_day(tmp_path):
    jobs, folder, path = daily_setup(tmp_path)
    sent = []
    run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent")
    run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent", now=NOW + 2 * H)      # same day: quiet
    assert len(sent) == 1
    run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent", now=NOW + D)          # next day: repeated
    assert len(sent) == 2 and sent[1].startswith("minimoi health, still needs action")


def _republish(folder, r, jobs, now, alerts="off"):
    report = health.host_report(r, "ec2", {"jobs": str(jobs)}, now)
    report["alerts"] = alerts
    health.publish(folder, "health-ec2.json", report)


def test_a_recovery_is_told_once_when_the_host_is_seen_fresh(tmp_path):
    jobs, folder, path = daily_setup(tmp_path)
    r = registry.load(path)
    sent = []
    run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent")
    put(jobs, r.get("broken"), state="ok", finished=NOW + H, success=NOW + H)
    _republish(folder, r, jobs, NOW + 2 * H)
    run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent", now=NOW + 2 * H)
    assert len(sent) == 2 and "recovered: broken (ec2)" in sent[1]
    run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent", now=NOW + 3 * H)
    assert len(sent) == 2                                                                    # once only


def test_a_silent_host_is_never_called_recovered(tmp_path):
    """Codex review finding 1: an observation that cannot be made must not close a problem."""
    jobs, folder, path = daily_setup(tmp_path)
    sent = []
    run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent")
    (folder / "health-ec2.json").unlink()                                                   # the report goes missing
    run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent", now=NOW + 2 * H)
    assert not any("recovered" in t for t in sent)
    state = json.loads((jobs / "health-daily-state.json").read_text())
    assert "broken" in state["told"]                                                        # carried, not forgotten


def test_a_stale_report_saying_alerts_on_does_not_silence_the_daily_check(tmp_path):
    jobs, folder, path = daily_setup(tmp_path)
    doc = json.loads((folder / "health-ec2.json").read_text())
    doc["alerts"] = "on"
    (folder / "health-ec2.json").write_text(json.dumps(doc))
    sent = []
    run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent", now=NOW + 5 * H)      # report 5 h old: stale
    assert len(sent) == 1


def test_a_red_the_hourly_watchdog_recorded_sending_is_repeated_from_the_next_day(tmp_path):
    jobs, folder, path = daily_setup(tmp_path)
    r = registry.load(path)
    _republish(folder, r, jobs, NOW, alerts="on")
    status.write_json_atomic(jobs, "watchdog-state.json",
                             {"schema_version": 1, "jobs": {"broken": {"condition": "failed", "key": "r1"}}})
    sent = []
    run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent")
    assert sent == []                                                                       # its watchdog sent it
    _republish(folder, r, jobs, NOW + D, alerts="on")
    run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent", now=NOW + D)
    assert len(sent) == 1 and "still needs action" in sent[0]


def test_a_told_key_from_before_wave0a_is_forgotten_quietly(tmp_path):
    jobs, folder, path = daily_setup(tmp_path, state="ok")
    r = registry.load(path)
    put(jobs, r.get("broken"), state="ok", finished=NOW - H, success=NOW - H)
    _republish(folder, r, jobs, NOW)
    (jobs / "health-daily-state.json").write_text(json.dumps({"schema_version": 1, "told": {"gone": "failed|x"}}))
    sent = []
    run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent")
    assert sent == []


def test_ec2_hourly_watchdog_alerts_on_and_dev_stays_off():
    text = (REPO / "scripts/jobs/host_watchdog.sh").read_text()
    assert 'MINIMOI_JOBS_ALERT="${MINIMOI_JOBS_ALERT_EC2:-on}"' in text
    assert "export MINIMOI_JOBS_ALERT=off" in text                                          # the dev branch


def test_alerts_on_without_a_recorded_send_is_not_proof_of_delivery(tmp_path):
    """Codex acceptance review: ``alerts: on`` alone proves no delivery."""
    jobs, folder, path = daily_setup(tmp_path)
    r = registry.load(path)
    _republish(folder, r, jobs, NOW, alerts="on")                  # switch on, but no watchdog-state record
    sent = []
    run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent")
    assert len(sent) == 1 and "needs action" in sent[0]


def test_a_downgrade_is_improved_not_recovered(tmp_path):
    jobs, folder, path = daily_setup(tmp_path)
    r = registry.load(path)
    sent = []
    run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent")
    put(jobs, r.get("broken"), state="warn", finished=NOW + H, success=NOW + H)    # red -> fresh yellow
    _republish(folder, r, jobs, NOW + 2 * H)
    run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent", now=NOW + 2 * H)
    assert len(sent) == 2 and "improved" in sent[1] and "recovered" not in sent[1]


def _told_then_publish(tmp_path, mutate, now_offset=2):
    """A told red for job 'broken', then a report rewritten by ``mutate(doc)``; returns (sent, told)."""
    jobs, folder, path = daily_setup(tmp_path)
    sent = []
    run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent")
    doc = json.loads((folder / "health-ec2.json").read_text())
    doc["checked_at"] = status.iso(NOW + now_offset * H)
    mutate(doc)
    (folder / "health-ec2.json").write_text(json.dumps(doc))
    run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent", now=NOW + now_offset * H)
    return sent, json.loads((jobs / "health-daily-state.json").read_text())["told"]


def test_a_job_absent_from_a_fresh_report_stays_open(tmp_path):
    """Codex Wave 0a review P1: absence is lost observation, not recovery."""
    def drop(doc):
        doc["items"] = [i for i in doc["items"] if i["id"] != "broken"]
    sent, told = _told_then_publish(tmp_path, drop)
    assert len(sent) == 1 and "broken" in told


def test_a_job_turned_not_tracked_stays_open(tmp_path):
    def untrack(doc):
        for i in doc["items"]:
            if i["id"] == "broken":
                i.update(light="unknown", code="not_tracked")
    sent, told = _told_then_publish(tmp_path, untrack)
    assert len(sent) == 1 and "broken" in told


def test_a_skewed_job_is_neither_improved_nor_recovered(tmp_path):
    def skew(doc):
        for i in doc["items"]:
            if i["id"] == "broken":
                i.update(light="unknown", code="skew")
    sent, told = _told_then_publish(tmp_path, skew)
    assert len(sent) == 1 and "broken" in told


def test_a_future_dated_report_is_not_fresh_and_cannot_recover(tmp_path):
    """Codex Wave 0a review P2: a report dated beyond the skew tolerance is not evidence."""
    def future_green(doc):
        doc["checked_at"] = status.iso(NOW + 10 * D)
        for i in doc["items"]:
            if i["id"] == "broken":
                i.update(light="green", code="ok")
    sent, told = _told_then_publish(tmp_path, future_green)
    assert len(sent) == 1 and "broken" in told


def test_a_report_just_within_the_skew_tolerance_is_fresh(tmp_path):
    def near_green(doc):
        doc["checked_at"] = status.iso(NOW + 2 * H + timedelta(seconds=30))
        for i in doc["items"]:
            if i["id"] == "broken":
                i.update(light="green", code="ok", last_success_at=status.iso(NOW + H))   # a newer completion
    sent, told = _told_then_publish(tmp_path, near_green)
    assert len(sent) == 2 and "recovered" in sent[1] and "broken" not in told


def test_a_job_removed_from_the_registry_is_dropped_without_a_message(tmp_path):
    jobs, folder, path = daily_setup(tmp_path)
    sent = []
    run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent")
    other = registry_file(tmp_path, job(id="dev-thing", host="dev", status_file="dev-thing.json"))
    doc = json.loads((folder / "health-ec2.json").read_text())
    doc["items"], doc["checked_at"] = [], status.iso(NOW + 2 * H)
    (folder / "health-ec2.json").write_text(json.dumps(doc))
    run_daily(jobs, folder, other, lambda t: sent.append(t) or "sent", now=NOW + 2 * H)
    assert len(sent) == 1 and "broken" not in json.loads((jobs / "health-daily-state.json").read_text())["told"]


def test_a_failed_watchdog_send_is_retried_by_the_daily_check(tmp_path):
    """Codex Wave 0a review P1 #2: the real watchdog fails to send, its report still says alerts: on; the daily check
    must try, and must not record a delivery it did not make."""
    jobs, folder, path = tmp_path / "jobs", tmp_path / "health", registry_file(
        tmp_path, job(id="broken", status_file="broken.json"))
    r = registry.load(path)
    put(jobs, r.get("broken"), state="failed", success=NOW - 2 * D)
    code = wd.run(jobs_root=jobs, host="ec2", registry_path=path, sender=lambda t: "not_sent", now=lambda: NOW,
                  out=io.StringIO(), err=io.StringIO(), alerts=True, health_dir=folder)
    assert code == 1 and json.loads((folder / "health-ec2.json").read_text())["alerts"] == "on"
    attempts = []
    code, _ = run_daily(jobs, folder, path, lambda t: attempts.append(t) or "not_sent")
    assert code == 1 and len(attempts) == 1                                     # tried; failure stays retryable
    sent = []
    run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent", now=NOW + H)
    assert len(sent) == 1 and "needs action" in sent[0]


def test_a_watchdog_send_for_another_condition_does_not_suppress(tmp_path):
    jobs, folder, path = daily_setup(tmp_path)
    r = registry.load(path)
    _republish(folder, r, jobs, NOW, alerts="on")
    status.write_json_atomic(jobs, "watchdog-state.json",
                             {"schema_version": 1, "jobs": {"broken": {"condition": "missed", "key": "x"}}})
    sent = []
    run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent")
    assert len(sent) == 1


def test_a_failed_recovery_message_is_retried(tmp_path):
    jobs, folder, path = daily_setup(tmp_path)
    r = registry.load(path)
    run_daily(jobs, folder, path, lambda t: "sent")
    put(jobs, r.get("broken"), state="ok", finished=NOW + H, success=NOW + H)
    _republish(folder, r, jobs, NOW + 2 * H)
    code, _ = run_daily(jobs, folder, path, lambda t: "not_sent", now=NOW + 2 * H)
    assert code == 1
    sent = []
    _republish(folder, r, jobs, NOW + 3 * H)
    run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent", now=NOW + 3 * H)
    assert len(sent) == 1 and "recovered" in sent[0]


def test_hourly_watchdog_does_not_call_a_running_first_run_recovered(tmp_path):
    """Codex Wave 0a recheck A: a prior failed incident, then a running status with no last success, is not recovery."""
    path = registry_file(tmp_path, job(id="broken", status_file="broken.json"))
    r = registry.load(path)
    jobs = tmp_path / "jobs"
    put(jobs, r.get("broken"), state="running", finished=NOW - 10 * 60 * timedelta(seconds=1), success=None)
    state = {"broken": {"condition": "failed", "key": "old-run"}}
    sent = []
    wd.check(jobs, [r.get("broken")], state, lambda t: sent.append(t) or "sent", NOW)
    assert sent == [] and {k: state["broken"][k] for k in ("condition", "key")} == {"condition": "failed", "key": "old-run"}


def test_hourly_watchdog_announces_recovery_on_green_only(tmp_path):
    path = registry_file(tmp_path, job(id="broken", status_file="broken.json"))
    r = registry.load(path)
    jobs = tmp_path / "jobs"
    put(jobs, r.get("broken"), state="ok", finished=NOW - H)
    state = {"broken": {"condition": "failed", "key": "old-run"}}
    sent = []
    wd.check(jobs, [r.get("broken")], state, lambda t: sent.append(t) or "sent", NOW)
    assert len(sent) == 1 and "recovered" in sent[0] and "broken" not in state


def test_a_watchdog_record_of_an_older_run_does_not_suppress_a_new_failed_run(tmp_path):
    """Codex Wave 0a recheck B: same condition, different occurrence key, failed hourly send: the daily check tries."""
    jobs, folder, path = daily_setup(tmp_path)                                  # failed run "r1"
    r = registry.load(path)
    _republish(folder, r, jobs, NOW, alerts="on")
    status.write_json_atomic(jobs, "watchdog-state.json",
                             {"schema_version": 1, "jobs": {"broken": {"condition": "failed", "key": "old-run"}}})
    sent = []
    code, _ = run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent")
    assert code == 0 and len(sent) == 1 and "needs action" in sent[0]


# ---- Codex stack integration review (OPS_STACK_INTEGRATION_REVIEW_v0.1): a running retry is not a recovery --------

def _failed_then(jobs, r, *, retry_state, retry_success, run="r2"):
    """A failed run whose last success is recent (1 h ago), then a retry document."""
    j = r.get("broken")
    status.write_status(jobs, j.status_file, status.build(
        job_id=j.id, host="ec2", run_id=run, state=retry_state, started_at=NOW - 5 * timedelta(minutes=1),
        finished_at=None if retry_state == "running" else NOW - timedelta(minutes=1),
        exit_code=None if retry_state == "running" else 0, summary="x", last_success_at=retry_success))


def test_watchdog_a_running_retry_beside_a_recent_old_success_is_not_recovered(tmp_path):
    path = registry_file(tmp_path, job(id="broken", status_file="broken.json"))
    r = registry.load(path)
    jobs, state, sent = tmp_path / "jobs", {}, []
    put(jobs, r.get("broken"), state="failed", finished=NOW - 30 * timedelta(minutes=1), success=NOW - H)
    wd.check(jobs, [r.get("broken")], state, lambda t: sent.append(t) or "sent", NOW)
    assert len(sent) == 1 and state["broken"]["since"] == status.iso(NOW - 30 * timedelta(minutes=1))   # failure time
    _failed_then(jobs, r, retry_state="running", retry_success=NOW - H)                  # retry in progress
    assert health.observe(r.get("broken"), {"jobs": str(jobs)}, NOW)[1].code == "ok"     # the judge says green
    wd.check(jobs, [r.get("broken")], state, lambda t: sent.append(t) or "sent", NOW)
    assert len(sent) == 1 and "broken" in state                                          # no recovery yet
    _failed_then(jobs, r, retry_state="ok", retry_success=NOW - H, run="stale")          # completion, old success
    wd.check(jobs, [r.get("broken")], state, lambda t: sent.append(t) or "sent", NOW)
    assert len(sent) == 1 and "broken" in state                                          # stale completion: no
    _failed_then(jobs, r, retry_state="ok", retry_success=NOW - timedelta(minutes=1))     # a newer success
    restarted = json.loads(json.dumps(state))                                           # state survives a restart
    wd.check(jobs, [r.get("broken")], restarted, lambda t: sent.append(t) or "sent", NOW)
    wd.check(jobs, [r.get("broken")], restarted, lambda t: sent.append(t) or "sent", NOW + H)
    assert len(sent) == 2 and "recovered" in sent[1] and "broken" not in restarted       # exactly one recovery


def test_watchdog_a_legacy_mark_without_since_still_needs_a_newer_run(tmp_path):
    path = registry_file(tmp_path, job(id="broken", status_file="broken.json"))
    r = registry.load(path)
    jobs, sent = tmp_path / "jobs", []
    _failed_then(jobs, r, retry_state="ok", retry_success=NOW - H, run="r1")
    state = {"broken": {"condition": "failed", "key": "r1"}}                              # the run that failed
    wd.check(jobs, [r.get("broken")], state, lambda t: sent.append(t) or "sent", NOW)
    assert sent == [] and "broken" in state
    _failed_then(jobs, r, retry_state="ok", retry_success=NOW - H, run="r2")
    wd.check(jobs, [r.get("broken")], state, lambda t: sent.append(t) or "sent", NOW)
    assert len(sent) == 1 and "recovered" in sent[0]


def test_daily_a_running_retry_beside_a_recent_old_success_is_not_recovered(tmp_path):
    path = registry_file(tmp_path, job(id="broken", status_file="broken.json"))
    r = registry.load(path)
    jobs, folder, sent = tmp_path / "jobs", tmp_path / "health", []
    put(jobs, r.get("broken"), state="failed", finished=NOW - 30 * timedelta(minutes=1), success=NOW - H)
    _republish(folder, r, jobs, NOW)
    run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent")
    assert len(sent) == 1
    _failed_then(jobs, r, retry_state="running", retry_success=NOW - H)
    _republish(folder, r, jobs, NOW + timedelta(minutes=10))
    run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent", now=NOW + timedelta(minutes=10))
    assert len(sent) == 1                                                                # green, but not newer
    assert "broken" in json.loads((jobs / "health-daily-state.json").read_text())["told"]
    _failed_then(jobs, r, retry_state="ok", retry_success=NOW + timedelta(minutes=15))
    _republish(folder, r, jobs, NOW + timedelta(minutes=20))
    run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent", now=NOW + timedelta(minutes=20))
    run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent", now=NOW + timedelta(minutes=25))
    assert len(sent) == 2 and "recovered" in sent[1]


# ---- Codex stack integration recheck v0.2: the boundary is the incident's evidence time, strictly ------------------

MIN = timedelta(minutes=1)


def _doc(jobs, j, *, state, started, finished, success, run):
    status.write_status(jobs, j.status_file, status.build(
        job_id=j.id, host="ec2", run_id=run, state=state, started_at=started, finished_at=finished,
        exit_code=None if state == "running" else (1 if state == "failed" else 0), summary="x", last_success_at=success))


@pytest.mark.parametrize("replay_success", [NOW - MIN, NOW])        # before the failure; at the same instant
def test_a_completion_replayed_from_before_the_failure_is_not_recovery_hourly(tmp_path, replay_success):
    path = registry_file(tmp_path, job(id="broken", status_file="broken.json"))
    j = registry.load(path).get("broken")
    jobs, state, sent = tmp_path / "jobs", {}, []
    _doc(jobs, j, state="failed", started=NOW - 2 * MIN, finished=NOW, success=NOW - 10 * MIN, run="fail")
    wd.check(jobs, [j], state, lambda t: sent.append(t) or "sent", NOW + MIN)
    assert len(sent) == 1 and state["broken"]["since"] == status.iso(NOW)
    _doc(jobs, j, state="ok", started=replay_success - MIN, finished=replay_success, success=replay_success, run="replay")
    wd.check(jobs, [j], state, lambda t: sent.append(t) or "sent", NOW + 2 * MIN)
    assert len(sent) == 1 and "broken" in state
    _doc(jobs, j, state="ok", started=NOW + 3 * MIN, finished=NOW + 4 * MIN, success=NOW + 4 * MIN, run="good")
    wd.check(jobs, [j], state, lambda t: sent.append(t) or "sent", NOW + 5 * MIN)
    assert len(sent) == 2 and "recovered" in sent[1]


def test_a_stuck_run_that_later_completes_is_a_recovery(tmp_path):
    path = registry_file(tmp_path, job(id="broken", status_file="broken.json", stuck_after_s=600))
    j = registry.load(path).get("broken")
    jobs, state, sent = tmp_path / "jobs", {}, []
    _doc(jobs, j, state="running", started=NOW - 20 * MIN, finished=None, success=NOW - 2 * H, run="long")
    wd.check(jobs, [j], state, lambda t: sent.append(t) or "sent", NOW)
    assert len(sent) == 1 and state["broken"]["condition"] == "stuck"
    _doc(jobs, j, state="ok", started=NOW - 20 * MIN, finished=NOW + MIN, success=NOW + MIN, run="long")
    wd.check(jobs, [j], state, lambda t: sent.append(t) or "sent", NOW + 2 * MIN)
    assert len(sent) == 2 and "recovered" in sent[1]


@pytest.mark.parametrize("replay_success", [NOW - MIN, NOW])
def test_a_completion_replayed_from_before_the_failure_is_not_recovery_daily(tmp_path, replay_success):
    path = registry_file(tmp_path, job(id="broken", status_file="broken.json"))
    r = registry.load(path)
    j = r.get("broken")
    jobs, folder, sent = tmp_path / "jobs", tmp_path / "health", []
    _doc(jobs, j, state="failed", started=NOW - 2 * MIN, finished=NOW, success=NOW - 10 * MIN, run="fail")
    _republish(folder, r, jobs, NOW + MIN)
    run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent", now=NOW + MIN)
    assert len(sent) == 1
    _doc(jobs, j, state="ok", started=replay_success - MIN, finished=replay_success, success=replay_success, run="replay")
    _republish(folder, r, jobs, NOW + 2 * MIN)
    run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent", now=NOW + 2 * MIN)
    assert len(sent) == 1 and "broken" in json.loads((jobs / "health-daily-state.json").read_text())["told"]
    _doc(jobs, j, state="ok", started=NOW + 3 * MIN, finished=NOW + 4 * MIN, success=NOW + 4 * MIN, run="good")
    _republish(folder, r, jobs, NOW + 5 * MIN)
    run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent", now=NOW + 5 * MIN)
    assert len(sent) == 2 and "recovered" in sent[1]


# ---- Codex stack integration recheck v0.3: a monotonic evidence watermark; improvement gated too --------------------

def test_hourly_a_replayed_older_failure_never_lowers_the_watermark(tmp_path):
    """B: failure T0 -> newer failure T+5 -> replay of T0 -> ok completion at T+1: not a recovery."""
    path = registry_file(tmp_path, job(id="broken", status_file="broken.json"))
    j = registry.load(path).get("broken")
    jobs, state, sent = tmp_path / "jobs", {}, []
    send = lambda t: sent.append(t) or "sent"                                                    # noqa: E731
    _doc(jobs, j, state="failed", started=NOW - MIN, finished=NOW, success=NOW - 10 * MIN, run="f0")
    wd.check(jobs, [j], state, send, NOW + MIN)
    _doc(jobs, j, state="failed", started=NOW + 4 * MIN, finished=NOW + 5 * MIN, success=NOW - 10 * MIN, run="f5")
    wd.check(jobs, [j], state, send, NOW + 6 * MIN)
    assert state["broken"]["since"] == status.iso(NOW + 5 * MIN)
    _doc(jobs, j, state="failed", started=NOW - MIN, finished=NOW, success=NOW - 10 * MIN, run="f0")   # replay
    wd.check(jobs, [j], state, send, NOW + 7 * MIN)
    assert state["broken"]["since"] == status.iso(NOW + 5 * MIN) and len(sent) == 2      # no third alert for a replay
    _doc(jobs, j, state="ok", started=NOW, finished=NOW + MIN, success=NOW + MIN, run="ok1")
    wd.check(jobs, [j], state, send, NOW + 8 * MIN)
    assert not any("recovered" in t for t in sent) and "broken" in state
    _doc(jobs, j, state="ok", started=NOW + 8 * MIN, finished=NOW + 9 * MIN, success=NOW + 9 * MIN, run="ok2")
    wd.check(jobs, [j], state, send, NOW + 10 * MIN)
    assert sum("recovered" in t for t in sent) == 1


def test_daily_a_replayed_older_failure_never_lowers_the_watermark(tmp_path):
    path = registry_file(tmp_path, job(id="broken", status_file="broken.json"))
    r = registry.load(path)
    j = r.get("broken")
    jobs, folder, sent = tmp_path / "jobs", tmp_path / "health", []
    send = lambda t: sent.append(t) or "sent"                                                    # noqa: E731

    def step(state, started, finished, success, run, at):
        _doc(jobs, j, state=state, started=started, finished=finished, success=success, run=run)
        _republish(folder, r, jobs, at)
        run_daily(jobs, folder, path, send, now=at)

    step("failed", NOW - MIN, NOW, NOW - 10 * MIN, "f0", NOW + MIN)
    step("failed", NOW + 4 * MIN, NOW + 5 * MIN, NOW - 10 * MIN, "f5", NOW + 6 * MIN)      # same condition, same day
    step("failed", NOW - MIN, NOW, NOW - 10 * MIN, "f0", NOW + 7 * MIN)                    # replay
    step("ok", NOW, NOW + MIN, NOW + MIN, "ok1", NOW + 8 * MIN)                            # older than T+5
    assert not any("recovered" in t for t in sent)
    assert "broken" in json.loads((jobs / "health-daily-state.json").read_text())["told"]
    step("ok", NOW + 8 * MIN, NOW + 9 * MIN, NOW + 9 * MIN, "ok2", NOW + 10 * MIN)
    assert sum("recovered" in t for t in sent) == 1


def test_daily_a_stale_warning_from_before_the_failure_is_not_improved(tmp_path):
    """A: a warn completed before the failure is observed afterwards: neither improved nor recovered."""
    path = registry_file(tmp_path, job(id="broken", status_file="broken.json"))
    r = registry.load(path)
    j = r.get("broken")
    jobs, folder, sent = tmp_path / "jobs", tmp_path / "health", []
    _doc(jobs, j, state="failed", started=NOW - MIN, finished=NOW, success=NOW - 10 * MIN, run="f0")
    _republish(folder, r, jobs, NOW + MIN)
    run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent", now=NOW + MIN)
    _doc(jobs, j, state="warn", started=NOW - 6 * MIN, finished=NOW - 5 * MIN, success=NOW - 5 * MIN, run="w-old")
    _republish(folder, r, jobs, NOW + 2 * MIN)
    run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent", now=NOW + 2 * MIN)
    assert len(sent) == 1 and "broken" in json.loads((jobs / "health-daily-state.json").read_text())["told"]
    _doc(jobs, j, state="warn", started=NOW + 3 * MIN, finished=NOW + 4 * MIN, success=NOW + 4 * MIN, run="w-new")
    _republish(folder, r, jobs, NOW + 5 * MIN)
    run_daily(jobs, folder, path, lambda t: sent.append(t) or "sent", now=NOW + 5 * MIN)
    assert len(sent) == 2 and "improved" in sent[1]


def test_a_legacy_state_entry_keeps_its_delivery_time_so_a_failed_newer_alert_is_retried(tmp_path):
    """Codex recheck v0.5: legacy {condition, key, since} with no 'told', then a newer failure whose send fails."""
    path = registry_file(tmp_path, job(id="broken", status_file="broken.json"))
    j = registry.load(path).get("broken")
    jobs = tmp_path / "jobs"
    state = {"broken": {"condition": "failed", "key": "f0", "since": status.iso(NOW)}}       # written before 'told'
    _doc(jobs, j, state="failed", started=NOW + 4 * MIN, finished=NOW + 5 * MIN, success=NOW - 10 * MIN, run="f5")
    wd.check(jobs, [j], state, lambda t: "not_sent", NOW + 6 * MIN)
    assert state["broken"]["since"] == status.iso(NOW + 5 * MIN) and state["broken"]["told"] == status.iso(NOW)
    sent = []
    wd.check(jobs, [j], json.loads(json.dumps(state)), lambda t: sent.append(t) or "sent", NOW + 7 * MIN)
    assert len(sent) == 1 and "failed" in sent[0]


def test_the_host_watchdog_opens_the_reports_folder_to_the_helper_that_reads_it(tmp_path):
    """Issue 953: production's volume was closed at the top, so the Apprentice (an ordinary user) read no report.
    The lines the watchdog runs each hour, on a folder shaped like production's."""
    import re
    import stat
    import subprocess
    from pathlib import Path
    script = (Path(__file__).resolve().parents[2] / "scripts/jobs/host_watchdog.sh").read_text()
    lines = [l.strip() for l in script.splitlines() if re.match(r'\s*(chmod o\+x "\$obs"|\[ -d "\$obs/health" \])', l)]
    assert len(lines) == 2, lines
    obs = tmp_path / "vol"
    for name, mode in (("health", 0o700), ("jobs", 0o700), ("github-awareness", 0o700)):
        (obs / name).mkdir(parents=True)
        (obs / name).chmod(mode)
    obs.chmod(0o700)
    subprocess.run(["bash", "-c", "\n".join(lines)], env={"obs": str(obs), "PATH": "/usr/bin:/bin"}, check=True)
    mode = lambda p: stat.S_IMODE(p.stat().st_mode)
    assert mode(obs) == 0o701 and mode(obs / "health") == 0o705          # pass through, and read the reports
    assert mode(obs / "jobs") == 0o700 and mode(obs / "github-awareness") == 0o700
