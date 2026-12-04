"""Disposable canonical CoS/journal fixtures; HTTP test client only, no network."""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
import pytest
from core.lead_wake.hosts import CoSHost
from core.lead_wake.lane import Lane
from domains.cos.binding import helper_review_settled
from services.agent_terminal_return.app import create_app
from services.agent_terminal_return.passive import PassiveHistory,SettlementSnapshot
from services.agent_terminal_return.startup import build
from services.partnership_tasks.outbox import _cmd,RUNTIME
from tests.partnership.test_terminal_return import setup,terminal,dev_commands  # fixture
from tests.cos.test_history import send


def snapshot(root):
    return {str(p.relative_to(root)):hashlib.sha256(p.read_bytes()).hexdigest() for p in root.rglob('*') if p.is_file()}


def bindings(path,source,*,valid=True):
    with sqlite3.connect(path) as db:
        db.executescript('''CREATE TABLE bindings(principal,origin,source_ref,run_id,turn_id,runtime_instance);
            CREATE TABLE terminal_audit_runs(run_id,valid);
            CREATE TABLE terminal_runs(run_id,valid);
            CREATE TABLE return_runtime_settlements(instance_id);
            CREATE TABLE depth_continuations(turn_id,old_run,state,new_run);''')
        cid,tid=source['id'].split(':')
        db.execute('INSERT INTO bindings VALUES(?,?,?,?,?,?)',('owner-account','owner',json.dumps(dict(conversation_id=cid,turn_id=tid)),
            'verified-run','bound-turn','runtime-boot'))
        db.execute('INSERT INTO terminal_audit_runs VALUES(?,?)',('verified-run',int(valid)))


def rig(tmp_path):
    r=setup(tmp_path)
    (r.history.root/'notes').mkdir(exist_ok=True)
    r.binding_path=tmp_path/'bindings.sqlite';bindings(r.binding_path,r.source)
    r.passive=PassiveHistory(r.history.base,'dev')
    r.snapshot=SettlementSnapshot(r.binding_path)
    r.lane=Lane(tmp_path/'shared-lane',environment='dev',lead='cos')
    r.host=CoSHost(history=r.passive,lane=r.lane,principal='principal',environment='dev',
        access=lambda p:p=='principal' and r.allowed[0],
        settled=lambda source:helper_review_settled(r.snapshot,source,('principal','owner-account')))
    r.state=tmp_path/'receiver';r.state.mkdir()
    r.reader=SimpleNamespace(get=lambda kind,key:r.svc.get(kind,key,'tok-cos'))
    r.row=terminal(r)[0]
    command=_cmd(r.row,'attempted',environment='dev',runtime=RUNTIME)
    assert r.svc.submit(command,'tok-drainer')['outcome']=='accepted'
    r.app=app(r);r.client=r.app.test_client()
    return r


def app(r):
    return create_app(reader=r.reader,host=r.host,principal='principal',lead='cos',environment='dev',
                      state_dir=r.state,ingress_token='synthetic-terminal-token')


def call(r,action='deliver',**overrides):
    body=dict(operation_id=r.row['operation_id'],attempt=1)
    if action=='deliver':body.update(payload_digest=r.row['bundle_digest'],task_id=r.row['task_id'],kind='task_terminal_status')
    body.update(overrides)
    return r.client.post('/internal/lead-return/v1/publication/'+action,json=body,
        headers={'Authorization':'Bearer synthetic-terminal-token'})


def test_actual_cos_canonical_visibility_duplicate_lost_response_and_restart(tmp_path):
    r=rig(tmp_path);before=snapshot(r.history.root)
    first=call(r);assert first.status_code==200
    r.app=app(r);r.client=r.app.test_client()  # same persistent fence state, no recovered scheduler
    assert call(r,'lookup').json==dict(state='applied',**first.json)
    assert call(r).json==first.json
    notes=r.history.turns(r.cid)['notes']
    assert len(notes)==1 and notes[0]['text']==r.row['packet']['text']
    assert snapshot(r.history.root)['turns/'+r.cid+'.jsonl']==before['turns/'+r.cid+'.jsonl']


def test_startup_preserves_live_pending_turn_and_refuses_delivery(tmp_path,monkeypatch):
    r=rig(tmp_path);r.history.begin(send(r.cid,'t-000000000002'))
    before=snapshot(r.history.root);binding_before=r.binding_path.read_bytes()
    from domains.cos.history import History
    from domains.cos.binding import BindingStore
    monkeypatch.setattr(History,'_recover_locked',lambda *_:pytest.fail('scheduler recovery called'))
    monkeypatch.setattr(BindingStore,'__init__',lambda *_args,**_kw:pytest.fail('binding lifecycle called'))
    r.host.history=PassiveHistory(r.history.base,'dev')
    r.app=app(r);r.client=r.app.test_client()
    assert r.client.get('/healthz').json==dict(status='running',terminal_only=True)
    assert call(r).status_code==503
    assert snapshot(r.history.root)==before and r.binding_path.read_bytes()==binding_before


@pytest.mark.parametrize('folder',['turns','notes'])
def test_torn_stream_refused_without_quarantine_truncation_or_append(tmp_path,folder):
    r=rig(tmp_path);path=r.history.root/folder/(r.cid+'.jsonl')
    with path.open('ab') as f:f.write(b'{"partial":')
    before=snapshot(r.history.root)
    assert call(r).status_code==503
    assert call(r,'lookup').status_code==503
    assert snapshot(r.history.root)==before


def test_same_physical_lane_excludes_companion(tmp_path):
    r=rig(tmp_path);other=Lane(r.lane.root,environment='dev',lead='cos')
    with other.hold(blocking=False) as held:
        assert held
        assert call(r).status_code==503
    assert call(r).status_code==200


@pytest.mark.parametrize('gate',['access','private','read_only','source','settlement','owner_account'])
def test_current_disclosure_and_source_settlement_gates(tmp_path,gate):
    r=rig(tmp_path)
    if gate=='access':r.allowed[0]=False
    elif gate in ('private','read_only'):
        from core import durable_files as fsio
        c=r.history.conversation(r.cid);c[gate]=True;fsio.write_doc(r.history._conversation_path(r.cid),c)
    elif gate=='source':
        orig=r.reader.get
        r.reader.get=lambda kind,key:None if kind=='source_event' else orig(kind,key)
    elif gate=='settlement':
        with sqlite3.connect(r.binding_path) as db:db.execute('UPDATE terminal_audit_runs SET valid=0')
    else:
        with sqlite3.connect(r.binding_path) as db:db.execute("UPDATE bindings SET principal='other-account'")
    assert call(r).status_code in (409,503)
    assert not r.history.turns(r.cid)['notes']


def test_absent_attempt_fence_survives_process_restart(tmp_path):
    r=rig(tmp_path)
    assert call(r,'lookup').json=={'state':'absent'}
    r.app=app(r);r.client=r.app.test_client()
    assert call(r).status_code==409
    assert not r.history.turns(r.cid)['notes']


def test_ingress_identifier_only_no_wake_or_review(tmp_path):
    r=rig(tmp_path)
    assert r.client.post('/internal/lead-return/v1/publication/lookup',json={}).status_code==401
    assert call(r,text='caller text').status_code==400
    assert call(r,principal='other').status_code==400
    assert call(r,kind='helper_return_committed').status_code==409
    assert r.client.post('/internal/lead-return/v1/wake/lookup',json=dict(operation_id=r.row['operation_id'],attempt=1),
        headers={'Authorization':'Bearer synthetic-terminal-token'}).status_code==409
    assert 'lead_return' not in r.app.extensions  # no helper Runtime wiring/consumer


def test_readonly_snapshot_never_migrates_mutates_or_ignores_unproved_runs(tmp_path):
    r=rig(tmp_path);before=r.binding_path.read_bytes()
    assert helper_review_settled(r.snapshot,r.source,('owner-account',))
    assert r.binding_path.read_bytes()==before
    with r.snapshot._tx() as db:
        with pytest.raises(sqlite3.OperationalError):db.execute('DELETE FROM bindings')
    with sqlite3.connect(r.binding_path) as db:
        db.execute('INSERT INTO bindings VALUES(?,?,?,?,?,?)',('owner-account','owner',None,None,'orphan','old-boot'))
    assert not helper_review_settled(r.snapshot,r.source,('owner-account',))


def test_missing_configuration_disabled_by_default():
    with pytest.raises(ValueError,match='disabled'):build({})
    with pytest.raises(ValueError,match='missing configuration'):build({'TERMINAL_RETURN_ENABLED':'1'})


def config(r):
    env=dict(TERMINAL_RETURN_ENABLED='1',TERMINAL_RETURN_LEAD='cos',TERMINAL_RETURN_ENVIRONMENT='dev',
        TERMINAL_RETURN_PRINCIPAL='principal',TERMINAL_RETURN_STATE_DIR=str(r.state),
        TERMINAL_RETURN_TASKS_URL='http://tasks.invalid',TERMINAL_RETURN_OWNER_ACCESS_URL='http://portal.invalid',
        TERMINAL_RETURN_COS_CONVERSATIONS=str(r.history.base),TERMINAL_RETURN_COS_BINDINGS=str(r.binding_path),
        TERMINAL_RETURN_OWNER_ACCOUNTS='owner-account',COS_LEAD_WAKE='1',COS_STORE_ENVIRONMENT='dev',COS_EXECUTION_LANE_DIR=str(r.lane.root))
    for name in ('INGRESS','READ','ACCESS'):
        path=r.state/(name+'.token');path.write_text('synthetic-'+name);path.chmod(0o600)
        env['TERMINAL_RETURN_'+name+'_TOKEN_FILE']=str(path)
    return env


def test_startup_builds_only_passive_dependencies_without_remote_calls(tmp_path,monkeypatch):
    r=rig(tmp_path);env=config(r);before=snapshot(r.history.root)
    import requests
    monkeypatch.setattr(requests.Session,'post',lambda *_a,**_k:pytest.fail('startup called remote endpoint'))
    built=build(env)
    assert built.test_client().get('/healthz').status_code==200
    assert snapshot(r.history.root)==before
    with pytest.raises(ValueError,match='lane'):build(dict(env,COS_LEAD_WAKE='0'))
    with pytest.raises(ValueError,match='separate'):build(dict(env,TERMINAL_RETURN_ACCESS_TOKEN_FILE=env['TERMINAL_RETURN_INGRESS_TOKEN_FILE']))


@pytest.mark.parametrize('damage',['json','wrong_conversation','symlink'])
def test_corrupt_canonical_storage_holds_without_mutation(tmp_path,damage):
    r=rig(tmp_path);path=r.history.root/'notes'/(r.cid+'.jsonl')
    if damage=='json':path.write_bytes(b'{bad}\n')
    elif damage=='symlink':path.symlink_to(tmp_path/'missing-target')
    else:
        assert call(r).status_code==200
        row=json.loads(path.read_text());row['conversation_id']='cosc-000000000099'
        path.write_text(json.dumps(row)+'\n')
    before=path.read_bytes() if damage!='symlink' else None
    assert call(r).status_code==503
    assert call(r,'lookup').status_code==503
    if damage=='symlink':assert not (tmp_path/'missing-target').exists()
    else:assert path.read_bytes()==before


def test_readonly_snapshot_sees_committed_wal(tmp_path):
    r=rig(tmp_path)
    with sqlite3.connect(r.binding_path) as writer:
        writer.execute('PRAGMA journal_mode=WAL')
        writer.execute('UPDATE terminal_audit_runs SET valid=0');writer.commit()
        assert not helper_review_settled(r.snapshot,r.source,('owner-account',))
        writer.execute('UPDATE terminal_audit_runs SET valid=1');writer.commit()
        assert helper_review_settled(r.snapshot,r.source,('owner-account',))


def test_access_revoked_after_lane_acquisition(tmp_path):
    r=rig(tmp_path);original=r.host.lane
    @contextmanager
    def lane(*args,**kwargs):
        with original(*args,**kwargs) as held:
            r.allowed[0]=False
            yield held
    r.host.lane=lane
    assert call(r).status_code==503
    assert not r.history.turns(r.cid)['notes']


def test_concurrent_delivery_and_lookup_converge_without_duplicate_note(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    r=rig(tmp_path)
    def invoke(action):
        local=SimpleNamespace(row=r.row,client=app(r).test_client())
        return call(local,action)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses=list(pool.map(invoke,['deliver','lookup']))
    assert all(x.status_code in (200,409,503) for x in responses)
    notes=r.history.turns(r.cid)['notes']
    assert len(notes)<=1
    outcome=call(r,'lookup')
    assert outcome.status_code==200
    if notes:
        assert outcome.json['state']=='applied'
        assert call(r).status_code==200
    else:
        assert outcome.json['state']=='absent'
        assert call(r).status_code==409


def test_complete_cos_startup_wal_and_live_pending_turn(tmp_path,monkeypatch):
    r=rig(tmp_path);env=config(r)
    from services.agent_terminal_return import startup
    from domains.cos.history import History
    from domains.cos.binding import BindingStore
    def tasks(url,token):
        assert url=='http://tasks.invalid' and token()=='synthetic-READ'
        return r.reader
    def access(url,token):
        assert url=='http://portal.invalid' and token()=='synthetic-ACCESS'
        return lambda:r.allowed[0]
    monkeypatch.setattr(startup,'TaskClient',tasks);monkeypatch.setattr(startup,'AccessClient',access)
    with sqlite3.connect(r.binding_path) as writer:
        writer.execute('PRAGMA journal_mode=WAL')
        writer.execute('UPDATE terminal_audit_runs SET valid=0');writer.commit()
        r.client=build(env).test_client()
        # Existing synthetic token fixtures deliberately use a separate ingress value.
        request=dict(operation_id=r.row['operation_id'],attempt=1,payload_digest=r.row['bundle_digest'],
                     task_id=r.row['task_id'],kind='task_terminal_status')
        def deliver():return r.client.post('/internal/lead-return/v1/publication/deliver',json=request,
            headers={'Authorization':'Bearer synthetic-INGRESS'})
        assert deliver().status_code==503
        writer.execute('UPDATE terminal_audit_runs SET valid=1');writer.commit()
        assert deliver().status_code==200
        r.history.begin(send(r.cid,'t-000000000002'));before=snapshot(r.history.root)
        monkeypatch.setattr(History,'_recover_locked',lambda *_:pytest.fail('recovery'))
        monkeypatch.setattr(BindingStore,'__init__',lambda *_a,**_k:pytest.fail('binding constructor'))
        r.client=build(env).test_client()
        assert deliver().status_code==503
        assert snapshot(r.history.root)==before


def test_history_scan_budget_and_measured_latency(tmp_path,record_property):
    import time
    r=rig(tmp_path)
    # Representative bounded scan, not a claim about staging disk latency.
    for n in range(256):
        row=json.loads((r.history.root/'turns'/(r.cid+'.jsonl')).read_text().splitlines()[-1])
        row['conversation_id']='cosc-'+format(n,'012x')
        (r.history.root/'turns'/(row['conversation_id']+'.jsonl')).write_text(json.dumps(row)+'\n')
    start=time.monotonic()
    with r.passive._locked():pass
    elapsed=time.monotonic()-start;record_property('scan_256_seconds',elapsed)
    assert elapsed<3
    r.passive.MAX_STREAMS=32
    with pytest.raises(RuntimeError,match='scan limit'):
        with r.passive._locked():pass
    r.passive.MAX_STREAMS=4096;r.passive.MAX_TOTAL=1
    with pytest.raises(RuntimeError,match='scan limit'):
        with r.passive._locked():pass


def test_history_scan_time_budget_refuses_without_mutation(tmp_path):
    r=rig(tmp_path);before=snapshot(r.history.root);r.passive.MAX_SCAN_SECONDS=0
    assert call(r).status_code==503
    assert snapshot(r.history.root)==before
