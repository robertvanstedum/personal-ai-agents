"""Current epoch execution and historical readback through real JobStore files."""
from pathlib import Path
from uuid import uuid4
from dataclasses import replace
from unittest.mock import patch
import pytest
import test_coordinator_job_start_postgres as fixture_module
from core.minimoi_actions.installation import AUTHORITY, EpochPin
from core.minimoi_actions.context import ActionContractError
from services.agent_coordinator.job_start_bridge import DUTY, SchedulingFence, rotate_job_start_epoch
from services.agent_coordinator.store import LeaseStore, LeaseLost

pytestmark=pytest.mark.skipif(not fixture_module.DSN,reason='disposable synthetic PostgreSQL required')

@pytest.fixture
def f():
    cls=fixture_module.CoordinatorJobStart
    cls.setUpClass()
    obj=cls('runTest'); ready=False
    try:
        obj.setUp(); ready=True
        obj.sql((Path(__file__).resolve().parents[2]/'core/minimoi_actions/sql/007_installation_authority.sql').read_text())
        obj.sql('TRUNCATE guild.mc_installations CASCADE')
        yield obj
    finally:
        try:
            if ready:
                try: obj.sql('TRUNCATE guild.mc_installations CASCADE')
                finally: obj.tearDown()
        finally: cls.tearDownClass()

def setup_epoch(f,active=True):
    p=EpochPin(f.cfg.installation,f.cfg.environment,str(uuid4()))
    with f.connect() as c:
        AUTHORITY.initialize(c,p)
        if active: AUTHORITY.activate(c,p)
    return p

def store(f,p,gate=None):
    return LeaseStore(f.conn_factory,installation=p.installation,environment=p.environment,instance='epoch-worker',
                     session=str(uuid4()),restore_epoch=p.epoch,mutation_gate_dir=gate or f.cfg.gate_dir,
                     sql_timeout_ms=200,lease_ms=3000)

def epoch_approved(f,p):
    # Stand-in trusted issuer: same approval transaction, original GrantStore.
    from core.minimoi_actions.grants import GrantStore
    original=GrantStore.issue
    def issue(gs,c,g):
        class Original:
            def issue(self,conn,definition): return original(gs,conn,definition)
        return AUTHORITY.issue_grant(c,p,Original(),g)
    with patch.object(GrantStore,'issue',issue): return f.approved()

def test_current_epoch_approval_queues_one_real_job(f):
    p=setup_epoch(f);proposal,op=epoch_approved(f,p); s=store(f,p); t=s.acquire(DUTY)
    assert f.bridge(s,t,2)==1
    assert f.job(op)['state']=='queued'
    assert f.one('SELECT state FROM guild.mc_action_receipts WHERE operation_id=%s',(op,))==('verified',)

def test_old_prepared_does_not_starve_historical_readback_in_quarantine(f):
    stale,stale_op=f.approved()
    proposal,op=f.approved('build');t=f.a.acquire(DUTY);f.bridge.schedule(f.a,t,2)
    handler=f.resolver.handler(f.conn_factory); original=handler.start_build
    def lost(p): original(p); raise OSError('lost response')
    handler.start_build=lost
    handler.recover_job_start_once(proposal,fence=SchedulingFence(f.a,t,f.cfg.principal,proposal,op))
    assert f.job(op) is not None
    f.a.release(t)
    p=setup_epoch(f,False);s=store(f,p);token=s.acquire(DUTY)
    f.sql("UPDATE agent_coordinator.job_start_schedule SET next_attempt_at=clock_timestamp()-interval '1 second'")
    assert f.bridge(s,token,2)==2
    assert f.job(stale_op) is None
    assert f.one('SELECT state FROM guild.mc_action_receipts WHERE operation_id=%s',(op,))==('verified',)

def test_sticky_dispatch_invocation_cannot_bypass_quarantine_after_commit(f):
    p=setup_epoch(f);proposal,op=epoch_approved(f,p);s=store(f,p);t=s.acquire(DUTY)
    f.bridge.schedule(s,t,1); fence=SchedulingFence(s,t,f.cfg.principal,proposal,op)
    with f.connect() as c: fence.check(c)
    # Reproduce the exact fence boundary between dispatch commit and file phase.
    f.sql("UPDATE guild.mc_action_receipts SET state='dispatched' WHERE operation_id=%s",(op,))
    f.sql('UPDATE guild.mc_installations SET active=false')
    with pytest.raises(ActionContractError,match='quarantined'),f.connect() as c: fence.check(c)
    fresh=SchedulingFence(s,t,f.cfg.principal,proposal,op)
    with f.connect() as c: fresh.check(c) # separately admitted readback only
    assert f.job(op) is None

def test_rotation_requires_real_persisted_gate_and_waits_for_writer(f):
    p=setup_epoch(f); s=store(f,p);s.acquire(DUTY);new=replace(p,epoch=str(uuid4()))
    other=Path(f.cfg.gate_dir).parent/'wrong';other.mkdir(mode=0o700)
    wrong=store(f,p,str(other))
    with s.local_gate(DUTY):
        with pytest.raises(LeaseLost,match='gate mismatch'):rotate_job_start_epoch(wrong,new)
        with pytest.raises(TimeoutError):rotate_job_start_epoch(s,new)
        with f.connect() as c:AUTHORITY.check(c,p)
    rotate_job_start_epoch(s,new)
    with pytest.raises(ActionContractError,match='epoch_stale'),f.connect() as c:AUTHORITY.check(c,p)
