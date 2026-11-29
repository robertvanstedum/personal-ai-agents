#!/usr/bin/env python3
"""Every five minutes, reconcile Planning Studio writes and emit watchdog statuses.

Install only with the writer: */5 * * * * root /usr/bin/python3 /opt/minimoi/jobs-tools/scripts/jobs/planning_health.py
Dev uses its jobs-tools path and MINIMOI_JOBS_HOST=dev. This process has no GitHub credential:
the dedicated writer process checks receipts; this runner receives only fixed health codes.
A crashed or unreachable writer produces failed statuses. Never writes initiatives or retries writes.
"""
from __future__ import annotations
import json
import os
from pathlib import Path
import subprocess
import sys
from datetime import datetime, timezone
from uuid import uuid4

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from core.jobs import registry, status


def probe():
    result = subprocess.run(['docker', 'exec', 'minimoi-partnership-tasks', 'python', '-m',
                             'services.partnership_tasks.planning_health'],
                            capture_output=True, text=True, timeout=240)
    if result.returncode:
        raise RuntimeError('writer_unavailable')
    data = json.loads(result.stdout)
    if (not isinstance(data, dict) or data.get('writer') not in ('ok', 'failed') or
            data.get('reconciliation') not in ('ok', 'failed') or
            data.get('code') not in ('checked', 'not_configured', 'check_failed')):
        raise ValueError('health_invalid')
    return data


def run(root, host, registry_path=None, check=probe):
    reg = registry.load(registry_path or registry.DEFAULT_PATH, services=False)
    suffix = '-dev' if host == 'dev' else ''
    jobs = [(reg.get('planning-writer' + suffix), 'writer'),
            (reg.get('planning-reconcile' + suffix), 'reconciliation')]
    if any(job is None or job.host != host for job, _ in jobs):
        raise ValueError('planning_jobs_not_registered')
    started = datetime.now(timezone.utc)
    running = [status.start_run(root, job, uuid4().hex, started) for job, _ in jobs]
    try:
        evidence = check()
    except Exception:
        evidence = {'writer': 'failed', 'reconciliation': 'failed', 'code': 'check_failed'}
    for (job, key), current in zip(jobs, running):
        state = evidence[key]
        status.finish_run(root, job, current, state=state, now=datetime.now(timezone.utc),
                          exit_code=0 if state == 'ok' else 1, summary='Planning Studio health check',
                          results={'planning': evidence['code']}, next_due_by=None, alert='not_needed')
    return 0 if all(evidence[k] == 'ok' for _, k in jobs) else 1


if __name__ == '__main__':
    host = os.environ.get('MINIMOI_JOBS_HOST', 'ec2')
    default = '/opt/minimoi-staging/data/jobs' if host == 'dev' else '/opt/minimoi/jobs'
    sys.exit(run(Path(os.environ.get('MINIMOI_JOBS_ROOT', default)), host,
                 os.environ.get('MINIMOI_JOBS_REGISTRY')))
