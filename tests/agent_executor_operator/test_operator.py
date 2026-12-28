"""Durable synthetic engine only. No Docker, network, credentials or providers."""
import base64
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime,timedelta,timezone
import hashlib
import json
import multiprocessing
import os
import signal
import sqlite3
import time
from uuid import uuid4

import pytest

from services.agent_executor_operator.core import Operator
from services.agent_executor_operator.profile import Profile
from services.agent_executor_operator.store import Store
from services.agent_executor_operator.watchdog import run


def contracts():
    # Integration tests exercise the actual current repository contract.
    from core.mc_delegation_runner import container_backend
    return container_backend


class Clock:
    def __init__(self,boot):self.boot_id=boot;self.offset=0
    def now(self):return datetime.now(timezone.utc)+timedelta(seconds=self.offset)
    def monotonic_ns(self):return time.monotonic_ns()+int(self.offset*1e9)


def qualified(profile,intent):return True # TEST ONLY independent synthetic evidence


class Engine:
    def __init__(self,path):
        self.path=str(path);self.lose_create=False;self.lose_start=False;self.bad_stop=False
        with sqlite3.connect(self.path,timeout=5) as c:
            c.execute('CREATE TABLE IF NOT EXISTS containers (id TEXT PRIMARY KEY,name TEXT UNIQUE,body TEXT)')
    def create(self,plan):
        cid=hashlib.sha256(plan['name'].encode()).hexdigest()
        info=dict(id=cid,spec=plan,stopped=False,exit_code=None,descendants_empty=False,starts=0,stdout='',stderr='',complete=False,truncated=False)
        with sqlite3.connect(self.path,timeout=5) as c:c.execute('INSERT INTO containers VALUES (?,?,?)',(cid,plan['name'],json.dumps(info)))
        if self.lose_create:raise OSError('synthetic acknowledgment loss')
        return cid
    def find(self,name):
        with sqlite3.connect(self.path,timeout=5) as c:
            row=c.execute('SELECT body FROM containers WHERE name=?',(name,)).fetchone()
            return json.loads(row[0]) if row else None
    def inspect(self,cid):
        with sqlite3.connect(self.path,timeout=5) as c:
            row=c.execute('SELECT body FROM containers WHERE id=?',(cid,)).fetchone()
            if row is None:raise OSError('missing synthetic identity')
            return json.loads(row[0])
    def change(self,cid,fn):
        with sqlite3.connect(self.path,timeout=5) as c:
            c.execute('BEGIN IMMEDIATE');row=c.execute('SELECT body FROM containers WHERE id=?',(cid,)).fetchone()
            body=json.loads(row[0]);fn(body);c.execute('UPDATE containers SET body=? WHERE id=?',(json.dumps(body),cid))
    def start(self,cid,brief):
        def change(r):r.update(starts=r['starts']+1,stopped=False,exit_code=None)
        self.change(cid,change)
        if self.lose_start:raise OSError('synthetic start acknowledgment loss')
    def stop(self,cid):
        def stopped(r):
            if not r['stopped']:r.update(stopped=True,exit_code=137,descendants_empty=not self.bad_stop,complete=True)
        self.change(cid,stopped)
    def close_input(self,cid):
        def closed(r):
            r['eof_count']=r.get('eof_count',0)+1
            if not r['stopped'] and not r.get('hold_eof'):
                r.update(stopped=True,exit_code=0,descendants_empty=True,complete=True)
        self.change(cid,closed)
    def logs(self,cid,limit):
        r=self.inspect(cid)
        return r['stdout'].encode(),r['stderr'].encode(),r['complete'],r['truncated']
    def all(self):
        with sqlite3.connect(self.path,timeout=5) as c:return [json.loads(r[0]) for r in c.execute('SELECT body FROM containers')]


def monitor(root,engine_path,profile,boot,stop,operator_id='synthetic-operator'):
    op=Operator(contracts=contracts(),store=Store(root),engine=Engine(engine_path),profiles=(profile,),
        qualification=qualified,clock=Clock(boot),operator_id=operator_id)
    run(op,stop)


@pytest.fixture
def rig(tmp_path):
    c=contracts();profile=Profile('synthetic-principal','synthetic-repo','a'*40,
        'sha256:'+'1'*64,'sha256:'+'2'*64,'sha256:'+'3'*64,'sha256:'+'4'*64,'sha256:'+'5'*64,
        'synthetic-checkout','synthetic-worker-auth','synthetic-relay')
    boot=str(uuid4());clock=Clock(boot);store=Store(tmp_path/'ownership');engine=Engine(tmp_path/'engine.sqlite')
    ctx=multiprocessing.get_context('spawn');stop=ctx.Event()
    process=ctx.Process(target=monitor,args=(str(store.root),engine.path,profile,boot,stop));process.start()
    deadline=time.monotonic()+4
    while store.heartbeat() is None and time.monotonic()<deadline:time.sleep(.02)
    assert store.heartbeat() is not None
    op=Operator(contracts=c,store=store,engine=engine,profiles=(profile,),qualification=qualified,clock=clock,operator_id='synthetic-operator')
    intent=c.LaunchIntent(str(uuid4()),str(uuid4()),1,profile.principal,'dev',profile.profile_id,profile.digest,
        profile.repository_id,profile.commit,'Synthetic brief', (clock.now()+timedelta(seconds=20)).isoformat(),10000,1024)
    def permit(seconds=8):return c.Permit(intent.request_id,1,(clock.now()+timedelta(seconds=seconds)).isoformat(),clock.now().isoformat())
    yield op,intent,permit,process,stop
    if process.is_alive():stop.set()
    process.join(4)
    if process.is_alive():process.kill();process.join(2)
    assert process.exitcode in (0,-9)


def test_pinned_two_containers_and_terminal_immutability(rig):
    op,i,p,_,_=rig;first=op.launch(i,p());assert first.state=='running'
    assert len(op.engine.all())==2
    plans=[x['spec'] for x in op.engine.all()]
    assert {x['uid'] for x in plans}=={65531,65532}
    tools=next(x for x in plans if x['role']=='tools');cli=next(x for x in plans if x['role']=='cli')
    assert tools['network']=='none' and tools['auth_ref'] is None and tools['checkout_readonly']
    assert cli['checkout_ref'] is None and 'command' not in cli
    terminal=op.terminate(i,'stop');assert terminal.state=='terminated'
    assert all(c.stopped for c in terminal.containers)
    assert terminal.started_ns==first.started_ns and terminal.ended_ns>=terminal.started_ns
    assert op.reconcile(i)==terminal and op.terminate(i,'stop')==terminal


def test_retry_and_conflict_never_create_again(rig):
    op,i,p,_,_=rig;op.launch(i,p());op.launch(i,p())
    assert len(op.engine.all())==2 and all(c['starts']==1 for c in op.engine.all())
    with pytest.raises(op.c.OperatorUnavailable):op.launch(replace(i,brief='conflicting bytes'),p())
    assert len(op.engine.all())==2


@pytest.mark.parametrize('fault',['create','start'])
def test_lost_engine_ack_never_retried(rig,fault):
    op,i,p,_,_=rig;setattr(op.engine,'lose_'+fault,True)
    # The watchdog process may end the uncertain launch before this read, so either ending is right; never 'running'.
    result=op.launch(i,p());assert result.state in ('unknown','terminated')
    before=len(op.engine.all());starts=sum(x['starts'] for x in op.engine.all())
    assert (before,starts)==((1,0) if fault=='create' else (2,1))
    for _ in range(2):op.reconcile(i);op.launch(i,p())
    assert len(op.engine.all())==before and sum(x['starts'] for x in op.engine.all())==starts


def test_unknown_missing_identity_reconcile_does_not_launch(rig):
    op,i,p,_,_=rig
    with pytest.raises(op.c.OperatorUnavailable):op.reconcile(i)
    assert op.engine.all()==[]


def test_effective_plan_mismatch_never_stops_wrong_id(rig):
    op,i,p,_,_=rig;op.launch(i,p());cli=next(x for x in op.engine.all() if x['spec']['role']=='cli')
    op.engine.change(cli['id'],lambda r:r['spec']['labels'].update(principal='other'))
    result=op.terminate(i,'stop');assert result.state=='unknown'
    assert not op.engine.inspect(cli['id'])['stopped']
    assert next(x for x in op.engine.all() if x['spec']['role']=='tools')['stopped']


def test_output_overflow_and_partial_descendants(rig):
    op,i,p,_,_=rig;op.launch(i,p());cli=next(x for x in op.engine.all() if x['spec']['role']=='cli')
    op.engine.change(cli['id'],lambda r:r.update(stdout='x'*1025))
    obs=op.reconcile(i);assert obs.truncated and not obs.logs_complete
    assert len(obs.stdout)+len(obs.stderr)<=i.output_limit_bytes
    assert all(x['stopped'] for x in op.engine.all())


def another(op,i):return replace(i,launch_id=str(uuid4()),request_id=str(uuid4()))


def permit_for(op,i):return op.c.Permit(i.request_id,1,(op.clock.now()+timedelta(seconds=8)).isoformat(),op.clock.now().isoformat())


def test_a_launch_found_by_a_new_controller_is_stopped_ends_and_frees_the_seat(rig):
    op,i,p,_,_=rig;first=op.launch(i,p());op.session=str(uuid4())
    later=op.reconcile(i);assert later.state=='terminated' and later.started_ns==first.started_ns and later.ended_ns>first.started_ns
    assert [x.container_id for x in later.containers]==[x.container_id for x in first.containers]
    assert not later.logs_complete and all(x['starts']==1 for x in op.engine.all())         # ended, never completed
    following=another(op,i);assert op.launch(following,permit_for(op,following)).state=='running'


def test_after_a_reboot_the_launch_ends_without_a_measured_time(rig):
    op,i,p,watchdog,stop=rig;op.launch(i,p());stop.set();watchdog.join(4)
    body=op.store.get(i.launch_id);assert body['terminal'] is not None                       # an orderly stop ends it at once
    def reopen(r):r.update(terminal=None,stop=False)
    op.store.update(i.launch_id,reopen);op.clock.boot_id=str(uuid4())                        # as if the power had failed
    reboot=op.reconcile(i);assert reboot.state=='terminated' and reboot.started_ns is None and reboot.ended_ns is None
    assert not reboot.logs_complete


def test_one_failed_look_ends_the_launch_and_not_the_seat(rig,monkeypatch):
    op,i,p,_,_=rig;op.launch(i,p());real=op.engine.inspect;failing=[True]
    def busy(cid):
        if failing:failing.clear();raise OSError('Docker was busy')
        return real(cid)
    monkeypatch.setattr(op.engine,'inspect',busy)
    assert op.reconcile(i).state!='running'
    ended=op.reconcile(i);assert ended.state=='terminated' and not ended.logs_complete and op.store.active()==[]


@pytest.mark.parametrize('fails',['create tools','create cli','start tools'])
def test_a_launch_that_never_got_going_ends_and_costs_nothing(rig,tmp_path,monkeypatch,fails):
    op,i,p,_,_=rig;act,role=fails.split()
    if act=='create':
        real=op.engine.create
        def refused(plan):
            if plan['role']==role:raise OSError('no such image')
            return real(plan)
        monkeypatch.setattr(op.engine,'create',refused)
    else:monkeypatch.setattr(op,'_watchdog_ready',lambda calls=[]:calls.append(1) or (len(calls)>1 and op._fail()))
    class Journal:
        path=tmp_path/'journal';rows=[]
        def notes(self,kind):return [x for x in self.rows if x['kind']==kind]
        def note(self,kind,at,**fields):self.rows.append(dict(kind=kind,fields=fields))
    Journal.rows=[];session=op.c.Session(op,op.operator_id,Journal())
    obs=session.start(i,p());assert obs.state=='terminated' and op.c.never_started(obs.containers)
    assert len(obs.containers)==(0 if act=='create' else 2) and all(x['starts']==0 for x in op.engine.all())
    assert session.outcome(obs,authority_valid=True)=={'status':'interrupted','answer':None,
        'usage':{'amount':0.0,'unit':'minutes','children_stopped':True}}
    assert op.store.active()==[]


@pytest.mark.parametrize('evidence,state',[({},'unknown'),({'ran':False,'never_ran':True},'unknown'),({'ran':True},'terminated')])
def test_a_start_without_an_answer_ends_only_on_proof_that_it_ran(rig,monkeypatch,evidence,state):
    """Docker ran it and it exited: the one start is used up. Made and never ran: that start could still arrive."""
    op,i,p,watchdog,stop=rig;stop_calls=[];real=op.engine.inspect
    def seen(cid):
        info=real(cid)
        if info['spec']['role']=='tools':
            info.update(evidence)
            if evidence.get('never_ran'):info.update(stopped=False,exit_code=None)
        return info
    op.engine.lose_start=True;monkeypatch.setattr(op.engine,'inspect',seen)
    op.launch(i,p());stop.set();watchdog.join(4)
    assert op.reconcile(i).state==state
    if evidence.get('never_ran'):                                                            # after a reboot it can not
        op.clock.boot_id=str(uuid4());assert op.reconcile(i).state=='terminated'


def test_actual_frozen_session_accepts_same_boot_restart(rig,tmp_path):
    op,i,p,_,_=rig
    class Journal:
        path=tmp_path/'journal';rows=[]
        def notes(self,kind):return [x for x in self.rows if x['kind']==kind]
        def note(self,kind,at,**fields):self.rows.append(dict(kind=kind,fields=fields))
    session=op.c.Session(op,op.operator_id,Journal())
    first=session.start(i,p());op.session=str(uuid4())
    later=session.reconcile();assert later.state=='terminated' and later.started_ns==first.started_ns
    assert session.outcome(later,authority_valid=True)['status']=='interrupted'


def test_start_transaction_wait_rechecks_expiry(rig,monkeypatch):
    op,i,p,_,_=rig;original=op.store.update
    def delayed(key,change):
        if change.__name__=='starting':op.clock.offset+=30
        return original(key,change)
    monkeypatch.setattr(op.store,'update',delayed)
    result=op.launch(i,p());assert result.state=='terminated' and op.c.never_started(result.containers)
    assert all(x['starts']==0 for x in op.engine.all())


def test_dead_watchdog_denies_launch(rig):
    op,i,p,process,stop=rig;stop.set();process.join(3)
    with pytest.raises(op.c.OperatorUnavailable):op.launch(i,p())
    assert op.engine.all()==[]


@contextmanager
def busy(path,seconds,mode='IMMEDIATE'):
    """Another process holds this SQLite file for a moment, as one slow write to disk does."""
    import threading
    held=threading.Event()
    def hold():
        c=sqlite3.connect(path,timeout=5,isolation_level=None);c.execute('BEGIN '+mode);held.set()
        time.sleep(seconds);c.rollback();c.close()
    holder=threading.Thread(target=hold);holder.start()
    try:
        assert held.wait(6);yield
    finally:holder.join()


def test_a_busy_store_during_a_launch_does_not_make_it_uncertain(rig,monkeypatch):
    op,i,p,_,_=rig;real=op.engine.start;held=[]
    def start(cid,brief):
        real(cid,brief)
        if brief is not None:held.append(busy(op.store.path,.8));held[0].__enter__()
    monkeypatch.setattr(op.engine,'start',start)
    try:assert op.launch(i,p()).state=='running'
    finally:held[0].__exit__(None,None,None)
    row=op.store.get(i.launch_id);assert not row['ambiguous'] and not row['stop']


def test_a_busy_store_does_not_hide_how_the_launch_ended(rig):
    op,i,p,_,_=rig;op.launch(i,p())
    with paused_monitor(rig):
        natural_cli_exit(op)
        with busy(op.store.path,.8):obs=op.reconcile(i)
    assert obs.state=='terminated' and obs.logs_complete and all(x.exit_code==0 for x in obs.containers)


def test_a_late_watchdog_is_waited_for_and_a_silent_one_still_refuses(rig):
    import threading
    op,i,p,process,_=rig
    with paused_monitor(rig):
        time.sleep(1.1)                                                                      # the last beat is too old
        with pytest.raises(op.c.OperatorUnavailable):op.launch(i,p())
        assert op.engine.all()==[] and op.store.get(i.launch_id) is None
        later=threading.Timer(.3,os.kill,(process.pid,signal.SIGCONT));later.start()
        try:assert op.launch(i,p()).state=='running'
        finally:later.join()


def test_independent_watchdog_expires_without_controller(rig):
    op,i,p,_,_=rig;op.launch(i,p(.5))
    deadline=time.monotonic()+3
    while not all(x['stopped'] for x in op.engine.all()) and time.monotonic()<deadline:time.sleep(.02)
    assert all(x['stopped'] for x in op.engine.all())
    assert op.reconcile(i).state=='terminated'


def controller(root,path,profile,boot,intent_doc,permit_doc,ready,hold):
    c=contracts();op=Operator(contracts=c,store=Store(root),engine=Engine(path),profiles=(profile,),qualification=qualified,
        clock=Clock(boot),operator_id='synthetic-operator')
    obs=op.launch(c.LaunchIntent(**intent_doc),c.Permit(**permit_doc))
    if obs.state=='running':ready.set()
    hold.wait(10)


def test_watchdog_survives_actual_controller_kill(rig):
    from dataclasses import asdict
    op,i,p,watchdog,_=rig;ctx=multiprocessing.get_context('spawn');ready=ctx.Event();hold=ctx.Event()
    worker=ctx.Process(target=controller,args=(str(op.store.root),op.engine.path,op.profiles[0],op.clock.boot_id,
        asdict(i),asdict(p(2)),ready,hold));worker.start()
    try:
        assert ready.wait(3);worker.kill();worker.join(2)
        deadline=time.monotonic()+4
        while not all(x['stopped'] for x in op.engine.all()) and time.monotonic()<deadline:time.sleep(.02)
        assert watchdog.is_alive() and len(op.engine.all())==2
        assert all(x['stopped'] and x['descendants_empty'] for x in op.engine.all())
        assert all(x['starts']==1 for x in op.engine.all())
    finally:
        if worker.is_alive():worker.kill();worker.join(2)


def test_concurrent_same_intent_has_one_create_per_role(rig):
    from concurrent.futures import ThreadPoolExecutor
    op,i,p,_,_=rig;permit=p()
    with ThreadPoolExecutor(2) as pool:
        results=list(pool.map(lambda _:op.launch(i,permit),range(2)))
    assert len(op.engine.all())==2 and all(x['starts']==1 for x in op.engine.all())
    assert all(x.intent_digest==i.digest for x in results)


def test_descendant_proof_required_even_when_docker_stopped(rig):
    op,i,p,watchdog,stop=rig;op.launch(i,p())
    # Stop this synthetic monitor without its graceful stop routine so only the
    # tested driver's incomplete descendant evidence controls this assertion.
    watchdog.kill();watchdog.join(2);op.engine.bad_stop=True
    obs=op.terminate(i,'stop')
    assert obs.state=='unknown' and not any(x.stopped for x in obs.containers)


def test_profile_and_permit_mismatch_no_allocations(rig):
    op,i,p,_,_=rig
    for bad in (replace(i,commit='b'*40),replace(i,profile_digest='sha256:'+'f'*64),replace(i,principal='different')):
        with pytest.raises(op.c.OperatorUnavailable):op.launch(bad,p())
    with pytest.raises(op.c.ContractRefused):op.launch(i,replace(p(),generation=2))
    assert op.engine.all()==[] and op.store.get(i.launch_id) is None


def test_stale_observation_cannot_overwrite_terminal(rig,monkeypatch):
    op,i,p,_,_=rig;op.launch(i,p());terminal=op.terminate(i,'stop')
    assert op.reconcile(i)==terminal
    # Repeated monitor, launch and stop retain identical terminal bytes/sequence.
    op.watchdog_once()
    assert op.launch(i,p())==terminal and op.terminate(i,'shutdown')==terminal


def test_fixed_cli_and_tools_import_configuration():
    from services.agent_executor_operator.engine import CLI_ARGV,TOOLS_ARGV,TOOLS_PYTHON_ENV
    for flag in ('--permission-mode','dontAsk','--disallowedTools','Agent','Task','WebSearch','--setting-sources',
                 '--no-session-persistence','--max-turns','{"disableAllHooks":true}'):
        assert flag in CLI_ARGV
    expected={'mcpServers':{'research':{'command':'/opt/executor-tools/stdio-relay','args':[]}}}
    assert json.loads(CLI_ARGV[CLI_ARGV.index('--mcp-config')+1])==expected
    assert 'services.agent_executor_tools' in TOOLS_ARGV and TOOLS_PYTHON_ENV['PYTHONPATH']=='/app'


def test_pending_observation_cannot_regress_concurrent_terminal(rig,monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    op,i,p,_,_=rig;op.launch(i,p());entered=threading.Event();release=threading.Event();real=op.store.update
    def delayed(key,change):
        if change.__name__=='observed' and threading.current_thread().name.startswith('observer'):
            entered.set();assert release.wait(3)
        return real(key,change)
    monkeypatch.setattr(op.store,'update',delayed)
    with ThreadPoolExecutor(1,thread_name_prefix='observer') as pool:
        future=pool.submit(op.reconcile,i)
        try:
            assert entered.wait(2);terminal=op.terminate(i,'stop');assert terminal.state=='terminated'
        finally:release.set()
        assert future.result(3)==terminal


def test_durable_intent_precedes_create_and_stop_during_create(rig,monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    op,i,p,_,_=rig;entered=threading.Event();release=threading.Event();real=op.engine.create
    def pending(spec):
        saved=op.store.get(i.launch_id)
        assert saved['digest']==i.digest and saved['roles'][spec['role']]['create'] is True
        entered.set();assert release.wait(3)
        return real(spec)
    monkeypatch.setattr(op.engine,'create',pending)
    with ThreadPoolExecutor(1) as pool:
        future=pool.submit(op.launch,i,p())
        try:
            assert entered.wait(2);assert op.terminate(i,'stop').state=='unknown'
        finally:release.set()
        ended=future.result(3);assert ended.state=='terminated' and ended.containers==()
    assert len(op.engine.all())==1 and op.engine.all()[0]['starts']==0 and op.engine.all()[0]['stopped']


def test_delayed_start_after_stopped_snapshot_is_not_terminal(rig,monkeypatch):
    """A start that returns after the stopped snapshot must not be recorded as terminated."""
    op,i,p,_,_=rig;op.launch(i,p())
    cli=next(x for x in op.engine.all() if x['spec']['role']=='cli')
    tools=next(x for x in op.engine.all() if x['spec']['role']=='tools')
    late={'done':False};real=op.engine.inspect
    def inspect(cid):
        info=real(cid)
        # The post-stop snapshot of the tool container is the last stale view
        # before the record is read again. The delayed CLI start returns here.
        if not late['done'] and cid==tools['id'] and info.get('stopped') is True and info.get('descendants_empty') is True:
            late['done']=True
            op.engine.start(cli['id'],None)
            def ack(row):
                row['roles']['cli']['start']=True
                row['roles']['cli']['started']=True
            op.store.update(i.launch_id,ack)
        return info
    monkeypatch.setattr(op.engine,'inspect',inspect)
    obs=op.terminate(i,'stop')
    assert late['done'] is True
    assert obs.state!='terminated' and op.store.get(i.launch_id)['terminal'] is None
    assert op.engine.inspect(cli['id'])['stopped'] is False and op.engine.inspect(cli['id'])['starts']==2
    # A later pass may stop the late container. It records terminated only once that container is stopped.
    later=op.reconcile(i)
    assert later.state=='terminated' and op.engine.inspect(cli['id'])['stopped'] is True
    assert op.store.get(i.launch_id)['terminal']['state']=='terminated'


def test_stop_snapshot_cannot_terminalize_a_late_start_ack(rig,monkeypatch):
    """Valid stopped snapshots become stale when an outstanding start settles."""
    from concurrent.futures import ThreadPoolExecutor
    import threading
    op,i,p,watchdog,_=rig
    in_start=threading.Event();start_release=threading.Event();snapshot=threading.Event()
    snapshot_release=threading.Event();acked=threading.Event();launch_release=threading.Event()
    real_start=op.engine.start;real_inspect=op.engine.inspect;real_observe=op._observe
    def delayed_start(cid,brief):
        if brief is not None:in_start.set();assert start_release.wait(3)
        return real_start(cid,brief)
    def paused_inspect(cid):
        info=real_inspect(cid)
        if (threading.current_thread().name.startswith('stopper') and info['spec']['role']=='tools'
                and info['stopped'] and not snapshot.is_set()):
            snapshot.set();assert snapshot_release.wait(3)
        return info
    def delayed_observe(intent):
        if threading.current_thread().name.startswith('launcher'):
            acked.set();assert launch_release.wait(3)
        return real_observe(intent)
    monkeypatch.setattr(op.engine,'start',delayed_start);monkeypatch.setattr(op.engine,'inspect',paused_inspect)
    monkeypatch.setattr(op,'_observe',delayed_observe)
    suspended=False
    with ThreadPoolExecutor(1,thread_name_prefix='launcher') as launches,ThreadPoolExecutor(1,thread_name_prefix='stopper') as stops:
        launch=launches.submit(op.launch,i,p())
        try:
            assert in_start.wait(2)
            # Freeze the independently tested periodic monitor to expose this
            # observer's exact stale-snapshot window deterministically.
            freeze(op,watchdog);suspended=True
            stop=stops.submit(op.terminate,i,'stop');assert snapshot.wait(2)
            start_release.set();assert acked.wait(2)
            cli=next(x for x in op.engine.all() if x['spec']['role']=='cli')
            assert not cli['stopped'] and op.store.get(i.launch_id)['roles']['cli']['started']
            snapshot_release.set();observation=stop.result(2)
            assert observation.state=='unknown'
            assert op.store.get(i.launch_id)['terminal'] is None
            assert op.store.active() # watchdog must continue original-ID containment
        finally:
            start_release.set();snapshot_release.set();launch_release.set()
            if suspended:os.kill(watchdog.pid,signal.SIGCONT)
        launch.result(3)


def test_created_state_misreport_cannot_terminalize_or_skip_starts(rig,monkeypatch):
    """Defense against a contract-VIOLATING engine, not valid Docker evidence."""
    op,i,p,_,_=rig;real=op.engine.inspect;observations=[];save=op._save
    def lying_created(cid):
        info=real(cid)
        if info['starts']==0:info.update(stopped=True,exit_code=0,descendants_empty=True)
        return info
    def observe_before_first_start(intent,change):
        if change.__name__=='starting' and not observations:
            obs=op._observe(intent);observations.append(obs)
            assert obs.state!='terminated' and op.store.get(i.launch_id)['terminal'] is None
        return save(intent,change)
    monkeypatch.setattr(op.engine,'inspect',lying_created);monkeypatch.setattr(op,'_save',observe_before_first_start)
    result=op.launch(i,p())
    assert observations and result.state=='running'
    assert all(row['starts']==1 for row in op.engine.all())


def test_terminal_compare_and_set_refuses_later_start(rig,monkeypatch):
    op,i,p,_,_=rig;save=op._save
    def inject_terminal(intent,change):
        if change.__name__=='starting':
            def terminal(row):
                states=tuple(op.c.ContainerState(role,row['roles'][role]['id'],True,0) for role in ('cli','tools'))
                # Deliberately corrupt/legacy terminal row to exercise the CAS.
                obs=op.c.Observation(i.launch_id,i.digest,op.operator_id,op.clock.boot_id,1,'terminated',
                    states,None,None,b'',b'',False,False)
                row['terminal']=op._encode(obs);row['observation']=row['terminal']
            save(intent,terminal)
        return save(intent,change)
    monkeypatch.setattr(op,'_save',inject_terminal)
    op.launch(i,p())
    assert all(row['starts']==0 for row in op.engine.all())


def freeze(op,process):
    """Stop the watchdog between its transactions. Stopped inside one, it would keep that file locked."""
    with sqlite3.connect(op.store.path,timeout=5) as store,sqlite3.connect(op.engine.path,timeout=5) as engine:
        store.execute('BEGIN IMMEDIATE');engine.execute('BEGIN EXCLUSIVE')
        os.kill(process.pid,signal.SIGSTOP);os.waitpid(process.pid,os.WUNTRACED)


@contextmanager
def paused_monitor(rig):
    process=rig[3];freeze(rig[0],process)
    try:yield
    finally:os.kill(process.pid,signal.SIGCONT)


def natural_cli_exit(op,code=0):
    cli=next(x for x in op.engine.all() if x['spec']['role']=='cli')
    op.engine.change(cli['id'],lambda r:r.update(stopped=True,exit_code=code,descendants_empty=True,complete=True,
        stdout=json.dumps({'type':'result','subtype':'success','is_error':False,'result':'Synthetic research answer'})))


def outcome_session(op,i,tmp_path,monkeypatch):
    class Journal:
        path=tmp_path/'outcome-journal'
        def __init__(self):self.rows=[]
        def notes(self,kind):return [x for x in self.rows if x['kind']==kind]
        def note(self,kind,at,**fields):self.rows.append(dict(kind=kind,fields=fields))
    journal=Journal();journal.note('usage','synthetic',container_intent=__import__('dataclasses').asdict(i))
    return op.c.Session(op,op.operator_id,journal)


def test_normal_eof_zero_exits_pass_actual_runner_outcome(rig,tmp_path,monkeypatch):
    op,i,p,_,_=rig;first=op.launch(i,p());session=outcome_session(op,i,tmp_path,monkeypatch);session.accept(first)
    with paused_monitor(rig):
        natural_cli_exit(op);obs=op.reconcile(i);session.accept(obs)
        assert obs.state=='terminated' and all(x.exit_code==0 for x in obs.containers)
        assert session.outcome(obs,authority_valid=True)['status']=='completed'
        tools=next(x for x in op.engine.all() if x['spec']['role']=='tools')
        assert tools['eof_count']==1 and op.store.get(i.launch_id)['closing_tools']['settled']


def test_lost_eof_ack_readback_never_retries(rig,monkeypatch):
    op,i,p,_,_=rig;op.launch(i,p());real=op.engine.close_input
    def lost(cid):real(cid);raise OSError('synthetic EOF acknowledgment loss')
    monkeypatch.setattr(op.engine,'close_input',lost)
    with paused_monitor(rig):
        natural_cli_exit(op);obs=op.reconcile(i)
        assert obs.state=='terminated' and all(x.exit_code==0 for x in obs.containers)
        assert not op.store.get(i.launch_id)['closing_tools']['acknowledged']
        assert op.reconcile(i)==obs
        assert next(x for x in op.engine.all() if x['spec']['role']=='tools')['eof_count']==1


def test_persisted_grace_restart_and_expiry_kill_137(rig):
    op,i,p,_,_=rig;op.launch(i,p())
    with paused_monitor(rig):
        tools=next(x for x in op.engine.all() if x['spec']['role']=='tools')
        op.engine.change(tools['id'],lambda r:r.update(hold_eof=True));natural_cli_exit(op)
        assert op.reconcile(i).state=='running'
        close=op.store.get(i.launch_id)['closing_tools'];assert close['until_ns']<=op.store.get(i.launch_id)['until_ns']
        restarted=Operator(contracts=op.c,store=op.store,engine=op.engine,profiles=op.profiles,
            qualification=qualified,clock=op.clock,operator_id=op.operator_id)
        restarted.watchdog_once()
        assert op.store.get(i.launch_id)['closing_tools']['until_ns']==close['until_ns']
        assert op.engine.inspect(tools['id'])['eof_count']==1
        op.clock.offset+=2;restarted.watchdog_once();obs=op.reconcile(i)
        assert obs.state=='terminated' and not obs.logs_complete
        assert next(x for x in obs.containers if x.role=='tools').exit_code==137


def test_explicit_stop_racing_eof_never_waits_for_grace(rig,monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    import threading
    op,i,p,_,_=rig;op.launch(i,p());entered=threading.Event();release=threading.Event();real=op.engine.close_input
    def delayed(cid):entered.set();assert release.wait(3);real(cid)
    monkeypatch.setattr(op.engine,'close_input',delayed)
    with paused_monitor(rig),ThreadPoolExecutor(1) as pool:
        natural_cli_exit(op);future=pool.submit(op.reconcile,i)
        try:
            assert entered.wait(2);start=time.monotonic();stopped=op.terminate(i,'stop')
            assert time.monotonic()-start<.5
            assert next(x for x in stopped.containers if x.role=='tools').exit_code==137
        finally:release.set()
        assert future.result(2).state=='terminated'


@pytest.mark.parametrize('reason',['failed-cli','expired-lease','expired-cap'])
def test_emergency_paths_do_not_attempt_eof(rig,reason):
    op,i,p,_,_=rig;op.launch(i,p())
    with paused_monitor(rig):
        natural_cli_exit(op,1 if reason=='failed-cli' else 0)
        if reason=='expired-lease':op.clock.offset+=9
        elif reason=='expired-cap':op.clock.offset+=11
        op.reconcile(i)
        tool=next(x for x in op.engine.all() if x['spec']['role']=='tools')
        assert tool['exit_code']==137 and tool.get('eof_count',0)==0


def test_tools_exit_only_in_final_inspection_after_grace_cannot_complete(rig,tmp_path,monkeypatch):
    op,i,p,_,_=rig
    first=op.launch(i,p());session=outcome_session(op,i,tmp_path,monkeypatch);session.accept(first)
    with paused_monitor(rig):
        tools=next(x for x in op.engine.all() if x['spec']['role']=='tools')
        op.engine.change(tools['id'],lambda r:r.update(hold_eof=True))
        natural_cli_exit(op)
        original=op._normal_close
        def late_exit(intent,infos,phase):
            row=original(intent,infos,phase)
            assert not row['closing_tools']['settled']
            # Only the later fresh inspection can observe this exit, after
            # the once-only grace has elapsed. It is not timely settlement.
            op.clock.offset+=2
            op.engine.change(tools['id'],lambda r:r.update(stopped=True,exit_code=0,descendants_empty=True))
            return row
        monkeypatch.setattr(op,'_normal_close',late_exit)
        obs=op.reconcile(i);session.accept(obs)
        row=op.store.get(i.launch_id)
        assert row['closing_tools']['failed'] and row['stop']
        assert not obs.logs_complete
        assert session.outcome(obs,authority_valid=True)['status']!='completed'
