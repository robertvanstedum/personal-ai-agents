"""Synthetic checks for the Planning health job runner. No docker, git, or credentials."""
from __future__ import annotations
import json
import subprocess
import unittest
from pathlib import Path
from types import SimpleNamespace

from scripts.jobs import planning_health as job


class Job:
    def __init__(self, host='ec2'):
        self.host = host


class Registry:
    DEFAULT_PATH = 'unused'

    def load(self, path, services=False):
        return self

    def get(self, name):
        return Job('ec2')


class Status:
    def __init__(self):
        self.finished = []

    def start_run(self, root, job, run_id, started):
        return {'run': run_id}

    def finish_run(self, root, job, current, **kwargs):
        self.finished.append({'job': job, **kwargs})


def run_with(check):
    status = Status()
    code = job.run(Path('/tmp'), 'ec2', check=check, registry_mod=Registry(), status_mod=status)
    return code, status


class SanitizeTests(unittest.TestCase):
    def test_allowlisted_stage_reason_pass(self):
        out = job.sanitize({'writer': 'failed', 'reconciliation': 'failed', 'code': 'check_failed',
                            'stage': 'receipt', 'reason': 'receipt_missing'})
        self.assertEqual(out['stage'], 'receipt')
        self.assertEqual(out['reason'], 'receipt_missing')

    def test_redacts_arbitrary_stage_reason_and_extra_keys(self):
        out = job.sanitize({
            'writer': 'failed',
            'reconciliation': 'failed',
            'code': 'check_failed',
            'stage': '/opt/minimoi/secrets',
            'reason': 'token=abc host=10.0.0.1',
            'stderr': 'fatal: could not read /home/ubuntu/.git-credentials',
            'token': 'ghp_live',
        })
        dumped = json.dumps(out)
        self.assertNotIn('secrets', dumped)
        self.assertNotIn('token', dumped)
        self.assertNotIn('10.0.0.1', dumped)
        self.assertNotIn('git-credentials', dumped)
        self.assertNotIn('ghp_live', dumped)
        self.assertEqual(out['code'], 'check_failed')
        self.assertNotIn('stage', out)
        self.assertNotIn('reason', out)

    def test_invalid_payload_is_invalid_subprocess_reply(self):
        out = job.sanitize({'writer': 'ok', 'reconciliation': 'ok', 'code': 'exploded', 'detail': 'path'})
        self.assertEqual(out['stage'], 'invalid_subprocess_reply')
        self.assertEqual(out['reason'], 'invalid_reply')
        self.assertNotIn('detail', out)

    def test_mixed_version_without_stage(self):
        out = job.sanitize({'writer': 'ok', 'reconciliation': 'ok', 'code': 'checked'})
        self.assertEqual(out, {'writer': 'ok', 'reconciliation': 'ok', 'code': 'checked'})


class ProbeTests(unittest.TestCase):
    def test_probe_sanitizes_inner_payload(self):
        payload = json.dumps({
            'writer': 'failed', 'reconciliation': 'failed', 'code': 'check_failed',
            'stage': 'catalog', 'reason': 'metadata_invalid',
            'path': '/var/lib/private',
        })
        result = job.probe(runner=lambda *a, **k: SimpleNamespace(returncode=0, stdout=payload))
        self.assertEqual(result['stage'], 'catalog')
        self.assertNotIn('path', result)

    def test_probe_returncode_raises_writer_unavailable(self):
        with self.assertRaises(RuntimeError) as ctx:
            job.probe(runner=lambda *a, **k: SimpleNamespace(returncode=1, stdout=''))
        self.assertEqual(ctx.exception.args, ('writer_unavailable',))

    def test_probe_invalid_json_raises_health_invalid(self):
        with self.assertRaises(ValueError) as ctx:
            job.probe(runner=lambda *a, **k: SimpleNamespace(returncode=0, stdout='not-json /etc/shadow'))
        self.assertEqual(ctx.exception.args, ('health_invalid',))


class RunPropagationTests(unittest.TestCase):
    def test_propagates_allowlisted_stage_to_both_job_results(self):
        def check():
            return {'writer': 'failed', 'reconciliation': 'failed', 'code': 'check_failed',
                    'stage': 'receipt', 'reason': 'receipt_missing'}
        code, status = run_with(check)
        self.assertEqual(code, 1)
        self.assertEqual(len(status.finished), 2)
        for item in status.finished:
            self.assertEqual(item['results']['planning'], 'check_failed')
            self.assertEqual(item['results']['planning_stage'], 'receipt')
            self.assertEqual(item['results']['planning_reason'], 'receipt_missing')
            self.assertEqual(item['state'], 'failed')

    def test_redacts_injected_secrets_from_status_results(self):
        def check():
            return {'writer': 'failed', 'reconciliation': 'failed', 'code': 'check_failed',
                    'stage': 'https://example.internal/repo.git',
                    'reason': 'Authorization: Bearer ghp_secret',
                    'stderr': 'could not read /root/.ssh/id_rsa'}
        code, status = run_with(check)
        self.assertEqual(code, 1)
        for item in status.finished:
            dumped = json.dumps(item['results'])
            self.assertEqual(item['results'], {'planning': 'check_failed'})
            self.assertNotIn('ghp_secret', dumped)
            self.assertNotIn('id_rsa', dumped)
            self.assertNotIn('example.internal', dumped)

    def test_timeout_exception_classified(self):
        def check():
            raise subprocess.TimeoutExpired(cmd='docker', timeout=240)
        code, status = run_with(check)
        self.assertEqual(code, 1)
        for item in status.finished:
            self.assertEqual(item['results']['planning_stage'], 'timeout')
            self.assertEqual(item['results']['planning_reason'], 'timeout')

    def test_writer_unavailable_classified(self):
        def check():
            raise RuntimeError('writer_unavailable')
        _, status = run_with(check)
        results = status.finished[0]['results']
        self.assertEqual(results['planning_stage'], 'invalid_subprocess_reply')
        self.assertEqual(results['planning_reason'], 'writer_unavailable')

    def test_health_invalid_classified(self):
        def check():
            raise ValueError('health_invalid')
        _, status = run_with(check)
        results = status.finished[0]['results']
        self.assertEqual(results['planning_stage'], 'invalid_subprocess_reply')
        self.assertEqual(results['planning_reason'], 'invalid_reply')

    def test_unknown_exception_redacted(self):
        def check():
            raise RuntimeError('fatal: repository /opt/secret/planning.git')
        _, status = run_with(check)
        for item in status.finished:
            dumped = json.dumps(item['results'])
            self.assertNotIn('/opt/secret', dumped)
            self.assertNotIn('planning.git', dumped)
            self.assertEqual(item['results']['planning'], 'check_failed')
            self.assertNotIn('planning_stage', item['results'])
            self.assertEqual(item['results']['planning_reason'], 'check_failed')

    def test_success_omits_stage_keys(self):
        def check():
            return {'writer': 'ok', 'reconciliation': 'ok', 'code': 'checked'}
        code, status = run_with(check)
        self.assertEqual(code, 0)
        for item in status.finished:
            self.assertEqual(item['state'], 'ok')
            self.assertEqual(item['results'], {'planning': 'checked'})
            self.assertEqual(item['exit_code'], 0)


if __name__ == '__main__':
    unittest.main()
