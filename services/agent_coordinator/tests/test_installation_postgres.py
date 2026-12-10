"""Epoch controls against one disposable authoritative PostgreSQL history."""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
import os
from uuid import uuid4
import psycopg2
import pytest
from core.minimoi_actions.installation import AUTHORITY, EpochPin
from core.minimoi_actions.context import ActionContractError
from core.minimoi_actions.grants import GrantStore, GrantDefinition, CapabilityRule
from services.agent_coordinator.store import LeaseStore, LeaseLost

DSN=os.environ.get('COORDINATOR_TEST_DSN')
pytestmark=pytest.mark.skipif(not DSN,reason='private disposable PostgreSQL required')
ROOT=Path(__file__).resolve().parents[3]

@contextmanager
def tx():
    conn=connect()
    try:
        with conn: yield conn
    finally: conn.close()

def connect():
    return psycopg2.connect(DSN,connect_timeout=2,options='-c lock_timeout=200 -c statement_timeout=1000')

@pytest.fixture(autouse=True)
def fixture():
    from psycopg2.extensions import parse_dsn
    cfg=parse_dsn(DSN)
    assert cfg['dbname']=='coordinator_synthetic' and cfg['host'].startswith('/private/tmp/coordinator-pg-')
    with tx() as c,c.cursor() as q:
        q.execute('CREATE SCHEMA IF NOT EXISTS guild')
        for p in ('core/minimoi_actions/sql/004_action_receipts.sql','core/minimoi_actions/sql/005_action_grants.sql',
                  'core/minimoi_actions/sql/007_installation_authority.sql','services/agent_coordinator/sql/001_duty_leases.sql'):
            q.execute((ROOT/p).read_text())
        q.execute('TRUNCATE guild.mc_installations,guild.mc_action_grants,agent_coordinator.duty_leases CASCADE')

def pin(): return EpochPin('synthetic','dev',str(uuid4()))
def installed(active=True):
    p=pin()
    with tx() as c:
        AUTHORITY.initialize(c,p)
        if active: AUTHORITY.activate(c,p)
    return p

def grant():
    return GrantDefinition(str(uuid4()),'owner','dev','conversation',('turn',),('actor',),'policy',
                           'guest.reject',1,('a'*64,),1,datetime.now(timezone.utc)+timedelta(minutes=5))

GRANTS=GrantStore({'guest.reject':CapabilityRule(1,False,True)})

def test_quarantine_current_readback_and_explicit_activation():
    p=installed(False)
    with tx() as c: AUTHORITY.check(c,p)
    with pytest.raises(ActionContractError,match='installation_quarantined'),tx() as c:
        AUTHORITY.issue_grant(c,p,GRANTS,grant())
    with tx() as c: AUTHORITY.activate(c,p); AUTHORITY.check(c,p,execute=True)

def test_rotation_invalidates_pin_grant_and_never_reuses_epoch():
    old=installed(); new=pin(); g=grant()
    with tx() as c: AUTHORITY.issue_grant(c,old,GRANTS,g)
    with tx() as c: AUTHORITY.rotate(c,old,new); AUTHORITY.activate(c,new)
    with pytest.raises(ActionContractError,match='installation_epoch_stale'),tx() as c: AUTHORITY.check(c,old)
    with pytest.raises(ActionContractError,match='grant_epoch'),tx() as c: AUTHORITY.check_grant(c,new,g.grant_id,'owner')
    with pytest.raises(ActionContractError,match='grant_epoch'),tx() as c: AUTHORITY.issue_grant(c,new,GRANTS,g)
    with pytest.raises(psycopg2.IntegrityError),tx() as c: AUTHORITY.rotate(c,new,old)
    with tx() as c: AUTHORITY.check(c,new,execute=True)

def test_unbound_grant_cannot_be_stamped_and_new_issuance_replays():
    p=installed(); g=grant()
    with tx() as c: GRANTS.issue(c,g)
    with pytest.raises(ActionContractError,match='grant_epoch'),tx() as c: AUTHORITY.issue_grant(c,p,GRANTS,g)
    fresh=grant()
    with tx() as c: AUTHORITY.issue_grant(c,p,GRANTS,fresh)
    with tx() as c: AUTHORITY.issue_grant(c,p,GRANTS,fresh)
    with pytest.raises(ActionContractError,match='grant_epoch'),tx() as c: AUTHORITY.check_grant(c,p,fresh.grant_id,'intruder')

def test_borrowed_lock_blocks_rotation_until_admission_commits():
    p=installed(); successor=pin()
    with tx() as held:
        AUTHORITY.check(held,p,execute=True)
        with pytest.raises(psycopg2.errors.LockNotAvailable),tx() as other:
            AUTHORITY.rotate(other,p,successor)
    with tx() as other: AUTHORITY.rotate(other,p,successor)

def test_rollback_does_not_rotate_or_issue():
    p=installed(); successor=pin(); g=grant()
    with pytest.raises(RuntimeError),tx() as c:
        AUTHORITY.issue_grant(c,p,GRANTS,g); AUTHORITY.rotate(c,p,successor); raise RuntimeError('crash')
    with tx() as c,c.cursor() as q:
        AUTHORITY.check(c,p,execute=True)
        q.execute('SELECT count(*) FROM guild.mc_action_grants'); assert q.fetchone()==(0,)

def test_stale_coordinator_cannot_acquire_renew_schedule_or_release():
    p=installed()
    def store(epoch):
        return LeaseStore(connect,installation=p.installation,environment=p.environment,instance='a',
                          session=str(uuid4()),restore_epoch=epoch,sql_timeout_ms=200)
    missing=store(None)
    with pytest.raises(LeaseLost): missing.acquire('recover')
    s=store(p.epoch); token=s.acquire('recover')
    with tx() as c: AUTHORITY.rotate(c,p,pin())
    for call in (lambda:s.acquire('other'),lambda:s.renew(token),lambda:s.release(token),
                 lambda:s.recover_once(token,lambda *args:0,max_items=1)):
        with pytest.raises(ActionContractError,match='installation_epoch_stale'): call()

def test_autocommit_and_wrong_scope_refused():
    c=connect()
    try:
        c.autocommit=True
        with pytest.raises(ValueError): AUTHORITY.initialize(c,pin())
    finally:c.close()
    p=installed()
    with pytest.raises(ValueError),tx() as c: AUTHORITY.rotate(c,p,EpochPin('other','dev',str(uuid4())))

def test_concurrent_legacy_issuance_cannot_be_blessed():
    p=installed(); g=grant()
    with tx() as legacy:
        GRANTS.issue(legacy,g)
        with pytest.raises(psycopg2.errors.LockNotAvailable),tx() as wrapped:
            AUTHORITY.issue_grant(wrapped,p,GRANTS,g)
    with pytest.raises(ActionContractError,match='grant_epoch'),tx() as wrapped:
        AUTHORITY.issue_grant(wrapped,p,GRANTS,g)
    with tx() as c,c.cursor() as q:
        q.execute('SELECT count(*) FROM guild.mc_grant_epochs'); assert q.fetchone()==(0,)
