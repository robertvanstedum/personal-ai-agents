"""Writer-side reconciliation. Only fixed health codes leave this process; no token or private content."""
from __future__ import annotations
import json
import os
import socket
from urllib.error import HTTPError, URLError
from urllib.request import urlopen
from .planning_studio import from_config

# Mixed-version callers accept only these three `code` values; one that does not know a stage or reason drops it.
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
    'history_incomplete',
    'repairing',
    'repair_failed',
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
# Exact exception.args[0] constants only. Never pass through str(exc).
EXCEPTION_MAP = {
    'invalid Planning Studio configuration': ('configuration', 'invalid_configuration'),
    'invalid Planning Studio destination binding': ('configuration', 'invalid_configuration'),
    'invalid branch': ('configuration', 'invalid_configuration'),
    'planning_credential_unavailable': ('configuration', 'credential_unavailable'),
    'port_invalid': ('health', 'port_invalid'),
    'planning_private_destination_unverified': ('repository_verification', 'destination_unverified'),
    'planning_repository_unavailable': ('refresh', 'repository_unavailable'),
    'planning_git_failed': ('refresh', 'git_failed'),
    'planning_history_incomplete': ('refresh', 'history_incomplete'),
    'planning_history_repairing': ('refresh', 'repairing'),
    'planning_history_repair_failed': ('refresh', 'repair_failed'),
    'planning_head_invalid': ('refresh', 'head_invalid'),
    'planning_metadata_invalid': ('catalog', 'metadata_invalid'),
    'planning_duplicate_canonical_id': ('catalog', 'duplicate_canonical_id'),
    'planning_not_regular_file': ('catalog', 'not_regular_file'),
    'planning_file_too_large': ('catalog', 'file_too_large'),
    'planning_receipt_missing': ('receipt', 'receipt_missing'),
    'planning_receipt_invalid': ('receipt', 'receipt_invalid'),
    'planning_receipt_evidence_missing': ('receipt', 'receipt_evidence_missing'),
    'planning_receipt_readback_failed': ('receipt', 'receipt_readback_failed'),
    'planning_health_ledger_unreadable': ('receipt', 'ledger_unreadable'),
    'invalid team repository configuration': ('team', 'invalid_configuration'),
    'invalid repository entry': ('team', 'invalid_configuration'),
    'invalid repository alias': ('team', 'invalid_configuration'),
    'invalid repository mode': ('team', 'invalid_configuration'),
    'public repository writes prohibited': ('team', 'invalid_configuration'),
    'repository owner or environment mismatch': ('team', 'invalid_configuration'),
    'writer_unavailable': ('invalid_subprocess_reply', 'writer_unavailable'),
    'health_invalid': ('invalid_subprocess_reply', 'invalid_reply'),
}


def _is_timeout(exc):
    if isinstance(exc, TimeoutError):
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
        stage = force_stage if force_stage in STAGES else (default_stage if default_stage in STAGES else 'configuration')
        return _pin(stage, 'invalid_configuration')
    if isinstance(exc, UnicodeError) and not isinstance(exc, TimeoutError):
        stage = force_stage if force_stage in STAGES else (default_stage if default_stage in STAGES else 'configuration')
        return _pin(stage, 'invalid_configuration')
    if isinstance(exc, OSError) and not isinstance(exc, TimeoutError):
        stage = force_stage if force_stage in STAGES else default_stage
        if stage == 'configuration':
            return _pin(stage, 'invalid_configuration')
        if stage == 'health':
            return _pin(stage, 'health_unreachable')
        return _pin(stage if stage in STAGES else None, 'check_failed')
    if isinstance(exc, URLError):
        stage = force_stage if force_stage in STAGES else 'health'
        return _pin(stage, 'health_unreachable' if stage == 'health' else 'check_failed')
    stage = force_stage if force_stage in STAGES else default_stage
    return _pin(stage if stage in STAGES else None, 'check_failed')


def emit(writer, reconciliation, code, stage=None, reason=None, unresolved=None):
    out = {
        'writer': writer if writer in HEALTH else 'failed',
        'reconciliation': reconciliation if reconciliation in HEALTH else 'failed',
        'code': code if code in CODES else 'check_failed',
    }
    if type(unresolved) is int:
        out['unresolved'] = unresolved
    if stage in STAGES:
        out['stage'] = stage
    if reason in REASONS:
        out['reason'] = reason
    return out


def check(*, studio_from_config=None, team_from_config=None, opener=None, environ=None):
    opener = opener or urlopen
    environ = environ or os.environ
    try:
        if studio_from_config is None:
            studio_from_config = from_config
        repo = studio_from_config(environ.get('PARTNERSHIP_PLANNING_CONFIG'), environ.get('PARTNERSHIP_ENVIRONMENT'))
        if repo is None:
            return emit('failed', 'failed', 'not_configured', 'configuration', 'not_configured')
    except Exception as exc:
        stage, reason = classify(exc, default_stage='configuration')
        return emit('failed', 'failed', 'check_failed', stage, reason)

    try:
        raw = repo.reconcile()
        if not isinstance(raw, dict) or raw.get('writer') not in HEALTH or raw.get('reconciliation') not in HEALTH:
            return emit('failed', 'failed', 'check_failed', None, 'check_failed')
        evidence = dict(raw)
    except Exception as exc:
        stage, reason = classify(exc)
        return emit('failed', 'failed', 'check_failed', stage, reason)

    try:
        if team_from_config is None:
            from .team_repositories import from_config as team_from_config
        team = team_from_config(environ.get('PARTNERSHIP_REPOSITORIES_CONFIG'), environ.get('PARTNERSHIP_ENVIRONMENT'))
        if team is not None:
            team_failed = False
            for entry in team.entries.values():
                checked = entry['transport'].reconcile(validate_initiatives=False)
                for key in ('writer', 'reconciliation'):
                    if checked[key] != 'ok':
                        evidence[key] = 'failed'
                        team_failed = True
            if team_failed and evidence.get('stage') not in STAGES:
                evidence['stage'] = 'team'
                evidence['reason'] = 'team_unresolved'
    except Exception as exc:
        stage, reason = classify(exc, force_stage='team')
        return emit('failed', 'failed', 'check_failed', stage, reason, evidence.get('unresolved'))

    try:
        port = int(environ.get('PARTNERSHIP_PORT', '8772'))
        if not 1 <= port <= 65535:
            raise ValueError('port_invalid')
        http_status = None
        try:
            with opener(f'http://127.0.0.1:{port}/healthz', timeout=5) as response:
                http_status = getattr(response, 'status', None)
                if http_status is None:
                    http_status = getattr(response, 'code', None)
        except HTTPError as exc:
            http_status = getattr(exc, 'code', None)
        if http_status != 200:
            evidence['writer'] = 'failed'
            if evidence.get('stage') not in STAGES:
                evidence['stage'] = 'health'
                evidence['reason'] = 'health_failed'
        return emit(evidence.get('writer'), evidence.get('reconciliation'), 'checked',
                    evidence.get('stage'), evidence.get('reason'), evidence.get('unresolved'))
    except Exception as exc:
        stage, reason = classify(exc, force_stage='health')
        return emit('failed', evidence.get('reconciliation'), 'check_failed', stage, reason,
                    evidence.get('unresolved'))


if __name__ == '__main__':
    print(json.dumps(check(), sort_keys=True))
