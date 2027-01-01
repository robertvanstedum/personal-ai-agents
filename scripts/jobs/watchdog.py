#!/usr/bin/env python3
"""The scheduled-jobs watchdog: tells Robert when a job on this host failed, did not run, or is stuck.

    venv/bin/python scripts/jobs/watchdog.py

Registered as job ``jobs-watchdog`` (daily 09:00 Chicago, infrastructure/launchd/com.vanstedum.minimoi-jobs-watchdog.plist).
Reads config/scheduled_jobs.json and each job's status file (docs/jobs_status_contract.md) and judges them with
``core.jobs.judge``. A job is a **problem** (red) when: its status file is missing after a run was due (never ran),
its last run failed, it has been ``running`` longer than ``stuck_after_s``, or it has no completed run within
``missed_after_s``.

* **One message per condition.** The last alerted (condition, run) per job is kept in ``watchdog-state.json`` under
  the jobs root. The same condition on the same run is not repeated; a different one is a new message. When the job
  is no longer red, one ``recovered`` message goes out and the entry is cleared. If a message cannot be sent it is not
  recorded, so the next run tries again.
* A job with ``failed_after_s`` (one that runs every few minutes) is told once per incident, not once per failed run.
* A run the job's own wrapper already reported (``alert: sent`` on a failed run) is recorded without a second message.
* Only jobs whose ``host`` is this host (MINIMOI_JOBS_HOST, default ``mac``) are judged, and the watchdog never judges
  itself (the Guild Operate tile does that, from its own status file).
* Messages carry the job id, a fixed condition word and an age in hours; never content.
* **Every host (FF-19, #537).** The Mac's id is ``jobs-watchdog``; another host's is ``jobs-watchdog-<host>``. Each run
  also writes ``health-<host>.json`` (``core.jobs.health``: every job's light, code and since when it is off) in the jobs
  root and, when ``MINIMOI_JOBS_HEALTH_DIR`` is set, a copy there for MC (on EC2: inside the portal's mc-observations
  volume). A job whose status lives in another folder names its ``status_root``; the host maps it with
  ``MINIMOI_JOBS_ROOT_<TOKEN>`` (``mc-observations`` -> ``MINIMOI_JOBS_ROOT_MC_OBSERVATIONS``).
* ``MINIMOI_JOBS_HEALTH_PUSH=<dest>`` (the Vault bucket, ``s3://minimoi-backups/vault``) also sends the report to
  ``<dest>/health/<host>/`` so production MC sees this host (``core.jobs.health.push``). A failed push makes the run
  ``warn`` (result ``health-push: failed``); the report itself is still written here.
* ``MINIMOI_JOBS_DELIVERY=<file>`` (staging only) adds staging's delivery record to the report, so production MC can say
  what is on staging without an agent's word for it (issue 952).
* Its own status file lists each judged job's code while they fit the contract's 20 result parts. A host with more
  (production judges 27) keeps the problems by name and counts the rest (``fit_results``); the full list is in the report.
* ``MINIMOI_JOBS_ALERT=off`` judges and reports without sending anything. Dev runs that way. Production sends red items
  and recoveries hourly (``host_watchdog.sh``, WS3 C0.2); the daily check (``scripts/jobs/daily_health.py``) adds yellow
  items off for more than a day and repeats open problems daily.

Exit codes: 0 done (all alerts delivered or none needed); 1 an alert could not be sent, or the registry is unreadable;
2 the watchdog's own status file could not be written.
"""
from __future__ import annotations

import json
import os
import secrets
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from core.jobs import alert, deadman, health, judge, registry, schedule, status  # noqa: E402

JOB_ID = "jobs-watchdog"
DEFAULT_JOBS_ROOT = "~/minimoi-staging/data/jobs"
STATE_FILE = "watchdog-state.json"
REGISTRY_KEY = "_registry"
HOW = {"never_ran": "never ran", "failed": "last run failed", "stuck": "stuck, still running",
       "missed": "no completed run in time", "no_success": "no completed run on record",
       "not_registered": "expected, but not in the jobs registry"}


def load_state(jobs_root) -> dict:
    try:
        doc = json.loads((Path(jobs_root) / STATE_FILE).read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    jobs = doc.get("jobs") if isinstance(doc, dict) else None
    return {k: v for k, v in jobs.items() if isinstance(v, dict)} if isinstance(jobs, dict) else {}


def save_state(jobs_root, jobs: dict) -> None:
    status.write_json_atomic(jobs_root, STATE_FILE, {"schema_version": 1, "jobs": jobs})


def _age_h(doc, now) -> str:
    for key in ("last_success_at", "started_at"):
        moment = status.parse_time((doc or {}).get(key))
        if moment:
            return f"{int((now - moment).total_seconds() // 3600)} h"
    return "no run"


def _send(sender, text) -> bool:
    try:
        return sender(text) == alert.SENT
    except Exception:                                   # noqa: BLE001
        return False


def watchdog_id(host: str) -> str:
    return JOB_ID if host == "mac" else f"{JOB_ID}-{host}"


def roots_from_env(jobs_root, environ=None) -> dict:
    """{status_root token: folder}: "jobs" is the jobs root; MINIMOI_JOBS_ROOT_<TOKEN> adds another."""
    environ = os.environ if environ is None else environ
    roots = {"jobs": str(jobs_root)}
    for key, value in environ.items():
        if key.startswith("MINIMOI_JOBS_ROOT_") and value:
            roots[key[len("MINIMOI_JOBS_ROOT_"):].lower().replace("_", "-")] = value
    return roots


def check(jobs_root, jobs, state: dict, sender, now, roots=None, alerts=True) -> tuple[dict[str, str], bool]:
    """Judge ``jobs``; send what must be sent; update ``state`` in place. Returns ({job id: code}, all delivered)."""
    codes, delivered = {}, True
    roots = roots or {"jobs": str(jobs_root)}
    for job in jobs:
        doc, verdict = health.observe(job, roots, now)
        codes[job.id] = verdict.code
        if not alerts:
            continue
        prior = state.get(job.id)
        if prior and not prior.get("pending") and "told" not in prior:
            prior["told"] = prior.get("since")          # a legacy entry: its 'since' was the delivered evidence time;
            #                                             keep it as 'told' before the watermark moves (recheck v0.5)
        if verdict.state == "red":
            mark = {"condition": verdict.code, "key": verdict.key}
            evidence = health.evidence_at(verdict.code, doc)
            # Two separate things are kept per job (Codex integration rechecks v0.3, v0.4):
            #   since      the incident's evidence watermark: only ever moves forward, whatever the condition, and is
            #              advanced before any exit, including a failed send;
            #   condition/key/told  what was *delivered* (dedup) and the evidence time of that delivery; a replay is a
            #              record no newer than "told", so a failed send's retry is never mistaken for one;
            #              "pending" marks an alert not yet delivered (retried, never announced as recovered).
            watermark = _later((prior or {}).get("since"), evidence)
            delivered_prior = bool(prior) and not prior.get("pending")
            if delivered_prior and {k: prior.get(k) for k in mark} == mark:
                prior["since"] = watermark
                continue                                                        # already told
            if (delivered_prior and job.failed_after_s and prior.get("key") == verdict.key
                    and {prior.get("condition"), verdict.code} == {"failed", "missed"}):
                prior.update(condition=verdict.code, since=watermark)           # one incident: no good run since that one,
                continue                                                        # seen between two runs or during one
            told_at = (prior or {}).get("told")                                 # evidence of what was delivered
            if delivered_prior and _not_after(evidence, told_at):
                prior["since"] = watermark                                      # a replayed older record, any condition
                continue
            mark["since"] = watermark
            mark["told"] = evidence                                             # set only when this alert is delivered
            if verdict.code == "failed" and doc and doc.get("alert") == "sent":
                state[job.id] = mark                                            # the wrapper already told Robert
                continue
            text = f"minimoi job {job.id} on {job.host}: {HOW.get(verdict.code, verdict.code)} ({_age_h(doc, now)})"
            if _send(sender, text):
                state[job.id] = mark
            else:
                delivered = False
                if delivered_prior:
                    prior["since"] = watermark                                  # the old delivery stays; evidence advances
                else:
                    state[job.id] = {"pending": True, "since": watermark}       # retried next run; never "recovered"
        elif prior and prior.get("pending") and verdict.code in ("ok", "warn") and _recovered(doc, prior):
            state.pop(job.id, None)                                             # never delivered: dropped quietly
        elif verdict.code in ("ok", "warn") and prior and not prior.get("pending") and _recovered(doc, prior):
            # Affirmative recovery only (WS3 C0.2; Codex stack integration review): a run that *completed after* the
            # incident. A retry still running beside a recent old success, a first run, late, unknown or skew is not
            # proof the incident is over; the state is kept.
            if _send(sender, f"minimoi job {job.id} on {job.host}: recovered, now {verdict.code}"):
                state.pop(job.id, None)
            else:
                delivered = False
    return codes, delivered


def _later(a, b):
    """The later of two ISO times (either may be missing), as text."""
    ta, tb = status.parse_time(a), status.parse_time(b)
    if ta is None:
        return b if tb is not None else a
    if tb is None:
        return a
    return a if ta >= tb else b


def _not_after(a, b) -> bool:
    ta, tb = status.parse_time(a), status.parse_time(b)
    return ta is not None and tb is not None and ta <= tb


def _recovered(doc: dict | None, prior: dict) -> bool:
    """True when ``doc`` records a completed run strictly newer than the incident in ``prior``: its state is ok or warn
    and its ``last_success_at`` is later than the incident's evidence time (``since``: a failed run's finish, a stuck
    run's start, a missed job's last success; for a legacy mark of a missed job its key). A completion replayed from
    before the failure, or at the same instant, is not a recovery; a stuck run that later completes is (its finish is
    after its start)."""
    if not doc or doc.get("state") not in ("ok", "warn"):
        return False
    success = status.parse_time(doc.get("last_success_at"))
    if success is None:
        return False
    if "since" in prior:
        before = status.parse_time(prior.get("since"))
        return before is None or success > before
    before = status.parse_time(prior.get("key"))                         # a missed job's key is its last success
    if before is not None:
        return success > before
    return bool(doc.get("run_id")) and doc.get("run_id") != prior.get("key")   # legacy failed mark: a different run


QUIET = ("ok", "not_tracked", "not_due")             # dropped first when the codes do not fit the status file


def fit_results(codes: dict[str, str], room: int = status.RESULTS_MAX) -> dict[str, str]:
    """The per-job codes for the watchdog's own status file, which holds at most ``room`` parts (the contract's limit).
    When every job fits they all go in. Otherwise the problems stay, by name, and the rest become counts:
    ``jobs-ok`` (how many were ``ok``), ``jobs-quiet`` (not tracked or not yet due) and, if even the problems do not fit,
    ``jobs-more`` (how many problems are left out). The full list is always in ``health-<host>.json``."""
    if len(codes) <= room:
        return dict(codes)
    ok = sum(1 for c in codes.values() if c == "ok")
    quiet = sum(1 for c in codes.values() if c in QUIET and c != "ok")
    problems = [(k, c) for k, c in codes.items() if c not in QUIET]
    counts = {"jobs-ok": str(ok), "jobs-quiet": str(quiet)}
    keep = room - len(counts)
    if len(problems) > keep:
        keep -= 1
        counts["jobs-more"] = str(len(problems) - keep)
    return {**dict(problems[:keep]), **counts}


def write_health(reg, host, roots, now, jobs_root, health_dir, own_id, alerts=True, push_dest=None,
                 delivery=None) -> str | None:
    """``health-<host>.json`` in the jobs root (0600) and, for MC, in ``health_dir`` (0644). The watchdog judges itself
    nowhere else, so its own line is left out; the daily check sees a stale report instead. ``delivery``: the path of
    staging's delivery record, which travels to production in this report (issue 952)."""
    name = health.report_name(host)
    previous = health.read_report(jobs_root, host)
    report = health.host_report(reg, host, roots, now, previous, exclude=(own_id,))
    report["alerts"] = "on" if alerts else "off"
    recorded = health.read_delivery(delivery) if delivery else None
    if recorded:
        report["delivery"] = recorded
    local = status.write_json_atomic(jobs_root, name, report)
    if health_dir:
        health.publish(health_dir, name, report)
    return health.push(local, push_dest, host) if push_dest else None


def run(*, jobs_root, host="mac", registry_path=None, sender=alert.send,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc), out=sys.stdout, err=sys.stderr,
        roots=None, alerts=True, health_dir=None, push_dest=None, delivery=None) -> int:
    started = now()
    own_id = watchdog_id(host)
    roots = roots or {"jobs": str(jobs_root)}
    try:
        reg = registry.load(registry_path)
    except registry.RegistryError:
        reg = None
    own = reg.get(own_id) if reg else None
    if own is None:
        own = registry.parse({"schema_version": 1, "jobs": [{
            "id": own_id, "name": "Scheduled-jobs watchdog", "host": host,
            "schedule": {"text": "daily 09:00 Chicago", "kind": "daily", "at": "09:00", "tz": "America/Chicago"},
            "expected_every_s": 86400, "missed_after_s": 180000, "stuck_after_s": 3600,
            "status_file": f"{own_id}.json", "owner": "robert", "runbook": "OPERATIONS.md"}]}).jobs[0]
    run_id = f"{started.strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(3)}"
    try:
        running = status.start_run(jobs_root, own, run_id, started)
    except Exception as exc:                    # noqa: BLE001
        print(f"{own_id}: cannot write the status file ({type(exc).__name__})", file=err)
        if alerts:
            _send(sender, f"minimoi job {own_id} on {host}: status file not writable")
        return 2
    state = load_state(jobs_root)
    results: dict[str, str] = {}
    checked = 0
    delivered = True
    try:
        if reg is None:
            results["registry"] = "unreadable"
            if REGISTRY_KEY not in state and alerts:
                if _send(sender, f"minimoi job {own_id} on {host}: the job registry cannot be read"):
                    state[REGISTRY_KEY] = {"condition": "registry", "key": "unreadable"}
                else:
                    delivered = False
            outcome = "failed"
        else:
            if REGISTRY_KEY in state and alerts:
                if _send(sender, f"minimoi job {own_id} on {host}: the job registry is readable again"):
                    state.pop(REGISTRY_KEY)
                else:
                    delivered = False
            judged = [j for j in reg.for_host(host) if j.id != own_id]
            codes, ok = check(jobs_root, judged, state, sender, started, roots=roots, alerts=alerts)
            checked = len(codes)
            results = fit_results(codes, status.RESULTS_MAX - 1)          # one part kept for health-push
            delivered = delivered and ok
            outcome = "ok" if delivered else "warn"
            pushed = write_health(reg, host, roots, started, jobs_root, health_dir, own_id, alerts, push_dest,
                                  delivery)
            if pushed is not None:
                results["health-push"] = pushed
                if pushed != "ok":
                    outcome = "warn"
        if reg is not None:                     # a job removed from the registry has nothing left to track
            known = {j.id for j in reg.jobs} | {REGISTRY_KEY}
            for stale_id in [k for k in state if k not in known]:
                state.pop(stale_id)
        save_state(jobs_root, state)
    except Exception as exc:                    # noqa: BLE001
        results = {"watchdog": f"exception_{type(exc).__name__.lower()}"[:40]}
        outcome, delivered = "failed", False
    finished = now()
    try:
        next_due = schedule.next_fire(own.schedule, finished)
    except Exception:                           # noqa: BLE001
        next_due = None
    if outcome == "ok":
        summary = f"{checked} jobs checked"
    elif outcome == "warn":
        summary = f"{checked} jobs checked, " + ("alert not sent" if not delivered else "report not sent to production")
    else:
        summary = "watchdog could not finish"
    code = 0 if outcome == "ok" else 1
    try:
        status.finish_run(jobs_root, own, running, state=outcome, now=finished,
                          exit_code=code, summary=summary, results=results, next_due_by=next_due,
                          alert="not_needed")
    except Exception as exc:                    # noqa: BLE001
        print(f"{own_id}: cannot write the final status ({type(exc).__name__})", file=err)
        return 2
    print(f"{own_id} {outcome} {json.dumps(results, sort_keys=True)}", file=out)
    return code


def main() -> int:
    root = Path(os.environ.get("MINIMOI_JOBS_ROOT") or DEFAULT_JOBS_ROOT).expanduser()
    host = os.environ.get("MINIMOI_JOBS_HOST") or "mac"
    code = run(jobs_root=root, host=host,
               registry_path=os.environ.get("MINIMOI_JOBS_REGISTRY") or None, roots=roots_from_env(root),
               alerts=(os.environ.get("MINIMOI_JOBS_ALERT") or "on") != "off",
               health_dir=os.environ.get("MINIMOI_JOBS_HEALTH_DIR") or None,
               push_dest=os.environ.get("MINIMOI_JOBS_HEALTH_PUSH") or None,
               delivery=os.environ.get("MINIMOI_JOBS_DELIVERY") or None)
    deadman.report(watchdog_id(host), code)          # outer dead-man's switch (WS3 C0.4); never changes the code
    return code


if __name__ == "__main__":
    sys.exit(main())
