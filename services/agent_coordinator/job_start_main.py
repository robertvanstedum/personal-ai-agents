"""Disabled-by-default bounded job-start service. No portal startup or executor.

python -m services.agent_coordinator.job_start_main --config /operator/config.json
An explicitly enabled config and previously applied migrations are required.
DSN is supplied by a private operator file, never copied into logs or artifacts.
"""
import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import threading

from .runtime import Coordinator, FencedDispatchDuty
from .job_start_bridge import JobStartBridge, DUTY
from .job_start_resolver import LocalJobResolver, ResolverConfig, bounded_read


@dataclass(frozen=True)
class Connect:
    dsn_file: str
    def __call__(self):
        import psycopg2
        return psycopg2.connect(bounded_read(self.dsn_file,16384).decode().strip(),connect_timeout=2,
            options='-c statement_timeout=1000 -c lock_timeout=1000 -c idle_in_transaction_session_timeout=2000')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--config',required=True)
    args = parser.parse_args()
    config = json.loads(bounded_read(args.config,65536))
    # Disabled exits BEFORE resolving any DSN, store, credentials or policy.
    if config.get('enabled') is not True:
        print('job-start coordinator disabled')
        return 0
    if config.get('old_inline_starts_drained') is not True:
        raise ValueError('old inline starts must be drained before scope registration')
    if not config.get('restore_epoch'):
        raise ValueError('independently pinned restore_epoch required')
    values = dict(config['resolver'])
    values['enabled'] = True
    values['agents'] = tuple(values.get('agents',()))
    cfg = ResolverConfig(**values)
    if not Path(config['dsn_file']).is_absolute():
        raise ValueError('absolute private DSN file required')
    connect = Connect(config['dsn_file'])
    bridge = JobStartBridge(LocalJobResolver(cfg,connect))
    coordinator = Coordinator(connect,installation=cfg.installation,environment=cfg.environment,
        instance=config['instance'], mutation_gate_dir=cfg.gate_dir, restore_epoch=config['restore_epoch'],
        duties=[FencedDispatchDuty(DUTY,bridge,max_items=5,timeout_s=8)],
        lease_ms=15000,sql_timeout_ms=2000,poll_s=1)
    coordinator.run(threading.Event())
    return 0


if __name__=='__main__':
    raise SystemExit(main())
