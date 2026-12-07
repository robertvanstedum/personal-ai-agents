"""Installer only: what the research executor's and the reviewer's installation have in common.

A seat is one installation of the runtime: a host identity, a worker sign-in,
its own state, and a profile registered with its retained closure. A subclass
says where the values come from; `shared` is the installed configuration whose
board, journal and policy its enrollments use. Nothing here starts a container
or reads, copies or prints a provider credential.
"""
from contextlib import contextmanager
from dataclasses import asdict,replace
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

from core.mc_delegation_runner import host as host_module
from services.agent_coordinator.installed_admission import Requirement
from services.agent_executor_linux import registry as r
from services.agent_executor_linux.physical import LinuxCgroups
from services.agent_executor_operator.profile import Profile
from services.agent_executor_operator.store import Store
from services.agent_executor_relay.entrypoint import ENV
from .closure import QUALIFICATION_FILE,RuntimeClosure
from .configuration import OPERATION,TRANSPORT,decode,directory,load,need,private_bytes
from .factory import connector,enrolled_admissions,installed_directory

SOCKET='/run/docker.sock'
LEFT=40 # a full 30 minute run, and time to approve it: a run cut off by expiry is spent
# One provider serves author and reviewer; neither name may suggest otherwise.
FAMILY=DOMAIN='anthropic'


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


def sweep(folder,*names):
    """Work folders of a step that was killed. Only under that step's lock."""
    for name in names:
        for left in Path(folder).glob(name+'*'):
            if left.is_symlink():continue  # not made here
            for path in (left,*left.rglob('*')):
                if path.is_dir() and not path.is_symlink():path.chmod(0o700)
            shutil.rmtree(left)


def drop_unfinished(path):
    """A registry document whose write was cut short: no part of a JSON object is one."""
    if not path.exists():return
    try:r._json(path,time.monotonic()+5)
    except ValueError:path.unlink()


def label(value):return type(value) is str and re.fullmatch('[A-Za-z0-9_.:-]{1,128}',value) is not None


class Seat:
    NAME=TITLE=PROFILE=PROPOSAL=EVIDENCE='' # the subclass's; NAME also starts its refusal codes
    CGROUPS={}

    def __init__(self,paths,kernel=None):
        self.paths,self.files,self.state=paths,Path(paths.files),Path(paths.state)
        self.kernel=kernel or LinuxCgroups()

    def need(self,value,code):need(value,f'{self.NAME}_{code}')

    # -- once per installation
    def _seat(self,*more):
        """State directories, ownership store and an empty worker home. Repeatable."""
        for name in ('','ownership','evidence','streams','artifacts','workspace',*more):
            path=self.state/name
            if not path.exists():path.mkdir(mode=0o700)
            os.close(directory(str(path)));self.need(not path.stat().st_mode&0o077,'state')
        ref,identity=self.given['worker_ref'],self.given['worker_identity_ref'];end=time.monotonic()+10
        worker=self.root/'workers'/ref
        if worker.exists():
            drop_unfinished(worker/'worker.json')
            if not (worker/'worker.json').exists():  # stopped before anyone could sign in; rmdir takes only empty ones
                if (worker/'home').exists():(worker/'home').rmdir()
                worker.rmdir()
        if worker.exists():
            self._store()
            self.need(r.worker_identity(self.root,ref,deadline=end)==identity,'identity_changed')
        else:
            Store(self.state/'ownership');r.register_worker(self.root,ref,identity_ref=identity)
        return {'home':str(self._home())}

    def _store(self):
        # Never recreate a lost store: it would forget launches still owed an end.
        path=self.state/'ownership'/'ownership.sqlite';self.need(path.is_file(),'ownership_missing')
        conn=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=.25)
        try:self.need(conn.execute("SELECT 1 FROM sqlite_master WHERE name='allocations'").fetchone() is not None,'ownership_missing')
        finally:conn.close()
        return Store(self.state/'ownership')

    @contextmanager
    def _stopped(self):
        """This seat's controller is not running (it holds this lock) and no launch is open."""
        lock=host_module.HostLock(host_module.parse(self._host(self.files/'authority.json')))
        lock.acquire(datetime.now(timezone.utc).isoformat())
        try:
            self.need(self._store().active()==[],'busy')
            sweep(self.state,'.images-','.checkout-','.register-');yield
        finally:lock.release()

    def _home(self):return r._worker(self.root,self.given['worker_ref'],time.monotonic()+5)[0]

    def _sign_in(self,image,network,docker):
        """The runtime's own image, home, network and way out. A refused address is a
        finding about the egress allowlist, never a reason for a wider one."""
        uid=r.WORKER_UID
        with self._stopped():pass
        return [docker,'--host','unix://'+SOCKET,'run','--rm','-it','--pull=never','--user',f'{uid}:{uid}','--read-only','--cap-drop=ALL',
            '--security-opt=no-new-privileges:true','--pids-limit=64','--memory=512m','--memory-swap=512m','--cpus=1','--ipc=none','--log-driver=none',
            '--tmpfs','/tmp:rw,noexec,nosuid,nodev,size=16777216,mode=1777','--mount',f'type=bind,src={self._home()},dst=/work',
            '--env','HOME=/work','--env','HTTPS_PROXY='+ENV['HTTPS_PROXY'],'--workdir','/work','--network',network,'--entrypoint','/opt/claude/claude',
            image,'auth','login']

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
            for name,data in sources.items():
                (work/name).parent.mkdir(mode=0o700,parents=True,exist_ok=True);r._immutable_bytes(work/name,data)
            r._immutable_bytes(work/'manifest',raw)
            return r.install_closure(self.root,work/'manifest',digest,deadline=deadline,kind=kind,source_root=work)
        finally:shutil.rmtree(work)

    def _profile_closure(self,profile,*,checkout,projection,relay,image_environments,network_id,deadline):
        """Register this seat's profile with the facts a qualification is about. Returns it with its final digest."""
        g=self.given;physical=dict(image_environments=image_environments,network_id=network_id,cgroup_parents=self.CGROUPS,relay_manifest=relay)
        facts=dict(physical,schema='executor-qualification-configuration/1',host_id=g['host_id'],operator_id=g['operator_id'],
            transport_ref=TRANSPORT,work_kind='task',operation=OPERATION,checkout_projection_sha256=projection,
            profile={k:v for k,v in asdict(profile).items() if k!='config_digest'})
        raw=r.canonical(facts)
        config=self._closure({'files':{QUALIFICATION_FILE:r.sha(raw)}},{QUALIFICATION_FILE:raw},'source',deadline)
        profile=replace(profile,config_digest=config)
        build=self._closure(dict(schema='retained-executor-build/1',images={'cli':profile.cli_image,'tools':profile.tools_image},
            code_manifest=profile.code_digest,config_manifest=config,relay_manifest=relay,relay_ref=profile.relay_ref,
            checkout_projection_sha256=projection),{},'build',deadline)
        registered=self.root/'profiles'/(profile.digest[7:]+'.json');drop_unfinished(registered)
        if not registered.exists():
            r.register_profile(self.root,profile,checkout=checkout,code_manifest=profile.code_digest,config_manifest=config,
                build_manifest=build,kernel=self.kernel,deadline=deadline,**physical)
        RuntimeClosure(str(self.root),profile,g['host_id'],g['operator_id']).verify()
        return profile

    def _hosts(self):
        if not (self.files/'hosts.json').exists():
            # This host reaches the board by its database, so nobody may hold a door token for it.
            put(self.files/'hosts.json',encoded({self.given['host_id']:hashlib.sha256(secrets.token_bytes(32)).hexdigest()}))

    def _requirement(self,p):
        return Requirement(self.PROPOSAL,'execute',p.profile_id,p.cli_image[7:],p.code_digest[7:],p.config_digest[7:])

    def _kept(self,name):
        """What register left for the enrollments: profile, streams or host_inventory."""
        return private_bytes(str({'profile':self.files/'profile.json','host_inventory':self.files/'hosts.json','streams':self.paths.streams}[name]))

    # -- once per task
    def _evidence(self,path,requirement):
        raw=private_bytes(path);doc=decode(raw)
        self.need(type(doc) is dict and {'schema','runtime_digest','observer','observed_at','passed'}<=set(doc)
             and doc['schema']==self.EVIDENCE and doc['passed'] is True,'evidence')
        self.need(doc['runtime_digest']==requirement.runtime_digest,'evidence_other_runtime')
        observed=datetime.fromisoformat(doc['observed_at'].replace('Z','+00:00'));self.need(observed.utcoffset() is not None,'evidence')
        expires=min(observed+timedelta(hours=1),datetime.now(timezone.utc)+timedelta(minutes=55))
        self.need(expires>datetime.now(timezone.utc)+timedelta(minutes=LEFT),'evidence_old')
        return raw,doc['observer'],observed,expires

    def _card(self,agents,conn,pin,principal,scope):
        """The seat's directory card. A seat that already means something else is refused."""
        from core.minimoi_actions.agent_directory import Card
        card=Card(self.TITLE,FAMILY,'bounded_job',TRANSPORT,self.PROFILE,self.given['host_id'],
                  ('task',),(OPERATION,),(scope,))
        after='';found=None
        while after is not None and found is None:
            page=agents.list_seats(conn,pin,principal,read_scopes=(scope,),after=after,limit=100);after=page['next_after']
            found=next((s for s in page['items'] if s['seat_id']==self.given['seat']),None)
        if found is None:
            return agents.put_card(conn,pin,principal,self.given['seat'],card,request_id=str(uuid4()),expected_version=0)['card_revision']
        self.need(found['enabled'] and r.canonical(found['card'])==r.canonical(asdict(card)),'seat_taken')
        return found['card_revision']

    def enroll(self,task_id,evidence):
        from core.mc_tools.policy import compile_policy
        from core.minimoi_actions.installation import EpochPin
        g=self.given
        profile=Profile(**decode(self._kept('profile')))
        self.need(self._current(profile),'register_again')
        RuntimeClosure(str(self.root),profile,g['host_id'],g['operator_id']).verify()
        self.need(self.signed_in(),'not_signed_in')
        raw,observer,observed,expires=self._evidence(evidence,self._requirement(profile));task=self._task(task_id)
        policy=compile_policy(self.shared.contents['policy'],self.shared.contents['policy_authority']).version
        with self._stopped():
            d=self.shared.document;pin=EpochPin(d['installation'],d['environment'],d['restore_epoch'])
            connect=connector(self.shared);agents=installed_directory(profile);session=str(uuid4())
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
        d=self.shared.document;conn=connect()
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
                with conn:agents.revoke(conn,pin,self.shared.document['principal'],session)
            finally:conn.close()
        except Exception:pass

    def _enroll(self,task,profile,policy,pin,connect,agents,session,folder,raw,observer,observed,expires):
        from core.mc_delegation_dispatcher.scoped_execution import assignment_ref
        from core.minimoi_actions.binding_store import BindingStore
        from core.minimoi_actions.context import ActionContext
        from core.minimoi_actions.enrollment import Subject
        from core.minimoi_actions.qualification import QualificationStore
        d,g=self.shared.document,self.given;principal,scope,seat=d['principal'],d['data_scope'],g['seat'];task_id=task['task_id']
        requirement=self._requirement(profile);name=lambda kind:f'{self.NAME}-{kind}-{session}'
        r._immutable_bytes(folder/'evidence.json',raw)
        mapping=dict(task_id=task_id,host_id=g['host_id'],assignment_role='holder',seat=seat,proposal_id=self.PROPOSAL,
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
            self.PROFILE,'recorded','subscription',work_id=task_id)
        binding=bindings.admit(context,call.identity,who.session_key).context_reference;bindings.bind(binding,call)
        conn=connect()
        try:
            with conn:
                QualificationStore().record(conn,pin,who,profile=requirement.profile,runtime_digest=requirement.runtime_digest,
                    observer=observer,evidence_ref='evidence-'+hashlib.sha256(raw).hexdigest(),evidence=raw,
                    observed_at=observed,expires_at=expires)
        finally:conn.close()
        # Everything the seat runs from is in this folder, pinned by its runtime.json.
        host=self._host(folder/'authority.json');host_module.parse(host)
        files={name:self.shared.contents[name] for name in ('authority','policy','policy_authority','task_bindings')}
        files.update({k:self._kept(k) for k in ('profile','host_inventory','streams')},host=encoded(host),
            executor_mappings=encoded([mapping]),qualifications=encoded([asdict(requirement)]))
        for kind,data in files.items():r._immutable_bytes(folder/(kind+'.json'),data)
        r._immutable_bytes(folder/'descriptor.json',encoded(dict(descriptor,binding_reference=binding)))
        document=dict(d,host_id=g['host_id'],operator_id=g['operator_id'],files={
            k:{'path':str(folder/(k+'.json')),'sha256':hashlib.sha256(data).hexdigest()} for k,data in files.items()})
        r._immutable_bytes(folder/'runtime.json',encoded(document))
        config=load(str(folder/'runtime.json'));self._accept(config)
        admissions,connect=enrolled_admissions(config,profile)
        admissions.issue_to_file(connect,task_id,expires_at=expires)
        put(self.paths.config,encoded(document))
        return {'task_id':task_id,'seat':seat,'expires_at':expires.isoformat(),'started':False}

    def _task(self,task_id):
        from services.partnership_tasks.auth import Bindings
        from services.partnership_tasks.service import TaskService,path_of
        d=self.shared.document
        journal=TaskService(d['journal']['path'],d['environment'],Bindings(self.shared.json('task_bindings'))).journal
        task=journal.view(lambda:journal.read(path_of('task',task_id)))
        self.need(task is not None and task['holder']==self.given['seat'],'task');return task


def step(argv,seat,steps):
    """Run one installer step as root. `steps` maps each name to its number of arguments."""
    need(sys.platform=='linux' and os.geteuid()==0,'root_installer_required');os.umask(0o077)
    os.environ['HOME']=pwd.getpwuid(0).pw_dir  # the controller's lock folder, whatever sudo kept
    need(argv and steps.get(argv[0])==len(argv)-1,'installer_step')
    if argv[0]=='sign-in':
        command=seat().sign_in_command()
        os.execve(command[0],command,{k:v for k,v in os.environ.items() if k in ('HOME','PATH','TERM')})
    result=getattr(seat(),argv[0])(*argv[1:]);print(json.dumps(result,indent=1));return 0


def entry(main):
    try:raise SystemExit(main(sys.argv[1:]))
    except Exception as error:
        # A fixed code or the kind of failure; never a path's content, a query or a token.
        code=str(error) if isinstance(error,ValueError) and str(error).replace('_','').isalnum() else type(error).__name__
        print(json.dumps({'state':'refused','code':code}),file=sys.stderr);raise SystemExit(1)
