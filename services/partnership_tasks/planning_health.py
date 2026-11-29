"""Writer-side reconciliation. Only fixed health codes leave this process; no token or private content."""
from __future__ import annotations
import json
import os
from urllib.request import urlopen
from .planning_studio import from_config


def check():
    try:
        repo = from_config(os.environ.get('PARTNERSHIP_PLANNING_CONFIG'), os.environ.get('PARTNERSHIP_ENVIRONMENT'))
        if repo is None:
            return {'writer': 'failed', 'reconciliation': 'failed', 'code': 'not_configured'}
        evidence = repo.reconcile()
        from .team_repositories import from_config as team_config
        team = team_config(os.environ.get('PARTNERSHIP_REPOSITORIES_CONFIG'), os.environ.get('PARTNERSHIP_ENVIRONMENT'))
        if team is not None:
            for entry in team.entries.values():
                checked = entry['transport'].reconcile(validate_initiatives=False)
                for key in ('writer', 'reconciliation'):
                    if checked[key] != 'ok': evidence[key] = 'failed'

        port = int(os.environ.get('PARTNERSHIP_PORT', '8772'))
        if not 1 <= port <= 65535:
            raise ValueError('port_invalid')
        with urlopen(f'http://127.0.0.1:{port}/healthz', timeout=5) as response:
            if response.status != 200:
                evidence['writer'] = 'failed'
        return {**evidence, 'code': 'checked'}
    except Exception:
        # Health is evidence, not a place to serialize private paths or subprocess errors.
        return {'writer': 'failed', 'reconciliation': 'failed', 'code': 'check_failed'}


if __name__ == '__main__':
    print(json.dumps(check(), sort_keys=True))
