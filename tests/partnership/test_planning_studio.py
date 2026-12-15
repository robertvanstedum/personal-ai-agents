"""Synthetic local Git remotes only; no personal records, credentials or network."""
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor

import pytest
from services.partnership_tasks import planning_studio as PS
from services.partnership_tasks.http_api import create_app
from tests.partnership.synth import service
from tests.partnership.test_professional_initiatives import _source


def git(p, *args):
    return subprocess.check_output(['git', '-C', str(p), *args], stderr=subprocess.DEVNULL).decode().strip()


def commit(p):
    git(p, 'add', '.')
    git(p, '-c', 'user.name=Fixture', '-c', 'user.email=fixture@localhost', 'commit', '--no-verify', '-qm', 'fixture')  # fixture shortcut past the writer-checkout guard


@pytest.fixture
def setup(tmp_path):
    seed = tmp_path / 'seed'; seed.mkdir()
    git(seed, 'init', '-q', '-b', 'main')
    existing = seed / 'initiatives/INIT-2026-0001-existing'; existing.mkdir(parents=True)
    meta = {'initiative_id': 'INIT-2026-0001', 'title': 'Existing', 'status': 'registered',
            'roadmap_authority': 'candidate', 'implementation_authority': 'none', 'custom': ['keep']}
    (existing/'initiative.json').write_text(json.dumps(meta))
    (existing/'README.md').write_text('original\n')
    (seed/'notes.txt').write_text('unrelated')
    # A reserved prefix without metadata must not be reused.
    other = seed / 'initiatives/INIT-2026-0011-history'; other.mkdir()
    (other/'README.md').write_text('historical')
    commit(seed)
    remote = tmp_path/'remote.git'
    subprocess.run(['git','clone','-q','--bare',str(seed),str(remote)], check=True)
    checkout = tmp_path/'writer'
    subprocess.run(['git','clone','-q',str(remote),str(checkout)], check=True)
    svc = service(tmp_path/'tasks')
    svc.bindings._by_hash = {k:replace(b, planning_initiatives=frozenset({'read','write'}) if b.seat in ('mc','cos') else frozenset())
                            for k,b in svc.bindings._by_hash.items()}
    principal=svc.bindings.resolve('tok-cos', svc._clock()).principal
    repo = PS.Repository(checkout, principal=principal, environment=svc.environment, verify_private=lambda:True,
                         clock=lambda:datetime(2026,11,28,tzinfo=timezone.utc))
    assert _source(svc, 'SE-owner-cos', 'cos-history')['outcome']=='accepted'
    assert _source(svc, 'SE-owner-mc', 'mc-floor')['outcome']=='accepted'
    client=create_app(svc, planning_repository=repo, initiatives_root=tmp_path/'pi').test_client()
    def call(seat, op, args, scope='personal'):
        return client.post('/v1/planning-initiatives',json={'operation':op,'scope':scope,'arguments':args},
                           headers={'Authorization':'Bearer tok-'+seat})
    return repo, svc, call, remote, checkout


@pytest.mark.parametrize('seat', ['cos','mc'])
def test_both_create_and_update_authoritative_repo(setup,seat):
    repo,svc,call,remote,checkout=setup
    original_index=git(checkout,'write-tree')
    r=call(seat,'create',{'title':'New work','content':'# New\nDetails.','source_event_id':'SE-owner-'+seat})
    assert r.status_code==200,r.json
    iid=r.json['initiative_id']; assert iid=='INIT-2026-0012'
    assert git(remote,'show','main:initiatives/'+iid+'-new-work/README.md')=='# New\nDetails.'
    read=call(seat,'read',{'initiative_id':'INIT-2026-0001'}).json
    r=call(seat,'update',{'initiative_id':'INIT-2026-0001','document':'README.md','content':'changed',
                          'expected_revision':read['revision'],'source_event_id':'SE-owner-'+seat})
    assert r.status_code==200,r.json
    after=call(seat,'read',{'initiative_id':'INIT-2026-0001'}).json
    for key in ('status','roadmap_authority','implementation_authority','custom'):
        assert after['metadata'][key]==read['metadata'][key]
    assert after['content']=='changed'
    assert git(checkout,'write-tree')==original_index
    assert (checkout/'initiatives/INIT-2026-0001-existing/README.md').read_text()=='original\n'
    assert git(remote,'show','main:notes.txt')=='unrelated'
    assert not (Path(svc.root)/'professional-initiatives').exists() if hasattr(svc,'root') else True


@pytest.mark.parametrize('seat', ['cos','mc'])
def test_create_records_owner_requested_metadata_and_seat_steward(setup, seat):
    """Issue 762: the tool schema offers metadata on create; the service refused it."""
    _,_,call,remote,_=setup
    r=call(seat,'create',{'title':'Operations','content':'# Ops','source_event_id':'SE-owner-'+seat})
    assert r.status_code==200,r.json
    plain=json.loads(git(remote,'show','main:initiatives/'+r.json['initiative_id']+'-operations/initiative.json'))
    assert plain['steward']==seat and plain['status']=='captured' and plain['release_target'] is None
    r=call(seat,'create',{'title':'Operations two','content':'# Ops','steward':'Master Craftsman','status':'registered',
                          'release_target':'Post-1.2','next_gate':'owner reviews the spec',
                          'source_event_id':'SE-owner-'+seat})
    assert r.status_code==200,r.json
    assert r.json['metadata_fields_changed']==['next_gate','release_target','status','steward']
    meta=json.loads(git(remote,'show','main:initiatives/'+r.json['initiative_id']+'-operations-two/initiative.json'))
    assert (meta['steward'],meta['status'],meta['release_target'],meta['next_gate'])==(
        'Master Craftsman','registered','Post-1.2','owner reviews the spec')
    assert meta['title']=='Operations two' and meta['origin']['filed_by']==seat and meta['decision_owner']=='Robert'
    assert meta['implementation_authority']=='none' and meta['roadmap_authority']=='none'


@pytest.mark.parametrize('args,code', [
    ({'title':'No content'}, 'planning_arguments_missing'),
    ({'content':'No title'}, 'planning_arguments_missing'),
    ({'title':'T','content':'C','initiative_id':'INIT-2026-0001'}, 'planning_arguments_unexpected'),
    ({'title':'T','content':'C','document':'NOW.md'}, 'planning_arguments_unexpected'),
    ({'title':'T','content':'C','origin':{'filed_by':'robert'}}, 'planning_arguments_unexpected'),
    ({'title':'T','content':'C','runtime_grants':['execute']}, 'planning_arguments_unexpected'),
    ({'title':'T','content':'C','status':{'invalid':True}}, 'planning_text_invalid'),
])
def test_create_refusals_name_what_was_wrong_and_write_nothing(setup, args, code):
    _,_,call,remote,_=setup
    r=call('mc','create',{**args,'source_event_id':'SE-owner-mc'})
    assert r.status_code==422 and r.json['error']==code, r.json
    assert git(remote,'rev-list','--count','main')=='1'


def test_retry_single_effect_and_stale_conflict(setup):
    repo,svc,call,remote,_=setup
    args={'title':'New','content':'body','source_event_id':'SE-owner-cos'}
    a=call('cos','create',args).json
    b=call('cos','create',args).json
    assert a['initiative_id']==b['initiative_id'] and b['replayed']
    assert git(remote,'rev-list','--count','main')=='2'
    old=call('mc','read',{'initiative_id':'INIT-2026-0001'}).json
    data={'initiative_id':'INIT-2026-0001','document':'README.md','content':'v2',
          'expected_revision':old['revision'],'source_event_id':'SE-owner-cos'}
    assert call('cos','update',data).status_code==200
    data.update(content='stale v3',source_event_id='SE-owner-mc')
    r=call('mc','update',data); assert r.status_code==422 and r.json['error']=='planning_revision_conflict'


@pytest.mark.parametrize('seat,source,scope',[('worker','SE-owner-cos','personal'),('cos','SE-owner-mc','personal'),
                                             ('mc','SE-owner-cos','personal'),('cos','SE-owner-cos','shared:build')])
def test_auth_boundaries(setup,seat,source,scope):
    _,_,call,remote,_=setup
    r=call(seat,'create',{'title':'x','content':'y','source_event_id':source},scope)
    assert r.status_code==403
    assert git(remote,'rev-list','--count','main')=='1'


def test_disabled_binding_and_wrong_owner_environment(setup):
    repo,svc,call,remote,_=setup
    args={'title':'x','content':'y','source_event_id':'SE-owner-cos'}
    repo.principal='someone-else'; assert call('cos','create',args).status_code==403
    repo.principal=svc.bindings.resolve('tok-cos',svc._clock()).principal
    repo.environment='prod'; assert call('cos','create',args).status_code==403
    repo.environment=svc.environment
    svc.bindings._by_hash={k:replace(b, planning_initiatives=frozenset()) for k,b in svc.bindings._by_hash.items()}
    assert call('cos','create',args).status_code==403


@pytest.mark.parametrize('seat', ['cos','mc'])
def test_plan_md_can_be_created_and_kept_current(setup, seat):
    # INIT-2026-0026 plan need 3: the one-page plan at an initiative's root, owner-requested like any other write.
    _,_,call,remote,_=setup
    read=call(seat,'read',{'initiative_id':'INIT-2026-0001','document':'PLAN.md'}).json
    assert read['content'] is None
    r=call(seat,'update',{'initiative_id':'INIT-2026-0001','document':'PLAN.md','content':'# Plan\nv1',
                          'expected_revision':read['revision'],'source_event_id':'SE-owner-'+seat})
    assert r.status_code==200,r.json
    assert git(remote,'show','main:initiatives/INIT-2026-0001-existing/PLAN.md')=='# Plan\nv1'
    again=call(seat,'read',{'initiative_id':'INIT-2026-0001','document':'PLAN.md'}).json
    assert again['content']=='# Plan\nv1'
    stale=call(seat,'update',{'initiative_id':'INIT-2026-0001','document':'PLAN.md','content':'# Plan\nv2',
                              'expected_revision':read['revision'],'source_event_id':'SE-owner-'+seat})
    assert stale.status_code!=200
    ok=call(seat,'update',{'initiative_id':'INIT-2026-0001','document':'PLAN.md','content':'# Plan\nv2',
                           'expected_revision':again['revision'],'source_event_id':'SE-owner-'+seat})
    assert ok.status_code==200,ok.json


@pytest.mark.parametrize('seat',['cos','mc'])
def test_a_new_document_takes_the_readme_revision_and_an_existing_one_does_not(setup,seat):
    """Production, 7 Dec: create, then "save PLAN.md and archive it", was refused as a conflict with nothing changed."""
    _,_,call,remote,_=setup
    plan='main:initiatives/INIT-2026-0001-existing/PLAN.md'
    def save(content,revision,**more):
        return call(seat,'update',{'initiative_id':'INIT-2026-0001','document':'PLAN.md','content':content,
                                   'expected_revision':revision,'source_event_id':'SE-owner-'+seat,**more})
    readme=call(seat,'read',{'initiative_id':'INIT-2026-0001'}).json['revision']
    first=save('v1',readme,status='archived')
    assert first.status_code==200 and git(remote,'show',plan)=='v1'
    read=call(seat,'read',{'initiative_id':'INIT-2026-0001','document':'PLAN.md'}).json
    assert read['metadata']['status']=='archived' and read['revision']==first.json['revision']
    old=save('v2',readme)                                              # the metadata has changed since
    assert old.status_code==422 and old.json['error']=='planning_revision_conflict'
    now=call(seat,'read',{'initiative_id':'INIT-2026-0001'}).json['revision']
    other=save('v3',now)                                               # current, but not this document's: its text was not read
    assert other.status_code==422 and other.json['error']=='planning_revision_is_for_readme_read_this_document'
    assert git(remote,'show',plan)=='v1'
    assert save('v4',read['revision']).status_code==200 and git(remote,'show',plan)=='v4'


@pytest.mark.parametrize('seat',['cos','mc'])
def test_a_new_document_with_an_old_readme_revision_cannot_undo_newer_metadata(setup,seat):
    _,_,call,remote,_=setup
    def update(**more):
        return call(seat,'update',{'initiative_id':'INIT-2026-0001','source_event_id':'SE-owner-'+seat,**more})
    old=call(seat,'read',{'initiative_id':'INIT-2026-0001'}).json['revision']
    assert update(expected_revision=old,status='active').status_code==200
    head=git(remote,'rev-parse','main')
    late=update(document='PLAN.md',content='v1',expected_revision=old,status='archived')
    assert late.status_code==422 and late.json['error']=='planning_revision_conflict'
    assert git(remote,'rev-parse','main')==head                        # no PLAN.md, and the status is still active
    read=call(seat,'read',{'initiative_id':'INIT-2026-0001','document':'PLAN.md'}).json
    assert read['content'] is None and read['metadata']['status']=='active'


@pytest.mark.parametrize('document',['plan.md','sub/PLAN.md','PLAN.md/x','../PLAN.md'])
def test_only_the_root_plan_md_is_allowed(setup,document):
    _,_,call,remote,_=setup
    r=call('cos','update',{'initiative_id':'INIT-2026-0001','document':document,'content':'bad',
                          'expected_revision':'anything','source_event_id':'SE-owner-cos'})
    assert r.status_code==422
    assert git(remote,'rev-list','--count','main')=='1'


@pytest.mark.parametrize('document',['../README.md','documents/../../notes.txt','initiative.json','/tmp/x','sources/a.md','documents/../a.md'])
def test_path_escape_refused(setup,document):
    _,_,call,remote,_=setup
    r=call('cos','update',{'initiative_id':'INIT-2026-0001','document':document,'content':'bad',
                          'expected_revision':'anything','source_event_id':'SE-owner-cos'})
    assert r.status_code==422
    assert git(remote,'rev-list','--count','main')=='1'


def test_public_unknown_or_revoked_destination_refused(setup):
    repo,_,call,remote,_=setup
    repo.verify_private=lambda:None
    r=call('mc','create',{'title':'x','content':'y','source_event_id':'SE-owner-mc'})
    assert r.status_code==422 and r.json['error']=='planning_private_destination_unverified'
    assert git(remote,'rev-list','--count','main')=='1'


def test_lost_push_response_reconciles(setup,monkeypatch):
    repo,_,call,remote,_=setup
    real=repo._git
    def lost(*args,**kwargs):
        result=real(*args,**kwargs)
        if args[0]=='push': raise PS.Unavailable('lost')
        return result
    monkeypatch.setattr(repo,'_git',lost)
    args={'title':'new','content':'once','source_event_id':'SE-owner-mc'}
    a=call('mc','create',args)
    assert a.status_code==200,a.json
    assert call('mc','create',args).json['initiative_id']==a.json['initiative_id']
    assert git(remote,'rev-list','--count','main')=='2'


def test_concurrent_creates_reserve_unique_numbers(setup):
    repo,_,_,remote,_=setup
    def create(n):
        return repo.write('create',{'title':'Idea '+str(n),'content':'body'},operation_id=f'{n:064x}',
                          source={'id':str(n)},seat='mc',validate=lambda:None)
    with ThreadPoolExecutor(max_workers=2) as ex:
        results=list(ex.map(create,[1,2]))
    assert {r['initiative_id'] for r in results}=={'INIT-2026-0012','INIT-2026-0013'}


def test_pi_mc_permission_unchanged(setup):
    _,svc,_,_,_=setup
    client=create_app(svc, initiatives_root=Path('/tmp/unused-path-a-test-pi')).test_client()
    r=client.post('/v1/professional-initiatives',json={'operation':'file','scope':'personal',
        'arguments':{'title':'x','summary':'y','source_event_id':'SE-owner-mc'}},headers={'Authorization':'Bearer tok-mc'})
    assert r.status_code==403


def test_later_turn_exact_receipt_after_push_then_failed_refresh(setup, monkeypatch):
    repo,svc,call,remote,_=setup
    original=repo._refresh
    count=0
    def fail_after_push():
        nonlocal count
        count+=1
        if count==2: raise PS.Unavailable('network')
        return original()
    monkeypatch.setattr(repo,'_refresh',fail_after_push)
    args={'title':'One initiative','content':'body','source_event_id':'SE-owner-cos'}
    r=call('cos','create',args)
    assert r.status_code==503 and len(r.json['operation_id'])==64,r.json
    opid=r.json['operation_id']
    assert opid==PS.operation_id(svc.environment,'cos','SE-owner-cos','create',{'title':'One initiative','content':'body'})
    # Later turn, including through other core partner: lookup does not create/write.
    recovered=call('mc','receipt',{'operation_id':opid})
    assert recovered.status_code==200 and recovered.json['initiative_id']=='INIT-2026-0012'
    assert git(remote,'rev-list','--count','main')=='2'


def test_multiple_push_destinations_refused_before_metadata_request(setup, tmp_path, monkeypatch):
    repo,svc,_,_,checkout=setup
    expected='https://github.com/example/private-planning.git'
    git(checkout,'remote','set-url','origin',expected)
    git(checkout,'remote','set-url','--add','--push','origin',expected)
    git(checkout,'remote','set-url','--add','--push','origin','https://github.com/example/public.git')
    token=tmp_path/'token';token.write_text('synthetic-token')
    config=tmp_path/'planning.json';config.write_text(json.dumps({'checkout':str(checkout),'repository':'example/private-planning',
        'branch':'main','principal':repo.principal,'environment':svc.environment,'token_file':str(token)}))
    import requests
    monkeypatch.setattr(requests,'get',lambda *a,**k:pytest.fail('must refuse before network'))
    bound=PS.from_config(config,svc.environment)
    assert bound.verify_private() is False



def test_cos_live_bound_chat_creates_reads_updates(setup, tmp_path):
    import hashlib
    from domains.cos.binding import BindingStore
    from domains.cos.history import History
    from domains.cos.store.writer import StoreWriter
    from domains.cos.task_tools import CosTaskTools
    from domains.cos.tool_listener import create_app as listener_app
    from services.partnership_tasks.client import TaskClient
    from tests.cos.test_cos_tasks_e2e import Session, TOKEN, owner_turn, call as tool_call
    repo,svc,_,remote,_=setup
    session=Session(create_app(svc,planning_repository=repo))
    history=History(tmp_path/'conversation','dev');history.ensure_default()
    bindings=BindingStore(tmp_path/'bindings.sqlite3','dev');bindings.start_epoch('e1');bindings.register_instance('a'*32)
    tools=CosTaskTools(platform=TaskClient('http://tasks:8772','tok-platform',session=session),
                       cos=TaskClient('http://tasks:8772','tok-cos',session=session),history=history,
                       environment=svc.environment,bindings=bindings)
    client=listener_app(bindings=bindings,writer=StoreWriter(tmp_path/'cos-store','dev'),
                        token_sha256=hashlib.sha256(TOKEN.encode()).hexdigest(),wait_s=0,task_tools=tools).test_client()
    owner_turn(history,bindings,'Create an official Planning Studio initiative for this.',n=1)
    created=tool_call(client,{'operation':'planning_create','title':'A real INIT','content':'# Brief\nOwner direction.'})
    assert created['status']=='done',created
    iid=created['data']['initiative_id']
    read=tool_call(client,{'operation':'planning_read','planning_id':iid},call_id='read1')
    assert read['status']=='done',read
    updated=tool_call(client,{'operation':'planning_update','planning_id':iid,'document':'README.md',
                    'content':'Changed by owner request','base_revision':read['data']['revision']},call_id='write2')
    assert updated['status']=='done',updated
    assert git(remote,'show','main:initiatives/'+iid+'-a-real-init/README.md')=='Changed by owner request'
    owner_turn(history,bindings,'Mark that initiative active; this is not a build instruction.',n=2)
    fresh=tool_call(client,{'operation':'planning_read','planning_id':iid},n=2,call_id='read2')
    changed=tool_call(client,{'operation':'planning_update','planning_id':iid,
                     'base_revision':fresh['data']['revision'],'status':'active'},n=2,call_id='status2')
    assert changed['status']=='done',changed
    assert changed['data']['metadata_fields_changed']==['status'] and not changed['data']['build_started']



def test_mc_adapter_keeps_recovery_handle_and_settles_definite_refusal(setup, monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace
    from core.mc_tools.tasks_adapter import TasksAdapter
    from services.partnership_tasks.client import TaskServiceUnavailable,TaskServiceRefused
    _,svc,_,_,_=setup
    b=SimpleNamespace(conversation_id='c-1',note_request_id='n-1')
    class Host:
        @contextmanager
        def _tx(self): yield None
        def _bind(self,*a):return b
        def _bind_again(self,*a):return b
        def _owner_words(self,*a):return 'Create an official initiative',None
        def _operation_id(self,*a):return 'host-operation'
    def effect(host,caller,binding,capability,canonical,op,steps,verify,done):
        # Exercise actual Writer.submit exception boundary with the existing lifecycle's result contract.
        for build in steps:
            target,command=build()
            try:result=target.submit(command)
            except TaskServiceUnavailable:return {'status':'unknown'}
            if result['outcome']!='accepted':return {'status':'refused','code':result['code']}
        return {'status':'done' if verify() else 'refused'}
    platform=SimpleNamespace(submit=lambda c:{'outcome':'accepted'})
    def unavailable(*a,**k):raise TaskServiceUnavailable('lost response')
    adapter=TasksAdapter(SimpleNamespace(planning_initiatives=unavailable),environment=svc.environment,
                         card_ref='a'*40,platform=platform)
    monkeypatch.setattr(adapter,'_effect',effect)
    args={'action':'create','title':'New','content':'Body'}
    unknown=adapter.planning_write(Host(),args,None)
    assert unknown['status']=='unknown' and len(unknown['data']['operation_id'])==64
    def denied(*a,**k):raise TaskServiceRefused('planning_revision_conflict')
    adapter.client.planning_initiatives=denied
    refused=adapter.planning_write(Host(),args,None)
    assert refused['status']=='refused' and refused['code']=='planning_revision_conflict'


def test_mc_read_stopped_during_request_does_not_return_content(setup):
    from contextlib import contextmanager
    from types import SimpleNamespace
    from core.mc_tools.tasks_adapter import TasksAdapter
    _,svc,_,_,_=setup
    class Host:
        @contextmanager
        def _tx(self):yield None
        def _bind(self,*a):return object()
        def _bind_again(self,*a):raise PermissionError('turn stopped')
    adapter=TasksAdapter(SimpleNamespace(planning_initiatives=lambda *a,**k:{'content':'private'}),
                         environment=svc.environment,card_ref='a'*40)
    with pytest.raises(PermissionError):adapter.planning_read(Host(),{'receipt_id':'a'*64},None)


@pytest.mark.parametrize('seat', ['cos', 'mc'])
def test_owner_requested_status_and_governance_preserve_document_and_identity(setup, seat):
    repo,svc,call,remote,_=setup
    before=call(seat,'read',{'initiative_id':'INIT-2026-0001'}).json
    args={'initiative_id':'INIT-2026-0001','expected_revision':before['revision'],
          'status':'active','roadmap_authority':'approved','implementation_authority':'approved',
          'next_gate':'Robert review before release','source_event_id':'SE-owner-'+seat}
    r=call(seat,'update',args)
    assert r.status_code==200,r.json
    after=call(seat,'read',{'initiative_id':'INIT-2026-0001'}).json
    assert after['content']==before['content']
    assert after['metadata']['status']=='active'
    assert after['metadata']['implementation_authority']=='approved'
    assert after['metadata']['custom']==before['metadata']['custom']
    assert r.json['written_by']==seat and r.json['requested_by']=='Robert'
    assert r.json['requested_from']['source_event_id']=='SE-owner-'+seat
    assert r.json['build_started'] is False and r.json['mirror_status']=='not_checked'
    assert r.json['paths']==['initiatives/INIT-2026-0001-existing/initiative.json']
    assert repo.reconcile()=={'writer':'ok','reconciliation':'ok','unresolved':0}
    # Same request is idempotent; another writer using the old revision is a conflict.
    assert call(seat,'update',args).json['replayed']
    args.update(status='archived')
    assert call(seat,'update',args).json['error']=='planning_revision_conflict'


@pytest.mark.parametrize('extra', [{'origin':{'filed_by':'robert'}}, {'created_at':'2020-01-01'},
                                   {'slug':'different'}, {'runtime_grants':['execute']}, {'status':{'invalid':True}}])
def test_metadata_update_cannot_rewrite_provenance_or_grant_runtime_access(setup,extra):
    _,_,call,remote,_=setup
    before=call('cos','read',{'initiative_id':'INIT-2026-0001'}).json
    r=call('cos','update',{'initiative_id':'INIT-2026-0001','expected_revision':before['revision'],
                          'source_event_id':'SE-owner-cos',**extra})
    assert r.status_code==422,r.json
    assert git(remote,'rev-list','--count','main')=='1'


def test_metadata_change_requires_owner_source(setup):
    _,_,call,remote,_=setup
    before=call('mc','read',{'initiative_id':'INIT-2026-0001'}).json
    r=call('mc','update',{'initiative_id':'INIT-2026-0001','status':'active','expected_revision':before['revision']})
    assert r.status_code==422 and r.json['error']=='planning_owner_source_required'
    assert git(remote,'rev-list','--count','main')=='1'


def test_distinct_writer_checkouts_race_without_duplicate_ids(setup,tmp_path,monkeypatch):
    from threading import Barrier
    repo,_,_,remote,_=setup
    second=tmp_path/'second-writer'
    subprocess.run(['git','clone','-q',str(remote),str(second)],check=True)
    other=PS.Repository(second,principal=repo.principal,environment=repo.environment,
                        verify_private=lambda:True,clock=repo.clock)
    barrier=Barrier(2)
    def wrap(real):
        count=0
        def run(*a,**kw):
            nonlocal count
            if a[0]=='push':
                count+=1
                if count==1:barrier.wait(timeout=20)
            return real(*a,**kw)
        return run
    for obj in (repo,other):monkeypatch.setattr(obj,'_git',wrap(obj._git))
    def create(pair):
        n,obj=pair
        return obj.write('create',{'title':f'Race {n}','content':'dummy'},operation_id=f'{n:064x}',
                         source={'id':str(n)},seat='mc',validate=lambda:None)
    with ThreadPoolExecutor(max_workers=2) as pool:result=list(pool.map(create,[(1,repo),(2,other)]))
    assert {r['initiative_id'] for r in result}=={'INIT-2026-0012','INIT-2026-0013'}
    assert git(remote,'rev-list','--count','main')=='3'


def test_health_reports_unknown_then_recovers_from_remote_receipt(setup,monkeypatch):
    repo,_,call,_,_=setup
    real=repo._refresh
    count=0
    def flaky():
        nonlocal count
        count+=1
        if count==2:raise PS.Unavailable('lost')
        return real()
    monkeypatch.setattr(repo,'_refresh',flaky)
    r=call('mc','create',{'title':'Recover me','content':'dummy','source_event_id':'SE-owner-mc'})
    assert r.status_code==503
    assert repo._outcomes()[r.json['operation_id']]['state']=='unknown'
    assert repo.reconcile()=={'writer':'ok','reconciliation':'ok','unresolved':0}


def test_health_keeps_unconfirmed_filing_red(setup,monkeypatch):
    repo,_,call,_,_=setup
    real=repo._git
    def no_push(*a,**kw):
        if a[0]=='push':raise PS.Unavailable('unreachable')
        return real(*a,**kw)
    monkeypatch.setattr(repo,'_git',no_push)
    r=call('mc','create',{'title':'Unconfirmed','content':'dummy','source_event_id':'SE-owner-mc'})
    assert r.status_code==503
    assert repo.reconcile()=={'writer':'failed','reconciliation':'failed','unresolved':1}


def _refuse(repo,call):
    r=call('mc','update',{'initiative_id':'INIT-2026-9999','expected_revision':'0'*64,'content':'dummy','source_event_id':'SE-owner-mc'})
    assert 400<=r.status_code<500
    last=max(repo._outcomes().values(),key=lambda v:v['sequence'])
    assert last['state']=='refused'


def test_health_stays_green_after_a_refused_filing(setup):
    """Production, 3 to 7 Dec: one refused create kept the writer red until the next save."""
    repo,_,call,_,_=setup
    healthy={'writer':'ok','reconciliation':'ok','unresolved':0}
    _refuse(repo,call)                                      # the only outcome on record
    assert repo.reconcile()==healthy
    assert call('mc','create',{'title':'Saved','content':'dummy','source_event_id':'SE-owner-mc'}).status_code==200
    _refuse(repo,call)                                      # after a save
    assert repo.reconcile()==healthy


def test_a_refusal_does_not_hide_an_unconfirmed_filing(setup,monkeypatch):
    repo,_,call,_,_=setup
    real=repo._git
    def no_push(*a,**kw):
        if a[0]=='push':raise PS.Unavailable('unreachable')
        return real(*a,**kw)
    monkeypatch.setattr(repo,'_git',no_push)
    assert call('mc','create',{'title':'Unconfirmed','content':'dummy','source_event_id':'SE-owner-mc'}).status_code==503
    _refuse(repo,call)
    assert repo.reconcile()=={'writer':'failed','reconciliation':'failed','unresolved':1}


def test_monitor_unreachable_writer_is_failed_in_watchdog(tmp_path):
    from scripts.jobs.planning_health import run
    from core.jobs.status import read_status
    def unavailable():raise RuntimeError('unreachable')
    assert run(tmp_path,'dev',check=unavailable)==1
    for jid in ('planning-writer-dev','planning-reconcile-dev'):
        assert read_status(tmp_path,jid+'.json',jid)['state']=='failed'


def test_writer_secret_and_github_egress_are_isolated():
    import yaml
    root=Path(__file__).resolve().parents[2]
    overlay=yaml.safe_load((root/'docker-compose.planning-writer.yml').read_text())
    writer=overlay['services']['partnership-tasks']
    assert writer['volumes'][0]['target']=='/run/secrets/planning-writer'
    assert writer['volumes'][0]['read_only'] and not writer['volumes'][0]['bind']['create_host_path']
    assert 'default' not in writer['networks'] and 'planning-egress-out' not in writer['networks']
    assert overlay['networks']['planning-writer-private']['internal'] is True
    assert set(overlay['services'])=={'partnership-tasks','planning-egress'}
    egress=overlay['services']['planning-egress']
    assert not egress.get('volumes') and not egress.get('ports')
    assert egress['environment']['EGRESS_ALLOW']=='github.com,api.github.com'


def test_coordination_design_reads_are_scoped_and_read_only(setup):
    _,_,call,remote,checkout=setup
    iid='INIT-2026-0024'
    folder=checkout/'initiatives'/(iid+'-coordination')
    folder.mkdir()
    (folder/'initiative.json').write_text(json.dumps({'initiative_id':iid,'title':'Coordination'}))
    for doc in PS.COORDINATION_READS:
        (folder/doc).parent.mkdir(exist_ok=True)
        (folder/doc).write_text('Design '+doc)
    commit(checkout)
    git(checkout,'push','origin','main')
    before=git(remote,'rev-parse','main')
    for seat in ('mc','cos'):
        first=call(seat,'read',{'initiative_id':iid})
        assert first.status_code==200,first.json
        assert first.json['document']=='00_START_HERE.md'
        assert first.json['repository_commit']==before
        for doc in ('49_MC_HANDOFFS_OF_SAVED_WORK_CANDIDATE_5.md',
                    '00_START_HERE.md','44_MINIMOI_1.3_ARCHITECTURE_AGENT_COORDINATION_AND_CONTINUITY.md',
                    '43_COORDINATION_REVIEW_v0.4_2026-12-13/01_DESIGN.md',
                    '43_COORDINATION_REVIEW_v0.4_2026-12-13/17_LAYER_DECISION.md'):
            args={'initiative_id':iid,'document':doc}
            r=call(seat,'read',args)
            assert r.status_code==200 and r.json['content']=='Design '+doc
            w=call(seat,'update',{**args,'content':'replace','expected_revision':r.json['revision'],
                                  'source_event_id':'SE-owner-'+seat})
            assert w.status_code==422,w.json
    assert git(remote,'rev-parse','main')==before
    assert call('mc','read',{'initiative_id':iid,'document':'README.md'}).json['content'] is None


def test_numbered_design_paths_do_not_expand_other_reads(setup):
    _,_,call,_,_=setup
    for iid,doc in [('INIT-2026-0001','00_START_HERE.md'),('INIT-2026-0024','../00_START_HERE.md'),
                    ('INIT-2026-0024','43_PRIVATE/01_OTHER.md'),('INIT-2026-0024','99_PRIVATE.md'),
                    ('INIT-2026-0024','43_COORDINATION_REVIEW_v0.4_2026-12-13/../00_START_HERE.md')]:
        assert call('mc','read',{'initiative_id':iid,'document':doc}).status_code==422


def test_writable_documents_still_work_after_read_document_addition(setup):
    """Existing writable document paths (README.md, PLAN.md, documents/) are unaffected."""
    _,_,call,remote,_=setup
    # README.md read still works
    r=call('cos','read',{'initiative_id':'INIT-2026-0001','document':'README.md'})
    assert r.status_code==200 and r.json['content']=='original\n'
    # PLAN.md write still works
    r=call('cos','update',{'initiative_id':'INIT-2026-0001','document':'PLAN.md','content':'# Plan',
                          'expected_revision':r.json['revision'],'source_event_id':'SE-owner-cos'})
    assert r.status_code==200,r.json


def test_health_requires_running_http_listener(monkeypatch):
    from services.partnership_tasks import planning_health as health
    class Repo:
        def reconcile(self):return {'writer':'ok','reconciliation':'ok','unresolved':0}
    monkeypatch.setattr(health,'from_config',lambda *a:Repo())
    monkeypatch.setattr(health,'urlopen',lambda *a,**kw:(_ for _ in ()).throw(OSError('unreachable')))
    assert health.check()['writer']=='failed'
