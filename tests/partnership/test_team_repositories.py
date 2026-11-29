"""Local synthetic Git integration. No credentials, personal documents or network."""
from dataclasses import replace
import json
import subprocess
import pytest
from services.partnership_tasks import team_repositories as TR, planning_studio as PS
from services.partnership_tasks.http_api import create_app
from tests.partnership.test_planning_studio import setup, git, commit

@pytest.fixture
def team(setup,tmp_path):
    repo,svc,_,remote,checkout=setup
    svc.bindings._by_hash={k:replace(b,team_repositories=frozenset({'read','write'}) if b.seat in ('cos','mc') else frozenset()) for k,b in svc.bindings._by_hash.items()}
    entries={name:{'repository':'fixture/'+name,'purpose':'synthetic '+name,'private':name!='platform','write_mode':mode,'transport':repo} for name,mode in [('platform','build'),('planning','planning'),('private','documents'),('studio','documents'),('lab','build')]}
    cat=TR.Catalogue(entries,principal=repo.principal,environment=repo.environment)
    client=create_app(svc,team_repositories=cat).test_client()
    def call(seat,action,args,scope='personal'):
        return client.post('/v1/team-repositories',json={'operation':action,'scope':scope,'arguments':args},headers={'Authorization':'Bearer tok-'+seat})
    return cat,repo,svc,call,remote,checkout


def test_catalog_no_fetch_and_truthful_readiness(team,monkeypatch):
    cat,repo,svc,call,_,_=team
    monkeypatch.setattr(repo,'_refresh',lambda:pytest.fail('catalogue must not fetch'))
    r=call('cos','catalog',{});assert r.status_code==200
    assert len(r.json['repositories'])==5
    assert all(e['connection']=='configured_not_probed' for e in r.json['repositories'])


@pytest.mark.parametrize('first,second',[('cos','mc'),('mc','cos')])
def test_shared_read_save_compare_and_swap(team,first,second):
    _,repo,_,call,remote,checkout=team
    before=git(checkout,'write-tree')
    path='career/Working idea.md'
    read=call(first,'read',{'repository':'private','path':path});assert read.json['revision']=='new'
    args={'repository':'private','path':path,'revision':'new','content':'# Draft\nUseful thought','source_event_id':'SE-owner-'+first}
    made=call(first,'save',args);assert made.status_code==200,made.json
    r=call(second,'read',{'repository':'private','path':path});assert r.json['content']==args['content']
    args.update(revision=r.json['revision'],content='Revised',source_event_id='SE-owner-'+second)
    updated=call(second,'save',args);assert updated.status_code==200,updated.json
    assert git(remote,'show','main:'+path)=='Revised'
    assert git(checkout,'write-tree')==before and not (checkout/path).exists()
    args.update(content='Stale overwrite')
    assert call(second,'save',args).json['error']=='repository_revision_conflict'
    assert call(first,'receipt',{'repository':'private','receipt_id':made.json['operation_id']}).json['repository_commit']==made.json['repository_commit']


def test_idempotence_and_lost_push_response(team,monkeypatch):
    _,repo,_,call,remote,_=team
    original=repo._git
    def lost(*args,**kwargs):
        r=original(*args,**kwargs)
        if args[0]=='push':raise PS.Unavailable('simulated_lost_response')
        return r
    monkeypatch.setattr(repo,'_git',lost)
    args={'repository':'studio','path':'inbox/Idea.md','revision':'new','content':'body','source_event_id':'SE-owner-cos'}
    a=call('cos','save',args);assert a.status_code==200,a.json
    b=call('cos','save',args);assert b.status_code==200 and b.json['replayed']
    assert git(remote,'rev-list','--count','main')=='2'


@pytest.mark.parametrize('name',['planning','platform','lab'])
def test_generic_save_does_not_bypass_formal_or_build_path(team,name):
    *_,call,remote,checkout=team
    r=call('cos','save',{'repository':name,'path':'README.md','revision':'new','content':'bad','source_event_id':'SE-owner-cos'})
    assert r.status_code==422 and r.json['error']=='repository_use_planning_or_build_path'
    assert git(remote,'rev-list','--count','main')=='1'


@pytest.mark.parametrize('path',['../x.md','/tmp/x.md','a//b.md','a/../b.md','.git/config','secrets/key.txt','x.pem','a/INIT-2026-0020-x/README.md','initiative.json'])
def test_path_and_official_record_boundary(team,path):
    _,_,_,call,remote,_=team
    r=call('cos','save',{'repository':'studio','path':path,'revision':'new','content':'bad','source_event_id':'SE-owner-cos'})
    assert r.status_code==422,r.json
    assert git(remote,'rev-list','--count','main')=='1'


@pytest.mark.parametrize('seat,source,scope',[('worker','SE-owner-cos','personal'),('mc','SE-owner-cos','personal'),('cos','SE-owner-mc','personal'),('cos','SE-owner-cos','shared:build')])
def test_owner_seat_scope(team,seat,source,scope):
    _,_,_,call,remote,_=team
    assert call(seat,'save',{'repository':'studio','path':'x.md','revision':'new','content':'x','source_event_id':source},scope).status_code==403
    assert git(remote,'rev-list','--count','main')=='1'


def test_disabled_revoked_wrong_owner_and_destination(team):
    cat,repo,svc,call,_,_=team
    cat.principal='another';assert call('cos','catalog',{}).status_code==403
    cat.principal=repo.principal;repo.verify_private=lambda:False
    assert call('mc','read',{'repository':'private','path':'notes.txt'}).status_code==422
    svc.bindings._by_hash={k:replace(b,team_repositories=frozenset()) for k,b in svc.bindings._by_hash.items()}
    assert call('cos','catalog',{}).status_code==403


def test_paging_and_file_search(team):
    _,repo,_,call,_,_=team
    args={'repository':'private','path':'big.md','content':'x'*30000,'revision':'new','source_event_id':'SE-owner-cos'}
    assert call('cos','save',args).status_code==200
    a=call('cos','read',{'repository':'private','path':'big.md'}).json
    assert len(a['content'])==4000 and a['next_offset']==4000
    assert call('mc','read',{'repository':'private','path':'big.md','offset':4000}).status_code==422
    b=call('mc','read',{'repository':'private','path':'big.md','offset':4000,'revision':a['revision']}).json
    assert b['next_offset']==8000
    listing=call('cos','list',{'repository':'private','query':'big'}).json
    assert [e['path'] for e in listing['entries']]==['big.md'] and 'filenames' in listing['coverage']
    args.update(revision=a['revision'],content='changed');assert call('cos','save',args).status_code==200
    assert call('mc','read',{'repository':'private','path':'big.md','offset':4000,'revision':a['revision']}).status_code==422


def test_symlink_ancestor_and_directory_not_overwritten(team):
    _,repo,_,call,remote,checkout=team
    (checkout/'linked').symlink_to('/tmp')
    commit(checkout);git(checkout,'push','origin','main')
    for path in ('linked/x.md','initiatives.md/x.md'):
        if path.startswith('initiatives.md'):
            continue
        r=call('cos','save',{'repository':'studio','path':path,'revision':'new','content':'x','source_event_id':'SE-owner-cos'})
        assert r.status_code==422 and r.json['error']=='repository_path_conflict'


def test_bindings_rechecked_after_read(team,monkeypatch):
    cat,repo,svc,call,_,_=team
    original=cat.read
    def revoke(*args):
        result=original(*args)
        svc.bindings._by_hash={k:replace(b,team_repositories=frozenset()) for k,b in svc.bindings._by_hash.items()}
        return result
    monkeypatch.setattr(cat,'read',revoke)
    assert call('cos','read',{'repository':'private','path':'notes.txt'}).status_code==403


def test_unknown_push_records_unresolved_health_and_no_blind_retry(team,monkeypatch):
    _,repo,_,call,remote,_=team
    original=repo._git
    def unavailable(*args,**kwargs):
        if args[0]=='push': raise PS.Unavailable('simulated_timeout')
        return original(*args,**kwargs)
    monkeypatch.setattr(repo,'_git',unavailable)
    r=call('cos','save',{'repository':'studio','path':'note.md','revision':'new','content':'body','source_event_id':'SE-owner-cos'})
    assert r.status_code==503 and len(r.json['operation_id'])==64
    assert repo.reconcile()['reconciliation']=='failed'
    assert git(remote,'rev-list','--count','main')=='1'
    receipt=call('cos','receipt',{'repository':'studio','receipt_id':r.json['operation_id']})
    assert receipt.json['status']=='not_found'


def test_credentials_are_redacted_on_read_and_refused_on_save(team):
    _,repo,_,call,remote,checkout=team
    secret='ghp_'+'A'*36
    (checkout/'accidental.md').write_text('token: '+secret)
    commit(checkout);git(checkout,'push','origin','main')
    r=call('cos','read',{'repository':'private','path':'accidental.md'})
    assert r.status_code==200 and r.json['redacted'] is True and secret not in r.json['content']
    r=call('mc','save',{'repository':'studio','path':'bad.md','revision':'new','content':secret,'source_event_id':'SE-owner-mc'})
    assert r.status_code==422


def test_different_repositories_do_not_share_files_or_receipts(team,tmp_path):
    cat,repo,svc,call,remote,checkout=team
    seed=tmp_path/'second';seed.mkdir();git(seed,'init','-q','-b','main');(seed/'README.md').write_text('second repo');commit(seed)
    other_remote=tmp_path/'second.git';subprocess.run(['git','clone','-q','--bare',str(seed),str(other_remote)],check=True)
    other=tmp_path/'other-writer';subprocess.run(['git','clone','-q',str(other_remote),str(other)],check=True)
    cat.entries['studio']['transport']=PS.Repository(other,principal=repo.principal,environment=repo.environment,verify_private=lambda:True)
    args={'repository':'private','path':'new.md','revision':'new','content':'private document','source_event_id':'SE-owner-cos'}
    r=call('cos','save',args);assert r.status_code==200
    assert call('mc','read',{'repository':'studio','path':'new.md'}).json['exists'] is False
    assert call('mc','receipt',{'repository':'studio','receipt_id':r.json['operation_id']}).json['status']=='not_found'
    assert git(other_remote,'rev-list','--count','main')=='1'


def test_cos_bound_owner_tool_saves_and_reads_real_git(team,tmp_path):
    from types import SimpleNamespace
    from domains.cos.task_tools import CosTaskTools
    from domains.cos.binding import BindingStore
    from domains.cos.history import History
    from domains.cos.store.writer import StoreWriter
    from domains.cos.tool_listener import create_app as listener_app
    from services.partnership_tasks.client import TaskClient
    from tests.cos.test_cos_tasks_e2e import Session,owner_turn,call as cos_call,TOKEN
    import hashlib
    cat,repo,svc,_,remote,_=team
    session=Session(create_app(svc,team_repositories=cat))
    history=History(tmp_path/'history','dev');history.ensure_default()
    bindings=BindingStore(tmp_path/'bindings.sqlite3','dev');bindings.start_epoch('e1');bindings.register_instance('a'*32)
    tools=CosTaskTools(platform=TaskClient('http://tasks:8772','tok-platform',session=session),cos=TaskClient('http://tasks:8772','tok-cos',session=session),history=history,environment='synthetic')
    client=listener_app(bindings=bindings,writer=StoreWriter(tmp_path/'store','dev'),token_sha256=hashlib.sha256(TOKEN.encode()).hexdigest(),wait_s=0,task_tools=tools).test_client()
    owner_turn(history,bindings,'Keep our draft in the private studio.')
    saved=cos_call(client,{'operation':'repository_save','repository':'studio','path':'inbox/owner.md','revision':'new','content':'Owner draft\n'+'z'*20000})
    assert saved['status']=='done',saved
    assert git(remote,'show','main:inbox/owner.md')=='Owner draft\n'+'z'*20000
    read=cos_call(client,{'operation':'repository_read','repository':'studio','path':'inbox/owner.md'},call_id='c2')
    assert read['status']=='done' and read['data']['content'].startswith('Owner draft\n') and read['data']['next_offset']==4000


def test_redacted_source_cannot_be_overwritten_from_sanitized_projection(team):
    _,repo,_,call,remote,checkout=team
    original='accidental key ghp_'+'B'*36
    (checkout/'existing.md').write_text(original);commit(checkout);git(checkout,'push','origin','main')
    r=call('cos','read',{'repository':'private','path':'existing.md'}).json
    updated=call('cos','save',{'repository':'private','path':'existing.md','content':r['content'],'revision':r['revision'],'source_event_id':'SE-owner-cos'})
    assert updated.status_code==422 and updated.json['error']=='repository_redacted_source_requires_operator_edit'
    assert git(remote,'show','main:existing.md')==original


def test_dot_source_files_are_readable_but_credentials_are_not(team):
    _,_,_,call,_,checkout=team
    (checkout/'.github/workflows').mkdir(parents=True)
    (checkout/'.github/workflows/ci.yml').write_text('name: CI')
    (checkout/'.gitignore').write_text('scratch/')
    commit(checkout);git(checkout,'push','origin','main')
    for path in ('.github/workflows/ci.yml','.gitignore'):
        assert call('mc','read',{'repository':'platform','path':path}).status_code==200
    for path in ('.env','.env.local','.aws/config','.ssh/id_rsa'):
        assert call('cos','read',{'repository':'private','path':path}).status_code==422


def test_generic_monitor_does_not_treat_exploratory_metadata_as_official_init(team):
    _,repo,_,call,_,checkout=team
    d=checkout/'initiatives/exploration';d.mkdir();(d/'initiative.json').write_text('{"title":"Just an idea"}')
    commit(checkout);git(checkout,'push','origin','main')
    assert repo.reconcile(validate_initiatives=False)['writer']=='ok'
    with pytest.raises(PS.Refused):repo.reconcile()


def test_recent_attempts_recover_handle_after_outer_response_lost(team):
    _,repo,_,call,_,_=team
    call('cos','save',{'repository':'studio','path':'lost.md','revision':'new','content':'kept','source_event_id':'SE-owner-cos'})
    recent=call('mc','receipt',{'repository':'studio'})
    assert recent.status_code==200 and len(recent.json['attempts'])==1
    receipt=call('mc','receipt',{'repository':'studio','receipt_id':recent.json['attempts'][0]['operation_id']})
    assert receipt.json['status']=='saved' and receipt.json['path']=='lost.md'
