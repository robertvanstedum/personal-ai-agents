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
import socket
import subprocess
import sys
from datetime import datetime, timezone
from uuid import uuid4
from urllib.error import URLError

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

# Mixed-version writers emit only these three `code` values. Extra keys are ignored.
CODES = frozenset({'checked', 'not_configured', 'check_failed'})
HEALTH = frozenset({'ok', 'failed'})
STAGES = frozenset({
    'configuration',
    'repository_verification',
    'refresh',
    'catalog',
    'receipt',
    'team',
    'timeout',
    'invalid_subprocess_reply',
    'health',
})
REASONS = frozenset({
    'not_configured',
    'invalid_configuration',
    'credential_unavailable',
    'destination_unverified',
    'repository_unavailable',
    'git_failed',
    'head_invalid',
    'metadata_invalid',
    'duplicate_canonical_id',
    'not_regular_file',
    'file_too_large',
    'receipt_missing',
    'receipt_invalid',
    'receipt_evidence_missing',
    'receipt_readback_failed',
    'ledger_unreadable',
    'team_unresolved',
    'timeout',
    'invalid_reply',
    'writer_unavailable',
    'health_unreachable',
    'health_failed',
    'port_invalid',
    'check_failed',
})
EXCEPTION_MAP = {
    'writer_unavailable': ('invalid_subprocess_reply', 'writer_unavailable'),
    'health_invalid': ('invalid_subprocess_reply', 'invalid_reply'),
    'planning_jobs_not_registered': ('configuration', 'invalid_configuration'),
}


def _is_timeout(exc):
    if isinstance(exc, (TimeoutError, subprocess.TimeoutExpired)):
        return True
    if isinstance(exc, socket.timeout):
        return True
    if isinstance(exc, URLError):
        reason = getattr(exc, 'reason', None)
        if isinstance(reason, (TimeoutError, socket.timeout)):
            return True
        if reason == 'timed out':
            return True
    return False


def _pin(stage, reason):
    return (stage if stage in STAGES else None, reason if reason in REASONS else 'check_failed')


def classify(exc, *, default_stage=None, force_stage=None):
    """Map a caught exception to allowlisted stage/reason. Unknown input stays generic."""
    if _is_timeout(exc):
        return _pin('timeout', 'timeout')
    token = exc.args[0] if getattr(exc, 'args', ()) and isinstance(exc.args[0], str) else None
    if token in EXCEPTION_MAP:
        stage, reason = EXCEPTION_MAP[token]
        if force_stage in STAGES:
            stage = force_stage
        return _pin(stage, reason)
    if isinstance(exc, json.JSONDecodeError):
        return _pin('invalid_subprocess_reply', 'invalid_reply')
    stage = force_stage if force_stage in STAGES else default_stage
    return _pin(stage if stage in STAGES else None, 'check_failed')


def emit(writer, reconciliation, code, stage=None, reason=None):
    out = {
        'writer': writer if writer in HEALTH else 'failed',
        'reconciliation': reconciliation if reconciliation in HEALTH else 'failed',
        'code': code if code in CODES else 'check_failed',
    }
    if stage in STAGES:
        out['stage'] = stage
    if reason in REASONS:
        out['reason'] = reason
    return out


def sanitize(data):
    """Copy only allowlisted fields. Arbitrary inner strings, IDs, hosts, paths never leave."""
    if not isinstance(data, dict):
        return emit('failed', 'failed', 'check_failed', 'invalid_subprocess_reply', 'invalid_reply')
    writer, rec, code = data.get('writer'), data.get('reconciliation'), data.get('code')
    if writer not in HEALTH or rec not in HEALTH or code not in CODES:
        return emit('failed', 'failed', 'check_failed', 'invalid_subprocess_reply', 'invalid_reply')
    return emit(writer, rec, code, data.get('stage'), data.get('reason'))


def status_results(evidence):
    results = {'planning': evidence['code']}
    if evidence.get('stage') in STAGES:
        results['planning_stage'] = evidence['stage']
    if evidence.get('reason') in REASONS:
        results['planning_reason'] = evidence['reason']
    return results


def probe(*, runner=None):
    runner = runner or subprocess.run
    result = runner(['docker', 'exec', 'minimoi-partnership-tasks', 'python', '-m',
                     'services.partnership_tasks.planning_health'],
                    capture_output=True, text=True, timeout=240)
    if result.returncode:
        raise RuntimeError('writer_unavailable')
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError:
        raise ValueError('health_invalid') from None
    if (not isinstance(data, dict) or data.get('writer') not in HEALTH or
            data.get('reconciliation') not in HEALTH or
            data.get('code') not in CODES):
        raise ValueError('health_invalid')
    return sanitize(data)


def run(root, host, registry_path=None, check=probe, registry_mod=None, status_mod=None):
    if registry_mod is None:
        from core.jobs import registry as registry_mod
    if status_mod is None:
        from core.jobs import status as status_mod
    reg = registry_mod.load(registry_path or registry_mod.DEFAULT_PATH, services=False)
    suffix = '-dev' if host == 'dev' else ''
    jobs = [(reg.get('planning-writer' + suffix), 'writer'),
            (reg.get('planning-reconcile' + suffix), 'reconciliation')]
    if any(job is None or job.host != host for job, _ in jobs):
        raise ValueError('planning_jobs_not_registered')
    started = datetime.now(timezone.utc)
    running = [status_mod.start_run(root, job, uuid4().hex, started) for job, _ in jobs]
    try:
        evidence = sanitize(check())
    except Exception as exc:
        stage, reason = classify(exc)
        evidence = emit('failed', 'failed', 'check_failed', stage, reason)
    results = status_results(evidence)
    for (job, key), current in zip(jobs, running):
        state = evidence[key]
        status_mod.finish_run(root, job, current, state=state, now=datetime.now(timezone.utc),
                              exit_code=0 if state == 'ok' else 1, summary='Planning Studio health check',
                              results=results, next_due_by=None, alert='not_needed')
    return 0 if all(evidence[k] == 'ok' for _, k in jobs) else 1


if __name__ == '__main__':
    host = os.environ.get('MINIMOI_JOBS_HOST', 'ec2')
    default = '/opt/minimoi-staging/data/jobs' if host == 'dev' else '/opt/minimoi/jobs'
    sys.exit(run(Path(os.environ.get('MINIMOI_JOBS_ROOT', default)), host,
                 os.environ.get('MINIMOI_JOBS_REGISTRY')))
