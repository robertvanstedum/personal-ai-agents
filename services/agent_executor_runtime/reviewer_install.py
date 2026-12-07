"""Installer only: the reviewer seat beside an already installed executor.

Everything both installations must agree on (board, journal, images, network,
relay, policy) is read from the first installation's own verified files; only
the names in reviewer.json are new. Steps, in order, each run by root:

  seat      state directories, ownership store and an empty worker home
  sign-in   interactive provider sign-in into that home, by the owner
  register  the review profile with its retained closure, and the host files
  enroll    one review task: card, session, binding, qualification, credential

The first three can be repeated, also after a stop at any point. register again
follows a changed first installation. enroll is per review task and lasts under
an hour; it needs an independent observer's evidence for exactly this runtime
and never produces that evidence itself. It starts nothing. Every file the
reviewer then runs from is its own copy, so a later change to the first
installation cannot keep the reviewer's watchdog from containing a launch.
No provider credential is read, copied or printed.
"""
from contextlib import contextmanager
from dataclasses import asdict,dataclass,replace
from datetime import datetime,timedelta,timezone
import hashlib
import json
import os
from pathlib import Path
import pwd
import re
import secrets
import shutil
import sqlite3
import stat
import sys
import tempfile
import time
from uuid import uuid4

from core.mc_delegation_runner import container_backend as contracts,host as host_module
from services.agent_coordinator.installed_admission import Requirement
from services.agent_executor_linux import build_workspace as bw,registry as r
from services.agent_executor_linux.physical import LinuxCgroups
from services.agent_executor_operator.profile import EDITION_CHECKOUT,EDITION_COMMIT,Profile
from services.agent_executor_operator.store import Store
from services.agent_executor_streams.__main__ import REVIEWER_CONFIG as STREAMS
from .closure import QUALIFICATION_FILE,RuntimeClosure
from .configuration import CONFIG,OPERATION,REVIEWER_CONFIG,TRANSPORT,decode,directory,load,need,private_bytes
from .factory import connector,enrolled_admissions,installed_directory,separate

CGROUPS={'cli':'minimoi-exec-review-cli.slice','tools':'minimoi-exec-review-tools.slice'}
PROPOSAL='independent-review'
LEFT=40 # a full 30 minute review, and time to approve it: a review cut off by expiry is spent
EVIDENCE='reviewer-qualification-evidence/1'
# One provider serves author and reviewer; neither name may suggest otherwise.
FAMILY=DOMAIN='anthropic'


@dataclass(frozen=True)
class Paths:
    first:str=CONFIG
    config:str=REVIEWER_CONFIG
    streams:str=STREAMS
    files:str='/etc/minimoi/executor-reviewer'
    state:str='/var/lib/minimoi/executor-reviewer'


def encoded(value):return json.dumps(value,sort_keys=True,indent=1).encode()


def put(path,data):
    """Whole or not at all; an equal file is left alone."""
    path=Path(path)
    if path.exists() and private_bytes(str(path))==data:return
    draft=path.with_name('.'+path.name+'.new');draft.unlink(missing_ok=True)
    r._immutable_bytes(draft,data);os.replace(draft,path)
    fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY)
    try:os.fsync(fd)
    finally:os.close(fd)


def drop_unfinished(path):
    """A registry document whose write was cut short: no part of a JSON object is one."""
    if not path.exists():return
    try:r._json(path,time.monotonic()+5)
    except ValueError:path.unlink()


class Reviewer:
    def __init__(self,paths=Paths(),kernel=None):
        self.paths,self.files,self.state=paths,Path(paths.files),Path(paths.state)
        self.kernel=kernel or LinuxCgroups()
        self.first=load(paths.first);self.first_profile=Profile(**self.first.json('profile'))
        need(self.first_profile.profile_id==contracts.PROFILE,'first_executor_profile')
        g=self.given=decode(private_bytes(str(self.files/'reviewer.json')))
        need(type(g) is dict and set(g)=={'schema','host_id','operator_id','seat','worker_ref','worker_identity_ref'}
             and g['schema']=='reviewer-seat/1','reviewer_input')
        need(all(type(g[k]) is str and re.fullmatch('[A-Za-z0-9_.:-]{1,128}',g[k]) for k in set(g)-{'schema'}),'reviewer_input')
        d=self.first.document
        need(g['host_id']!=d['host_id'] and g['operator_id']!=d['operator_id'],'reviewer_shares_identity')
        self.root=Path(self.first.json('streams')['registry_directory'])

    # -- once per installation
    def seat(self):
        for name in ('','ownership','evidence','streams','artifacts','workspace'):
            path=self.state/name
            if not path.exists():path.mkdir(mode=0o700)
            os.close(directory(str(path)));need(not path.stat().st_mode&0o077,'reviewer_state')
        ref,identity=self.given['worker_ref'],self.given['worker_identity_ref'];end=time.monotonic()+10
        need(ref!=self.first_profile.worker_auth_ref and
             identity!=r.worker_identity(self.root,self.first_profile.worker_auth_ref,deadline=end),'reviewer_shares_sign_in')
        worker=self.root/'workers'/ref
        if worker.exists():
            drop_unfinished(worker/'worker.json')
            if not (worker/'worker.json').exists():  # stopped before anyone could sign in; rmdir takes only empty ones
                if (worker/'home').exists():(worker/'home').rmdir()
                worker.rmdir()
        if worker.exists():
            self._store()
            need(r.worker_identity(self.root,ref,deadline=end)==identity,'reviewer_identity_changed')
        else:
            Store(self.state/'ownership');r.register_worker(self.root,ref,identity_ref=identity)
        return {'home':str(self._home())}

    def _store(self):
        # Never recreate a lost store: it would forget launches still owed an end.
        path=self.state/'ownership'/'ownership.sqlite';need(path.is_file(),'reviewer_ownership_missing')
        conn=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=.25)
        try:need(conn.execute("SELECT 1 FROM sqlite_master WHERE name='allocations'").fetchone() is not None,'reviewer_ownership_missing')
        finally:conn.close()
        return Store(self.state/'ownership')

    def _host(self,values):
        first=self.first.json('host')
        return dict(first,host_id=self.given['host_id'],artifact_root=str(self.state/'artifacts'),
            workspace_root=str(self.state/'workspace'),authority=dict(first['authority'],values=str(values)),
            capabilities=[f'repo:{self.first_profile.repository_id}','scope:research','actor:claude-code',contracts.REVIEW_CAPABILITY])

    @contextmanager
    def _stopped(self):
        """The reviewer's controller is not running (it holds this lock) and no launch is open."""
        lock=host_module.HostLock(host_module.parse(self._host(self.files/'authority.json')))
        lock.acquire(datetime.now(timezone.utc).isoformat())
        try:need(self._store().active()==[],'reviewer_busy');yield
        finally:lock.release()

    def _home(self):return r._worker(self.root,self.given['worker_ref'],time.monotonic()+5)[0]

    def sign_in_command(self,docker='/usr/bin/docker'):
        """The runtime's own image, home and network. A refused network is a
        finding about the egress allowlist, never a reason for a wider one."""
        network=r._profile(self.root,self.first_profile.digest,time.monotonic()+5)['network_id'];uid=r.WORKER_UID
        with self._stopped():pass
        return [docker,'run','--rm','-it','--pull=never','--user',f'{uid}:{uid}','--read-only','--cap-drop=ALL',
            '--security-opt=no-new-privileges:true','--pids-limit=64','--memory=512m','--memory-swap=512m','--cpus=1','--ipc=none','--log-driver=none',
            '--tmpfs','/tmp:rw,noexec,nosuid,nodev,size=16777216,mode=1777','--mount',f'type=bind,src={self._home()},dst=/work',
            '--env','HOME=/work','--workdir','/work','--network',network,'--entrypoint','/opt/claude/claude',
            self.first_profile.cli_image,'auth','login']

    def signed_in(self):
        """A sign-in file made in this home. Its content is never opened."""
        folder=self._home()/'.claude'
        try:parent,st=folder.lstat(),(folder/'.credentials.json').lstat()
        except (FileNotFoundError,NotADirectoryError):return False
        return stat.S_ISDIR(parent.st_mode) and stat.S_ISREG(st.st_mode) and st.st_nlink==1 and st.st_uid==r.WORKER_UID and not st.st_mode&0o077

    def _closure(self,value,sources,kind,deadline):
        raw=r.canonical(value);digest=r.sha(raw);kept=self.root/'closures'/digest[7:]
        drop_unfinished(kept.with_suffix('.json'))
        if kept.with_suffix('.json').exists():
            if kind=='source':r._source_closure(self.root,digest,deadline)
            return digest
        half=kept.with_suffix('.sources')  # ours by content; stopped before its manifest was written
        if half.exists():shutil.rmtree(half)
        work=Path(tempfile.mkdtemp(prefix='.register-',dir=self.state))
        try:
            for name,data in sources.items():r._immutable_bytes(work/name,data)
            r._immutable_bytes(work/'manifest',raw)
            return r.install_closure(self.root,work/'manifest',digest,deadline=deadline,kind=kind,source_root=work)
        finally:shutil.rmtree(work)

    def register(self):
        with self._stopped():return self._register()

    def _register(self):
        end=time.monotonic()+120;d,f,g=self.first.document,self.first_profile,self.given
        RuntimeClosure(str(self.root),f,d['host_id'],d['operator_id']).verify()
        first=r._profile(self.root,f.digest,end);relay=first['relay_manifest']
        physical=dict(image_environments=first['image_environments'],network_id=first['network_id'],
                      cgroup_parents=CGROUPS,relay_manifest=relay)
        profile=replace(f,commit=EDITION_COMMIT,checkout_ref=EDITION_CHECKOUT,worker_auth_ref=g['worker_ref'],
                        profile_id=contracts.REVIEW_PROFILE)
        facts=dict(physical,schema='executor-qualification-configuration/1',host_id=g['host_id'],operator_id=g['operator_id'],
            transport_ref=TRANSPORT,work_kind='task',operation=OPERATION,checkout_projection_sha256=r.EDITION_PROJECTION,
            profile={k:v for k,v in asdict(profile).items() if k!='config_digest'})
        raw=r.canonical(facts)
        config=self._closure({'files':{QUALIFICATION_FILE:r.sha(raw)}},{QUALIFICATION_FILE:raw},'source',end)
        profile=replace(profile,config_digest=config)
        build=self._closure(dict(schema='retained-executor-build/1',images={'cli':f.cli_image,'tools':f.tools_image},
            code_manifest=f.code_digest,config_manifest=config,relay_manifest=relay,relay_ref=f.relay_ref,
            checkout_projection_sha256=r.EDITION_PROJECTION),{},'build',end)
        registered=self.root/'profiles'/(profile.digest[7:]+'.json');drop_unfinished(registered)
        if not registered.exists():
            r.register_profile(self.root,profile,checkout=None,code_manifest=f.code_digest,config_manifest=config,
                build_manifest=build,kernel=self.kernel,deadline=end,**physical)
        RuntimeClosure(str(self.root),profile,g['host_id'],g['operator_id']).verify()
        streams=dict(self.first.json('streams'),**{k+'_directory':str(self.state/v) for k,v in
                     (('ownership','ownership'),('evidence','evidence'),('state','streams'))})
        put(self.files/'profile.json',encoded(asdict(profile)));put(self.paths.streams,encoded(streams))
        if not (self.files/'hosts.json').exists():
            # This host reaches the board by its database, so nobody may hold a door token for it.
            put(self.files/'hosts.json',encoded({g['host_id']:hashlib.sha256(secrets.token_bytes(32)).hexdigest()}))
        return {'profile_digest':profile.digest,'runtime_digest':self._requirement(profile).runtime_digest,
            'publisher_review_runner':dict(registry_root=str(self.root),ownership_directory=streams['ownership_directory'],
                profile_digest=profile.digest,author_worker_ref=f.worker_auth_ref,repository_id=f.repository_id,
                limits=asdict(bw.limits()))}

    def _requirement(self,p):
        return Requirement(PROPOSAL,'execute',p.profile_id,p.cli_image[7:],p.code_digest[7:],p.config_digest[7:])

    # -- once per review task
    def _evidence(self,path,requirement):
        raw=private_bytes(path);doc=decode(raw)
        need(type(doc) is dict and {'schema','runtime_digest','observer','observed_at','passed'}<=set(doc)
             and doc['schema']==EVIDENCE and doc['passed'] is True,'reviewer_evidence')
        need(doc['runtime_digest']==requirement.runtime_digest,'reviewer_evidence_other_runtime')
        observed=datetime.fromisoformat(doc['observed_at'].replace('Z','+00:00'));need(observed.utcoffset() is not None,'reviewer_evidence')
        expires=min(observed+timedelta(hours=1),datetime.now(timezone.utc)+timedelta(minutes=55))
        need(expires>datetime.now(timezone.utc)+timedelta(minutes=LEFT),'reviewer_evidence_old')
        return raw,doc['observer'],observed,expires

    def _card(self,agents,conn,pin,principal,scope):
        """The seat's directory card. A seat that already means something else is refused."""
        from core.minimoi_actions.agent_directory import Card
        card=Card('Independent reviewer',FAMILY,'bounded_job',TRANSPORT,contracts.REVIEW_PROFILE,self.given['host_id'],
                  ('task',),(OPERATION,),(scope,))
        after='';found=None
        while after is not None and found is None:
            page=agents.list_seats(conn,pin,principal,read_scopes=(scope,),after=after,limit=100);after=page['next_after']
            found=next((s for s in page['items'] if s['seat_id']==self.given['seat']),None)
        if found is None:
            return agents.put_card(conn,pin,principal,self.given['seat'],card,request_id=str(uuid4()),expected_version=0)['card_revision']
        need(found['enabled'] and r.canonical(found['card'])==r.canonical(asdict(card)),'reviewer_seat_taken')
        return found['card_revision']

    def enroll(self,task_id,evidence):
        from core.mc_tools.policy import compile_policy
        from core.minimoi_actions.installation import EpochPin
        g,f=self.given,self.first_profile
        profile=Profile(**decode(private_bytes(str(self.files/'profile.json'))))
        need(replace(profile,commit=f.commit,checkout_ref=f.checkout_ref,worker_auth_ref=f.worker_auth_ref,profile_id=f.profile_id,
                     config_digest=f.config_digest)==f,'reviewer_register_again')
        RuntimeClosure(str(self.root),profile,g['host_id'],g['operator_id']).verify()
        need(self.signed_in(),'reviewer_not_signed_in')
        raw,observer,observed,expires=self._evidence(evidence,self._requirement(profile));task=self._task(task_id)
        policy=compile_policy(self.first.contents['policy'],self.first.contents['policy_authority']).version
        with self._stopped():
            d=self.first.document;pin=EpochPin(d['installation'],d['environment'],d['restore_epoch'])
            connect=connector(self.first);agents=installed_directory(profile);session=str(uuid4())
            self._switched_over(agents,connect,pin)
            folder=self.files/'tasks'/session
            for path in (folder.parent,folder):
                if not path.exists():path.mkdir(mode=0o700)
            try:
                return self._enroll(task,profile,policy,pin,connect,agents,session,folder,raw,observer,observed,expires)
            except BaseException:
                self._withdraw(agents,connect,pin,session);raise

    def _switched_over(self,agents,connect,pin):
        """Without both, an approved card is claimed, refused and spent."""
        from core.mc_delegation_dispatcher.store import DispatcherStore
        from psycopg2.extras import RealDictCursor
        d=self.first.document;conn=connect()
        try:
            with conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    need(DispatcherStore._cutover(cur,d['principal'],d['environment'])==d['installation'],'dispatcher_cutover_required')
                need(agents.require_unified(conn,pin),'directory_cutover_required')
        finally:conn.close()

    def _withdraw(self,agents,connect,pin,session):
        """Best effort: an abandoned session also ends by itself within the hour."""
        try:
            conn=connect()
            try:
                with conn:agents.revoke(conn,pin,self.first.document['principal'],session)
            finally:conn.close()
        except Exception:pass

    def _enroll(self,task,profile,policy,pin,connect,agents,session,folder,raw,observer,observed,expires):
        from core.mc_delegation_dispatcher.scoped_execution import assignment_ref
        from core.minimoi_actions.binding_store import BindingStore
        from core.minimoi_actions.context import ActionContext
        from core.minimoi_actions.enrollment import Subject
        from core.minimoi_actions.qualification import QualificationStore
        d,g=self.first.document,self.given;principal,scope,seat=d['principal'],d['data_scope'],g['seat'];task_id=task['task_id']
        requirement=self._requirement(profile);name=lambda kind:f'reviewer-{kind}-{session}'
        r._immutable_bytes(folder/'evidence.json',raw)
        mapping=dict(task_id=task_id,host_id=g['host_id'],assignment_role='holder',seat=seat,proposal_id=PROPOSAL,
            conversation=name('conversation'),work_id=task_id,policy_version=policy,descriptor_path=str(folder/'descriptor.json'),
            credential_path=str(folder/'credential.json'),parent_session_id=session,work_kind='task',operation=OPERATION)
        descriptor=dict(runtime_id=name('runtime'),instance_id=name('instance'),session_key=name('session'),run_id=name('run'),
            dispatch_id=name('dispatch'),generation=1,qualification_ref=name('qualification'),family=FAMILY,failure_domain=DOMAIN)
        conn=connect()
        try:
            with conn:
                revision=self._card(agents,conn,pin,principal,scope)
                agents.enroll(conn,pin,principal,seat,revision,session_id=session,host_reference=g['host_id'],expires_at=expires,
                    **{k:descriptor[k] for k in ('runtime_id','instance_id','session_key')})
        finally:conn.close()
        bindings=BindingStore(connect,directory=agents,pin=pin,principal=principal,parent_session_id=session,work_kind='task')
        who=Subject(principal=principal,task_id=task_id,role='executor',actor_id=seat,
            assignment_ref=assignment_ref(task,'holder',seat),policy_version=policy,**descriptor)
        call=who.runtime_call(d['environment'])
        context=ActionContext(principal,seat,d['environment'],mapping['conversation'],name('turn'),who.dispatch_id,1,expires,policy,
            contracts.REVIEW_PROFILE,'recorded','subscription',work_id=task_id)
        binding=bindings.admit(context,call.identity,who.session_key).context_reference;bindings.bind(binding,call)
        conn=connect()
        try:
            with conn:
                QualificationStore().record(conn,pin,who,profile=requirement.profile,runtime_digest=requirement.runtime_digest,
                    observer=observer,evidence_ref='evidence-'+hashlib.sha256(raw).hexdigest(),evidence=raw,
                    observed_at=observed,expires_at=expires)
        finally:conn.close()
        # Everything the reviewer runs from is in this folder, pinned by its runtime.json.
        host=self._host(folder/'authority.json');host_module.parse(host)
        files={name:self.first.contents[name] for name in ('authority','policy','policy_authority','task_bindings')}
        files.update(host=encoded(host),profile=private_bytes(str(self.files/'profile.json')),
            host_inventory=private_bytes(str(self.files/'hosts.json')),streams=private_bytes(self.paths.streams),
            executor_mappings=encoded([mapping]),qualifications=encoded([asdict(requirement)]))
        for kind,data in files.items():r._immutable_bytes(folder/(kind+'.json'),data)
        r._immutable_bytes(folder/'descriptor.json',encoded(dict(descriptor,binding_reference=binding)))
        document=dict(d,host_id=g['host_id'],operator_id=g['operator_id'],files={
            k:{'path':str(folder/(k+'.json')),'sha256':hashlib.sha256(data).hexdigest()} for k,data in files.items()})
        r._immutable_bytes(folder/'runtime.json',encoded(document))
        config=load(str(folder/'runtime.json'));separate(self.first,config)
        admissions,connect=enrolled_admissions(config,profile)
        admissions.issue_to_file(connect,task_id,expires_at=expires)
        put(self.paths.config,encoded(document))
        return {'task_id':task_id,'seat':seat,'expires_at':expires.isoformat(),'started':False}

    def _task(self,task_id):
        from services.partnership_tasks.auth import Bindings
        from services.partnership_tasks.service import TaskService,path_of
        d=self.first.document
        journal=TaskService(d['journal']['path'],d['environment'],Bindings(self.first.json('task_bindings'))).journal
        task=journal.view(lambda:journal.read(path_of('task',task_id)))
        need(task is not None and task['holder']==self.given['seat'],'review_task');return task


def main(argv):
    need(sys.platform=='linux' and os.geteuid()==0,'root_installer_required');os.umask(0o077)
    os.environ['HOME']=pwd.getpwuid(0).pw_dir  # the controller's lock folder, whatever sudo kept
    need((len(argv)==1 and argv[0] in ('seat','sign-in','register')) or (len(argv)==3 and argv[0]=='enroll'),'reviewer_step')
    reviewer=Reviewer()
    if argv[0]=='sign-in':
        command=reviewer.sign_in_command();os.execv(command[0],command)
    result=reviewer.enroll(*argv[1:]) if argv[0]=='enroll' else getattr(reviewer,argv[0])()
    print(json.dumps(result,indent=1));return 0


if __name__=='__main__':
    try:raise SystemExit(main(sys.argv[1:]))
    except Exception as error:
        # A fixed code or the kind of failure; never a path's content, a query or a token.
        code=str(error) if isinstance(error,ValueError) and str(error).replace('_','').isalnum() else type(error).__name__
        print(json.dumps({'state':'refused','code':code}),file=sys.stderr);raise SystemExit(1)
