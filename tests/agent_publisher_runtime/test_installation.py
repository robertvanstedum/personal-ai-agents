from dataclasses import replace
import hashlib,json
from pathlib import Path
from types import SimpleNamespace
import pytest
from tests.partnership.test_agent_work_publication import pg,pubrig,DSN,BASE
from tests.mc_tools.test_policy import EXAMPLE,authority
from core.mc_tools.policy import compile_policy
from core.minimoi_actions.enrollment import Subject
from services.agent_publisher_runtime.installation import PublisherInstallation,InstallationUnavailable,canonical
from services.agent_publisher_runtime.composition import compose_authority

pytestmark=pytest.mark.skipif(not DSN,reason='guarded disposable PG required')

def write(p,value):
    p.write_bytes(canonical(value));p.chmod(0o600);return str(p)

@pytest.fixture
def installation(pubrig,tmp_path):
    r=pubrig;r.pub=replace(r.pub,target_version='absent');root=tmp_path/'operator';root.mkdir(mode=0o700)
    for n in ('identity','tasks','disposable','disposable/git'):(root/n).mkdir(mode=0o700)
    policy=compile_policy(canonical(EXAMPLE),canonical(authority(EXAMPLE)))
    config=dict(schema='minimoi.publisher-installation/1',mode='local_disposable',installation=r.scope.installation,environment='dev',restore_epoch=r.scope.epoch,principal=r.scope.principal,task_id=r.pub.task_id,data_scope='personal',identity_root=str(root/'identity'),task_root=str(root/'tasks'),retained_root=str(r.kept.root),disposable_root=str(root/'disposable'),mc_policy_file=write(root/'mc.json',EXAMPLE),mc_authority_file=write(root/'mc-approval.json',authority(EXAMPLE)),activation_version=policy.version,publisher_policy=dict(required_checks=['unit'],different_review_family=True,different_failure_domain=True),role_requirements={role:dict(profile='profile',runtime_digest='e'*64) for role in ('author','test','review','publisher','verifier')},credentials=dict(publisher='publisher.token',verifier='verifier.token',broker='broker.token'),broker_binding_id='bind-runtime-broker',checks=dict(unit=['/usr/bin/true']),timeout_s=5,targets={'local-approved':dict(kind='local_git',version='absent',path=str(root/'disposable/git'),ref='refs/heads/publisher/fixture')},worker_id='publisher-service',candidate_contract='minimoi.publication_candidate/1')
    cp=write(root/'publisher.json',config)
    approval=dict(schema='minimoi.publisher-installation-approval/1',installation=r.scope.installation,environment='dev',restore_epoch=r.scope.epoch,principal=r.scope.principal,config_sha256=hashlib.sha256(canonical(config)).hexdigest(),approved_by='synthetic-owner',approved_at='2026-12-04T00:00:00Z',ref='synthetic-reviewed-config')
    ap=write(root/'publisher-approval.json',approval)
    with r.c.cursor() as cur:
        sql=(BASE/'core/mc_tools/sql/006_tool_policy.sql').read_text();start=sql.index('CREATE TABLE IF NOT EXISTS guild.mc_tool_policy');end=sql.index(');',start)+2
        cur.execute(sql[start:end]);cur.execute('INSERT INTO guild.mc_tool_policy(environment,policy_version) VALUES (%s,%s)',('dev',policy.version))
        cur.execute('UPDATE guild.mc_installations SET active=true')
    installed=PublisherInstallation.load(cp,ap)
    return r,installed,config,approval


def transaction(r,fn):
    r.c.autocommit=False
    try:
        with r.c:return fn(r.c)
    finally:r.c.autocommit=True


def test_actual_approved_activation_and_shared_read_policy(installation):
    r,i,_,_=installation
    actual=transaction(r,lambda c:i.policy(c,r.pub,'execute'))
    read=transaction(r,lambda c:i.read_policy(c,r.pub,r.anchor))
    assert actual.version==read.version==i.version and actual.required_checks==read.required_checks
    assert read.target_kind=='push' and read.requirements[0]==('author','profile','e'*64)
    assert 'token' not in repr(read) and 'operator' not in repr(read)


@pytest.mark.parametrize('bad',['missing','different'])
def test_activation_required_no_bootstrap(installation,bad):
    r,i,_,_=installation
    with r.c.cursor() as cur:
        if bad=='missing':cur.execute('DELETE FROM guild.mc_tool_policy')
        else:cur.execute('UPDATE guild.mc_tool_policy SET policy_version=%s',('mc-policy:other:'+'f'*64,))
    with pytest.raises(InstallationUnavailable):transaction(r,lambda c:i.policy(c,r.pub,'execute'))


def test_config_replacement_invalidates_existing_composition(installation):
    r,i,d,a=installation;d['publisher_policy']['different_review_family']=False
    write(Path(i.path),d);a['config_sha256']=hashlib.sha256(canonical(d)).hexdigest();write(Path(i.approval_path),a)
    with pytest.raises(InstallationUnavailable,match='changed'):transaction(r,lambda c:i.policy(c,r.pub,'execute'))


def test_unapproved_config_refused(installation):
    _,i,d,_=installation;d['worker_id']='substituted';write(Path(i.path),d)
    with pytest.raises(InstallationUnavailable):PublisherInstallation.load(i.path,i.approval_path)


def test_actual_qualification_store_and_expiry(installation):
    r,i,_,_=installation;s=replace(Subject(**r.subjects[r.people['author'].session]),policy_version=i.version)
    with r.c.cursor() as cur:
        cur.execute('UPDATE guild.mc_observed_qualifications SET subject=%s WHERE qualification_ref=%s',(json.dumps(vars(s)),s.qualification_ref))
    assert transaction(r,lambda c:i.qualified(c,i.pin,s,'execute')) is True
    with r.c.cursor() as cur:cur.execute('UPDATE guild.mc_observed_qualifications SET revoked_at=clock_timestamp()')
    with pytest.raises(ValueError):transaction(r,lambda c:i.qualified(c,i.pin,s,'execute'))


def test_shared_identity_directory_only(installation):
    _,i,d,a=installation;d['credentials']['publisher']='../other.token';write(Path(i.path),d)
    a['config_sha256']=hashlib.sha256(canonical(d)).hexdigest();write(Path(i.approval_path),a)
    with pytest.raises(InstallationUnavailable):PublisherInstallation.load(i.path,i.approval_path)


def test_disabled_has_no_authority_or_root_io(tmp_path):
    root=tmp_path/'private';root.mkdir(mode=0o700)
    path=write(root/'disabled.json',dict(schema='minimoi.publisher-installation/1',mode='disabled'))
    assert PublisherInstallation.load(path,'/not/read/approval') is None


def test_concrete_authority_constructed_no_token_reads(installation):
    from services.partnership_tasks.service import TaskService
    from tests.partnership.synth import service
    from core.agent_publisher.enrolled import EnrolledAuthority
    r,i,d,_=installation;svc=service(Path(d['task_root']),environment='dev')
    # Missing credential files ensure construction cannot secretly authenticate.
    authority,repository=compose_authority(i,svc,lambda:None)
    assert type(authority) is EnrolledAuthority and repository.authenticate==authority.authenticate
    assert authority.policy==i.policy and authority.qualified==i.qualified


def test_board_projection_actual_readonly_pg_no_credentials(installation):
    import psycopg2
    from services.agent_publisher_runtime.composition import BoardPolicyProjection
    r,i,d,_=installation;connections=[]
    def connect():
        c=psycopg2.connect(DSN);connections.append(c);return c
    projection=BoardPolicyProjection(i,connect)
    assert projection(r.pub,r.anchor).version==i.version
    assert all(c.closed for c in connections)
    assert not list(Path(d['identity_root']).iterdir())
    with r.c.cursor() as cur:cur.execute('UPDATE guild.mc_installations SET restore_epoch=gen_random_uuid()')
    from services.partnership_tasks.agent_work_journal import Unavailable
    with pytest.raises(Unavailable):projection(r.pub,r.anchor)
    assert all(c.closed for c in connections)


def test_real_local_target_composition_scopes_draft_prerequisite(installation):
    import subprocess
    from services.agent_publisher_runtime.composition import compose_local_targets
    r,i,d,a=installation
    first=Path(d['targets']['local-approved']['path'])
    second=Path(d['disposable_root'])/'git-b';second.mkdir(mode=0o700)
    objects=Path(d['disposable_root'])/'draft';objects.mkdir(mode=0o700)
    for path in (first,second):
        subprocess.run(['/usr/bin/git','init','--bare',str(path)],check=True,capture_output=True,
                       env={'PATH':'/usr/bin:/bin','HOME':'/nonexistent','GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null'})
    d['targets']['git-b']=dict(kind='local_git',version='absent',path=str(second),ref='refs/heads/publisher/b')
    d['targets']['draft']=dict(kind='local_draft',version='absent',object_root=str(objects),prerequisite_target_id='local-approved')
    write(Path(i.path),d);a['config_sha256']=hashlib.sha256(canonical(d)).hexdigest();write(Path(i.approval_path),a)
    installed=PublisherInstallation.load(i.path,i.approval_path)
    checks,targets=compose_local_targets(installed,SimpleNamespace(kept=r.kept),lambda:None)
    draft=targets['draft']
    assert set(draft.git.targets)=={'local-approved'}
    assert draft.git._target(r.pub)[0]==first
    with pytest.raises(ValueError):draft.git._target(replace(r.pub,target='git-b'))
    assert set(targets)=={'local-approved','git-b','draft'}
