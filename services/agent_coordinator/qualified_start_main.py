"""Disabled operator-configured qualified held-job recovery, no HTTP/provider.

python -m services.agent_coordinator.qualified_start_main --config /private/config.json
The config is trusted operator input. Never pass a request/worker document here.
"""
import argparse
from dataclasses import dataclass
from pathlib import Path
import threading

from core.mc_tools.qualified_admission import AdmissionTarget
from core.minimoi_actions.installation import EpochPin
from services.partnership_tasks.journal import Journal
from services.partnership_tasks.service import RESULT,DIRS,_now
from .installed_admission import (private_json,Requirement,StoredQualifications,
    CredentialFile,PrivateCredentials,CurrentPolicy)
from .task_admission import CanonicalTaskAdmissions,TaskJobMapping,QualifiedJobResolver
from .job_start_resolver import ResolverConfig,LocalJobResolver
from .job_start_bridge import JobStartBridge,DUTY
from .runtime import Coordinator,FencedDispatchDuty


@dataclass(frozen=True)
class PrivateConnect:
    path: str
    def __call__(self):
        import psycopg2
        data=private_json(self.path,16384)
        if set(data)!={'dsn'} or not isinstance(data['dsn'],str):raise ValueError('private DSN required')
        return psycopg2.connect(data['dsn'],connect_timeout=2,
            options='-c statement_timeout=1000 -c lock_timeout=1000 -c idle_in_transaction_session_timeout=2000')


def load_runtime(path):
    """Return None while disabled; no DSN, journal, policy, identity or epoch IO."""
    c=private_json(path)
    if c.get('enabled') is not True:return None
    required={'enabled','old_inline_starts_drained','restore_epoch','resolver','instance',
              'dsn_file','task_root','mappings','requirements','credential_files'}
    if set(c)!=required or c['old_inline_starts_drained'] is not True:
        raise ValueError('explicit drained qualified configuration required')
    values=dict(c['resolver']);values['enabled']=True;values['agents']=tuple(values.get('agents',()))
    cfg=ResolverConfig(**values)
    pin=EpochPin(cfg.installation,cfg.environment,c['restore_epoch'])
    mappings=tuple(TaskJobMapping(AdmissionTarget(**m['target']),m['control_version'],m['data_scope']) for m in c['mappings'])
    if not mappings:raise ValueError('trusted exact mapping required')
    requirements=StoredQualifications(tuple(Requirement(**r) for r in c['requirements']))
    files=tuple(CredentialFile(**f) for f in c['credential_files'])
    keys={(m.target.proposal_id,mode) for m in mappings for mode in ('execute','reconcile')}
    if ({(r.proposal_id,r.mode) for r in requirements.requirements}!=keys
            or len(files)!=len(keys) or {(f.proposal_id,f.mode) for f in files}!=keys):
        raise ValueError('both exact role requirements and credential references required')
    for name in (c['dsn_file'],c['task_root'],*(f.path for f in files)):
        if not Path(name).is_absolute():raise ValueError('absolute operator path required')
    if not (Path(c['task_root'])/'journal/.lock').is_file():
        raise ValueError('existing canonical task journal required')
    connect=PrivateConnect(c['dsn_file'])
    journal=Journal(c['task_root'],result_schema=RESULT,clock=_now,doc_dirs=tuple(DIRS.values()))
    admissions=CanonicalTaskAdmissions(pin=pin,principal=cfg.principal,journal=journal,mappings=mappings,
        credentials=PrivateCredentials(pin,files),policy=CurrentPolicy(cfg.policy_path,cfg.authority_path,cfg.environment),qualified=requirements)
    resolver=QualifiedJobResolver(LocalJobResolver(cfg,connect),admissions)
    bridge=JobStartBridge(resolver)
    return Coordinator(connect,installation=cfg.installation,environment=cfg.environment,
        instance=c['instance'],mutation_gate_dir=cfg.gate_dir,restore_epoch=pin.epoch,
        duties=[FencedDispatchDuty(DUTY,bridge,max_items=1,timeout_s=8)],
        lease_ms=15000,sql_timeout_ms=2000,poll_s=1)


def main(argv=None):
    parser=argparse.ArgumentParser();parser.add_argument('--config',required=True)
    parser.add_argument('--once',action='store_true');args=parser.parse_args(argv)
    coordinator=load_runtime(args.config)
    if coordinator is None:
        print('qualified job-start coordinator disabled');return 0
    stop=threading.Event()
    if args.once:
        try:statuses=coordinator.tick(stop)
        finally:coordinator.shutdown()
        return 0 if all(v in ('ok','busy') for v in statuses.values()) else 1
    coordinator.run(stop);return 0


if __name__=='__main__':raise SystemExit(main())
