"""Two real coordinators, real PostgreSQL authority and real local JobStore files."""
from dataclasses import replace
import functools
import json
import multiprocessing as mp
import os
from pathlib import Path
import signal
import threading
import time
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg2
from test_tool_path_postgres import Base, DSN, OWNER, session_key, MIGRATIONS
from core.mc_tools.proposals import ToolProposals
from core.mc_tools import effects, job_starts
from services.agent_coordinator.store import LeaseStore, LeaseLost
from services.agent_coordinator.runtime import Coordinator, FencedDispatchDuty
from services.agent_coordinator.job_start_bridge import JobStartBridge, SchedulingFence, DUTY
from services.agent_coordinator.job_start_resolver import LocalJobResolver, ResolverConfig
from minimoi_portal.guild_ui.jobs import JobStore

CID='c-0123456789ab'


def connect(dsn):
    return psycopg2.connect(dsn,connect_timeout=2,options='-c statement_timeout=2000 -c lock_timeout=1000')


def make_store(cfg, instance, lease_ms=3000, sql_timeout_ms=None):
    """A lease store on the test database. Its SQL bound is also the fenced transaction's idle-in-transaction limit:
    PostgreSQL ends the session of a writer that pauses that long between two statements (by default 1 s here, as in
    the coordinator). A test that does not measure that limit passes a wider one, so a stalled runner cannot trip it."""
    return LeaseStore(functools.partial(connect,DSN),installation=cfg.installation,environment=cfg.environment,
        instance=instance,session=str(uuid4()),lease_ms=lease_ms,
        sql_timeout_ms=min(1000,lease_ms) if sql_timeout_ms is None else sql_timeout_ms,mutation_gate_dir=cfg.gate_dir)


def coordinator(dsn,cfg,name,stop):
    factory=functools.partial(connect,dsn)
    bridge=JobStartBridge(LocalJobResolver(cfg,factory),retry_seconds=.1)
    # The batch watchdog counts the batch process's own start (spawn and imports), which takes seconds on a loaded
    # runner. A batch cut off after claiming a receipt leaves it claimed for 30 s, longer than the test waits.
    c=Coordinator(factory,installation=cfg.installation,environment=cfg.environment,instance=name,
        duties=[FencedDispatchDuty(DUTY,bridge,max_items=2,timeout_s=5)],
        lease_ms=6000,sql_timeout_ms=1000,poll_s=.1,mutation_gate_dir=cfg.gate_dir)
    c.run(stop)


def wait_for(fn,seconds=10):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        if fn():
            return
        time.sleep(.03)
    raise AssertionError('bounded integration wait expired')


def suspended_mutation(dsn,cfg,store,token,proposal,operation,entered,pid):
    # Stop AFTER the last authority check and BEFORE the file's durable write.
    # Simulate PostgreSQL session loss independently while OS lock remains held.
    from minimoi_portal.guild_ui.jobs import JobStore
    resolver=LocalJobResolver(cfg,functools.partial(connect,dsn))
    handler=resolver.handler(functools.partial(connect,dsn))
    original=JobStore._write
    def suspend(self,cid,jid,job):
        entered.set()
        os.kill(os.getpid(),signal.SIGSTOP)
        return original(self,cid,jid,job)
    original_connect=handler._connect
    def tracked_connect():
        conn=original_connect()
        pid.value=conn.get_backend_pid()
        return conn
    handler._connect=tracked_connect
    with patch.object(JobStore,'_write',suspend):
        try:
            handler.recover_job_start_once(proposal,fence=SchedulingFence(store,token,cfg.principal,proposal,operation))
        except Exception:
            pass


def crash_after_file_write(dsn,cfg,store,token,proposal,operation):
    from minimoi_portal.guild_ui.jobs import JobStore
    factory=functools.partial(connect,dsn)
    handler=LocalJobResolver(cfg,factory).handler(factory)
    original=JobStore._write
    def crash(self,cid,jid,job):
        original(self,cid,jid,job)
        os._exit(79)
    with patch.object(JobStore,'_write',crash):
        handler.recover_job_start_once(proposal,fence=SchedulingFence(store,token,cfg.principal,proposal,operation))


@unittest.skipUnless(DSN,'requires disposable MC_BINDING_TEST_DSN')
class CoordinatorJobStart(Base,unittest.TestCase):
    migrations=MIGRATIONS+('minimoi_portal/guild_ui/sql/001_floor_b1.sql',
        'services/agent_coordinator/sql/001_duty_leases.sql','services/agent_coordinator/sql/002_job_start_schedule.sql')

    def setUp(self):
        super().setUp()
        self.sql('TRUNCATE agent_coordinator.job_start_schedule,agent_coordinator.job_start_scopes,agent_coordinator.duty_leases,guild.floor_messages CASCADE')
        root=Path(self.tmp.name).resolve()
        (root/'gates').mkdir(mode=0o700)
        (root/'guild'/'conversations').mkdir(parents=True)
        self.cfg=ResolverConfig('synthetic-install','dev',OWNER,str(root/'guild'),str(root/'gates'),
            str(root/'policy.json'),str(root/'authority.json'),enabled=True,agents=('claude-code',),build_enabled=True,
            artifact_root=str(root/'artifacts'))
        self.conn_factory=functools.partial(connect,DSN)
        self.resolver=LocalJobResolver(self.cfg,self.conn_factory)
        self.bridge=JobStartBridge(self.resolver,retry_seconds=.1)
        self.a,self.b=make_store(self.cfg,'a'),make_store(self.cfg,'b')
        self.conv={'id':CID,'principal':OWNER,'notes_floor':'shop-floor/'+CID}
        (root/'guild'/'conversations'/f'{CID}.json').write_text(json.dumps(self.conv))

    def tearDown(self):
        self.sql('TRUNCATE agent_coordinator.job_start_schedule,agent_coordinator.job_start_scopes,agent_coordinator.duty_leases')
        super().tearDown()

    def sql(self,q,p=()):
        with self.connect() as conn,conn.cursor() as cur:
            cur.execute(q,p)
            return cur.fetchall() if cur.description else None

    def approved(self,kind='research'):
        note='request-'+str(uuid4())
        self.ledger_id=self.claim(note,conv=CID)
        self.bind(self.ledger_id,note,conv=CID)
        self.run=self.runs[self.ledger_id]
        self.sql("INSERT INTO guild.floor_messages(floor,request_id,author,author_kind,author_label,text,record_mode,created_at) VALUES (%s,%s,%s,'owner','Owner','Synthetic approved work','on_record',clock_timestamp())",('shop-floor/'+CID,note,OWNER))
        args={'agent':'claude-code','title':'Synthetic work'}
        if kind=='build':
            from core.work_artifacts import Store,Binding
            from types import SimpleNamespace
            self.artifacts=Store(self.cfg.artifact_root,Binding(OWNER,'dev','shared','mc','synthetic-source'),validate_source=lambda b:None)
            self.design=self.artifacts.save(artifact_id=None,expected_revision=0,title='Synthetic design',content='Build a synthetic fixture.',unresolved=[],operation_id=str(uuid4()))
            self.service.tasks=SimpleNamespace(read_design=self.artifacts.read)
            args.update(design_artifact_id=self.design['artifact_id'],design_revision=1)
        offered=self.call('minimoi_delegate_'+kind,args,key=session_key(CID))
        self.assertEqual(offered['status'],'needs_confirmation',offered)
        proposal,operation=self.one('SELECT proposal_id::text,operation_id::text FROM guild.mc_tool_proposals ORDER BY created_at DESC LIMIT 1')
        handler=self.resolver.handler(self.conn_factory)
        # Save the genuine approval/prepared receipt, stopping before any dispatch.
        with patch.object(handler,'recover_job_start_once',return_value={'operation':{'state':'saved'}}):
            handler._confirm(CID,'confirm-'+note,offered['data']['code'])
        return proposal,operation

    def job(self,operation):
        return JobStore(self.cfg.guild_dir).get(CID,job_starts.job_id({'operation_id':operation}))

    def test_approved_prepared_scheduled_and_real_job_receipt(self):
        proposal,op=self.approved()
        token=self.a.acquire(DUTY)
        self.assertEqual(self.bridge(self.a,token,2),1)
        self.assertEqual(self.job(op)['state'],'queued')
        self.assertTrue(self.job(op)['execution_hold'])
        self.assertEqual(self.one('SELECT state FROM guild.mc_action_receipts WHERE operation_id=%s',(op,))[0],'verified')
        self.assertEqual(self.one('SELECT operation_id::text,generation FROM agent_coordinator.job_start_schedule'),(op,1))
        self.resolver._manager().tick() # execution-held queued work never reaches a relay
        self.assertEqual(self.job(op)['state'],'queued')
        self.assertEqual(self.resolver.handler(self.conn_factory).recover_job_start_once(proposal)['operation']['state'],'verified')

    def test_two_coordinator_processes_and_owner_kill_takeover(self):
        _proposal,op=self.approved()
        ctx=mp.get_context('spawn'); stops=[ctx.Event(),ctx.Event()]
        procs=[ctx.Process(target=coordinator,args=(DSN,self.cfg,n,s)) for n,s in zip(('a','b'),stops)]
        try:
            for p in procs:p.start()
            wait_for(lambda:self.job(op) is not None,seconds=30)
            wait_for(lambda:self.one('SELECT state FROM guild.mc_action_receipts WHERE operation_id=%s',(op,))[0]=='verified',seconds=30)
            owner,generation=self.one('SELECT instance,generation FROM agent_coordinator.duty_leases WHERE duty=%s',(DUTY,))
            index=('a','b').index(owner)
            procs[index].kill();procs[index].join(3)
            _proposal,second=self.approved()
            wait_for(lambda:self.job(second) is not None,seconds=30)
            wait_for(lambda:self.one('SELECT state FROM guild.mc_action_receipts WHERE operation_id=%s',(second,))[0]=='verified',seconds=30)
            newowner,newgen=self.one('SELECT instance,generation FROM agent_coordinator.duty_leases WHERE duty=%s',(DUTY,))
            self.assertNotEqual(newowner,owner);self.assertGreater(newgen,generation)
            self.assertEqual(len(list((Path(self.cfg.guild_dir)/'jobs'/CID).glob('j-*.json'))),2)
        finally:
            for proc,stop in zip(procs,stops):
                if proc.is_alive():stop.set()
            for p in procs:
                p.join(5)
                if p.is_alive():p.kill();p.join(3)

    def test_takeover_rejects_old_scheduling_reference_before_mutation(self):
        # Decided by generation, never by time: the old lease is released, not left to run out. So these stores get a
        # wide SQL bound. Under the default 1 s, a pause of a second between two statements of the new owner's start
        # ends its session, and the single attempt made here fails with "connection already closed".
        self.a,self.b=(make_store(self.cfg,name,lease_ms=60000,sql_timeout_ms=15000) for name in 'ab')
        proposal,op=self.approved();old=self.a.acquire(DUTY)
        self.bridge.schedule(self.a,old,1)
        self.a.release(old);new=self.b.acquire(DUTY)
        fence=SchedulingFence(self.a,old,OWNER,proposal,op)
        with self.assertRaises(LeaseLost):self.resolver.handler(self.conn_factory).recover_job_start_once(proposal,fence=fence)
        self.assertIsNone(self.job(op))
        time.sleep(.12)
        self.bridge(self.b,new,1)
        self.assertIsNotNone(self.job(op))

    def test_suspended_stale_writer_and_database_loss_block_takeover_until_contained(self):
        proposal,op=self.approved();old=self.a.acquire(DUTY)
        self.bridge.schedule(self.a,old,1)
        ctx=mp.get_context('spawn'); entered=ctx.Event();pid=ctx.Value('i',0)
        p=ctx.Process(target=suspended_mutation,args=(DSN,self.cfg,self.a,old,proposal,op,entered,pid))
        try:
            p.start();self.assertTrue(entered.wait(6))
            self.sql('SELECT pg_terminate_backend(%s)',(pid.value,))
            self.sql("UPDATE agent_coordinator.duty_leases SET expires_at=clock_timestamp()-interval '1 second'")
            with self.assertRaises(TimeoutError):self.b.acquire(DUTY)
            self.assertEqual(self.one('SELECT generation FROM agent_coordinator.duty_leases')[0],old.generation)
            self.assertIsNone(self.job(op))
            p.kill();p.join(3) # containment, never lock stealing
            new=self.b.acquire(DUTY)
            self.assertGreater(new.generation,old.generation)
            self.sql("UPDATE guild.mc_action_receipts SET lease_until=clock_timestamp()-interval '1 second' WHERE operation_id=%s",(op,))
            time.sleep(.12);self.bridge(self.b,new,1)
            self.assertIsNone(self.job(op))
            self.assertEqual(self.one('SELECT state FROM guild.mc_action_receipts WHERE operation_id=%s',(op,))[0],'unknown')
        finally:
            if p.is_alive():p.kill()
            p.join(3)

    def test_stop_before_recovery_and_scope_conflict(self):
        proposal,op=self.approved();token=self.a.acquire(DUTY)
        self.bridge.schedule(self.a,token,1)
        with self.connect() as conn:effects.RECEIPTS.cancel(conn,OWNER,'dev',op)
        time.sleep(.12);self.bridge(self.a,token,1)
        self.assertIsNone(self.job(op))
        wrong=replace(self.cfg,installation='other-install')
        s=make_store(wrong,'other'); t=s.acquire(DUTY)
        with self.assertRaises(LeaseLost):JobStartBridge(LocalJobResolver(wrong,self.conn_factory)).schedule(s,t,1)

    def test_original_portal_confirmation_is_saved_only_after_registration(self):
        token=self.a.acquire(DUTY)
        self.bridge.schedule(self.a,token,1) # registers scope even without work
        proposal,op=self.approved()
        handler=self.resolver.handler(self.conn_factory)
        turn=self.one('SELECT confirm_turn_id FROM guild.mc_tool_proposals WHERE proposal_id=%s',(proposal,))[0]
        self.assertEqual(handler._confirm(CID,turn)['operation']['state'],'saved')
        self.assertIsNone(self.job(op))
        self.bridge(self.a,token,1)
        self.assertIsNotNone(self.job(op))

    def test_lost_response_and_exact_design_readback(self):
        proposal,op=self.approved('build');token=self.a.acquire(DUTY)
        self.bridge.schedule(self.a,token,1)
        handler=self.resolver.handler(self.conn_factory);original=handler.start_build
        def lost(p):
            original(p)
            raise OSError('synthetic acknowledgment loss')
        handler.start_build=lost
        fence=SchedulingFence(self.a,token,OWNER,proposal,op)
        self.assertEqual(handler.recover_job_start_once(proposal,fence=fence)['operation']['state'],'unknown')
        job=self.job(op);self.assertEqual(job['design_revision'],1)
        self.assertIn('Build a synthetic fixture.',JobStore(self.cfg.guild_dir).read_brief(CID,job['id']))
        self.a.release(token);replacement=self.b.acquire(DUTY)
        time.sleep(.12);self.bridge(self.b,replacement,1)
        self.assertEqual(self.one('SELECT state FROM guild.mc_action_receipts WHERE operation_id=%s',(op,))[0],'verified')
        self.assertEqual(self.job(op)['id'],job['id'])

    def test_changed_design_after_approval_starts_nothing(self):
        _proposal,op=self.approved('build')
        self.artifacts.save(artifact_id=self.design['artifact_id'],expected_revision=1,title='New design',content='Different work.',unresolved=[],operation_id=str(uuid4()))
        token=self.a.acquire(DUTY);self.bridge(self.a,token,1)
        self.assertIsNone(self.job(op))
        self.assertEqual(self.one('SELECT state FROM guild.mc_action_receipts WHERE operation_id=%s',(op,))[0],'failed')

    def test_file_and_batch_bounds_and_wrong_gate_refuse(self):
        _proposal,op=self.approved();token=self.a.acquire(DUTY)
        with self.assertRaises(ValueError):self.bridge.schedule(self.a,token,51)
        other=Path(self.tmp.name).resolve()/'other-gate';other.mkdir(mode=0o700)
        wrong=make_store(replace(self.cfg,gate_dir=str(other)),'b')
        with self.assertRaises(LeaseLost):wrong.acquire(DUTY)
        self.bridge.schedule(self.a,token,1)
        path=Path(self.cfg.guild_dir)/'conversations'/f'{CID}.json'
        path.write_text('x'*(256*1024+1))
        time.sleep(.12);self.bridge(self.a,token,1)
        self.assertIsNone(self.job(op))

    def test_process_death_after_real_job_fsync_then_takeover_reconciles(self):
        proposal,op=self.approved();token=self.a.acquire(DUTY)
        self.bridge.schedule(self.a,token,1)
        ctx=mp.get_context('spawn')
        p=ctx.Process(target=crash_after_file_write,args=(DSN,self.cfg,self.a,token,proposal,op))
        try:
            p.start();p.join(6)
            self.assertEqual(p.exitcode,79)
            self.assertIsNotNone(self.job(op))
            self.assertEqual(self.one('SELECT state FROM guild.mc_action_receipts WHERE operation_id=%s',(op,))[0],'dispatched')
            self.a.release(token);new=self.b.acquire(DUTY)
            self.sql("UPDATE guild.mc_action_receipts SET lease_until=clock_timestamp()-interval '1 second' WHERE operation_id=%s",(op,))
            time.sleep(.12);self.bridge(self.b,new,1)
            self.assertEqual(self.one('SELECT state FROM guild.mc_action_receipts WHERE operation_id=%s',(op,))[0],'verified')
            self.assertEqual(len(list((Path(self.cfg.guild_dir)/'jobs'/CID).glob('j-*.json'))),1)
        finally:
            if p.is_alive():p.kill();p.join(3)

    def test_canonical_design_writer_waits_until_job_is_admitted(self):
        proposal,op=self.approved('build');token=self.a.acquire(DUTY)
        from services.agent_coordinator.job_start_resolver import BoundedJobStore
        entered,done=threading.Event(),threading.Event()
        failures=[];threads=[]
        def writer():
            try:
                entered.set()
                self.artifacts.save(artifact_id=self.design['artifact_id'],expected_revision=1,
                    title='Later design',content='Later work.',unresolved=[],operation_id=str(uuid4()))
                done.set()
            except Exception as exc:failures.append(exc)
        original=BoundedJobStore.create
        def create(store,*a,**kw):
            thread=threading.Thread(target=writer);threads.append(thread);thread.start()
            self.assertTrue(entered.wait(1))
            self.assertFalse(done.wait(.05))
            return original(store,*a,**kw)
        with patch.object(BoundedJobStore,'create',create):self.bridge(self.a,token,1)
        for t in threads:t.join(3)
        self.assertFalse(failures);self.assertTrue(done.is_set())
        self.assertEqual(self.job(op)['design_revision'],1)
        self.assertEqual(self.artifacts.read(self.design['artifact_id'])['revision'],2)

    def test_registered_scope_reports_cancelled_instead_of_promising_start(self):
        proposal,op=self.approved();token=self.a.acquire(DUTY)
        self.bridge.schedule(self.a,token,1)
        with self.connect() as conn:effects.RECEIPTS.cancel(conn,OWNER,'dev',op)
        handler=self.resolver.handler(self.conn_factory)
        turn=self.one('SELECT confirm_turn_id FROM guild.mc_tool_proposals WHERE proposal_id=%s',(proposal,))[0]
        self.assertEqual(handler._confirm(CID,turn)['operation']['state'],'cancelled')
        self.assertIsNone(self.job(op))
