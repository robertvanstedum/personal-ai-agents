#!/usr/bin/env python3
"""The hourly liveness probes: is every long-running service on this host up? (job ``service-probes``)

    python3 scripts/jobs/service_probes.py

Run by ``host_watchdog.sh <host> watch`` just before the watchdog, so each hourly watchdog judges fresh results (no cron
line of its own). Reads ``config/services.json`` beside the registry (``MINIMOI_JOBS_REGISTRY``), probes each enabled
probe of ``MINIMOI_JOBS_HOST`` (``core.jobs.probes``) and writes one status document per probe, ``svc-<id>.json``, in the
jobs root. The watchdog then judges each as a job: a service down is red within the hour and alerted through the
production path (#707); the daily check repeats it while it lasts; a recovery is announced.

Its own status file ``service-probes.json``: ``ok`` when every probe answered, ``warn`` when any did not (the problem
itself is the probe's own red item, so this run never fails because a service is down), ``failed`` only when the
services list cannot be read.

Exit codes: 0 done (whatever the services' state); 1 the services list is unusable; 2 the status file cannot be written.
"""
from __future__ import annotations

import os
import secrets
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from core.jobs import probes, registry, services, status  # noqa: E402

JOB_ID = "service-probes"


def _own(reg, host):
    job = reg.get(JOB_ID) if reg else None
    if job is not None:
        return job
    return registry.parse({"schema_version": 1, "jobs": [{
        "id": JOB_ID, "name": "Liveness probes", "host": host,
        "schedule": {"text": "hourly, with the watchdog", "kind": "interval", "every_s": 3600},
        "expected_every_s": 3600, "missed_after_s": 10800, "stuck_after_s": 1800,
        "status_file": f"{JOB_ID}.json", "owner": "robert", "runbook": "config/services.json"}]}).jobs[0]


def run(*, jobs_root, host="ec2", registry_path=None, now=lambda: datetime.now(timezone.utc), out=sys.stdout,
        err=sys.stderr, docker=probes.docker_inspect, http=probes.http_get, sleep=None) -> int:
    started = now()
    reg_path = Path(registry_path) if registry_path else registry.DEFAULT_PATH
    try:
        reg = registry.load(reg_path, services=False)
    except registry.RegistryError:
        reg = None
    own = _own(reg, host)
    run_id = f"{started.strftime('%Y%m%dT%H%M%SZ')}-{secrets.token_hex(3)}"
    try:
        running = status.start_run(jobs_root, own, run_id, started)
    except Exception as exc:                            # noqa: BLE001
        print(f"{JOB_ID}: cannot write the status file ({type(exc).__name__})", file=err)
        return 2
    try:
        parsed = services.load(services.path_beside(reg_path))
        if parsed is None:
            raise services.ServicesError("missing")
        kwargs = {"docker": docker, "http": http}
        if sleep is not None:
            kwargs["sleep"] = sleep
        codes = probes.run_probes(parsed["probes"], jobs_root, host, now=now, **kwargs)
        down = sorted(k for k, c in codes.items() if c not in probes.OK_CODES)
        outcome, code = ("ok" if not down else "warn"), 0
        summary = f"{len(codes)} probes, {len(codes) - len(down)} up"
        results = {k: c for k, c in codes.items() if c not in probes.OK_CODES}
        if len(results) > status.RESULTS_MAX - 1:
            results = dict(list(results.items())[:status.RESULTS_MAX - 2]) | {"more-down": str(len(down))}
        results["probes-up"] = str(len(codes) - len(down))
    except services.ServicesError:
        outcome, code, summary, results = "failed", 1, "services list unusable", {"services": "unusable"}
    except Exception as exc:                            # noqa: BLE001
        outcome, code, summary = "failed", 1, "probe run could not finish"
        results = {"probes": f"exception_{type(exc).__name__.lower()}"[:40]}
    try:
        status.finish_run(jobs_root, own, running, state=outcome, now=now(), exit_code=code, summary=summary,
                          results=results, next_due_by=None, alert="not_needed")
    except Exception as exc:                            # noqa: BLE001
        print(f"{JOB_ID}: cannot write the final status ({type(exc).__name__})", file=err)
        return 2
    print(f"{JOB_ID} {outcome} {summary}", file=out)
    return code


def main() -> int:
    root = Path(os.environ.get("MINIMOI_JOBS_ROOT") or "~/minimoi-staging/data/jobs").expanduser()
    return run(jobs_root=root, host=os.environ.get("MINIMOI_JOBS_HOST") or "mac",
               registry_path=os.environ.get("MINIMOI_JOBS_REGISTRY") or None)


if __name__ == "__main__":
    sys.exit(main())
