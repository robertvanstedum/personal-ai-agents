"""Operator only: switch one board to enrolled executors.

Three steps, in order, each run by root after the executor is registered:

  installation  name this installation and its restore epoch in the database, active
  directory     sessions and bindings need a seat in the agent directory, for good
  dispatcher    only this installation's executors get the board's work, for good

Without a code a step is a trial: it does everything in one transaction, takes it
back, and prints what would stop together with a code. With that code the same step
is kept. The code covers what was printed, so a changed answer needs a new trial.

The last two cannot be undone, and nothing in the database stops a program that does
not know the markers. Every service that hands out work must therefore already run
code that does, and must never go back to an older version. All checks of the board
are made under the locks that keep new work out until the marker is kept or taken back.

Uses its own database file, because the executor's role must not be able to do this.
"""
from datetime import datetime,timezone
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile

from core.minimoi_actions.agent_directory import transaction
from core.minimoi_actions.installation import EpochPin,InstallationAuthority
from services.agent_executor_operator.profile import Profile
from . import admissions,executor_install as ei,readiness
from .configuration import need,private_bytes
from .factory import installed_directory
from .seat_install import entry

DSN='switch-over.dsn'
STEPS=('installation','directory','dispatcher')
# The services that open the dispatcher or a session, and the code that has to know each marker.
SERVICES=('minimoi-portal','minimoi-supervisor','minimoi-partnership-worker')
KNOWS=(('core/mc_delegation_dispatcher/store.py',b'guild.mc_dispatcher_cutovers'),('core/minimoi_actions/binding_store.py',b'cutover_required'))
# The worker must also leave approved cards to this host. One that does not would refuse each of them for good.
PORTAL,WORKER,TASKS='minimoi-portal','minimoi-partnership-worker','minimoi-partnership-tasks'
STEPS_ASIDE=('services/partnership_tasks/harness_port.py',b'admits_elsewhere')
ADMISSIONS='minimoi-executor-admissions.service'
# One running database: a restored copy has the same identifier, but was not started at the same moment.
WHICH='SELECT system_identifier::text,current_database()::text,extract(epoch FROM pg_postmaster_start_time())::text FROM pg_control_system()'
# Run inside the live services, with their own settings. The connection stays there; only these answers come out.
LIVE_WORKER=f'''import json,os,psycopg2
e=os.environ;name=e.get('DATABASE_URL_FILE');url=open(name).read().strip() if name else e['DATABASE_URL']
cur=psycopg2.connect(url,connect_timeout=3).cursor();cur.execute({WHICH!r})
print(json.dumps([list(cur.fetchone()),[e.get('MINIMOI_MC_DELEGATION_PRINCIPAL','robert'),e['MINIMOI_MC_DELEGATION_ENV']]]))'''
LIVE_PORTAL="import json,os;print(json.dumps([os.environ.get('MINIMOI_MC_DELEGATION_'+n) for n in ('PRINCIPAL','ENV')]))"
LIVE_JOURNAL="import json,os;s=os.stat(os.environ['PARTNERSHIP_ROOT']);print(json.dumps([s.st_dev,s.st_ino]))"


class Undone(Exception):"""Takes a trial's transaction back."""


def running(unit):
    return subprocess.run(['/usr/bin/systemctl','is-active','--quiet',unit],stdin=subprocess.DEVNULL,timeout=10).returncode==0


class SwitchOver:
    def __init__(self,executor=None,*,check=None,running=running,token=admissions.TOKEN):
        self.executor=executor or ei.Executor();self.config=self.executor.shared;d=self.document=self.config.document
        self.pin=EpochPin(d['installation'],d['environment'],d['restore_epoch']);self.principal=d['principal']
        self.check,self.running=check or readiness.Check(self.executor.paths),running;self.token=token

    def connect(self,name=DSN):
        import psycopg2
        dsn=private_bytes(str(self.executor.files/name),limit=16384).decode().strip();need(dsn,'switch_database_file')
        # Short waits: others queue behind ours, and some of them hold an approval. A refusal here costs a second try.
        return psycopg2.connect(dsn,connect_timeout=2,application_name='minimoi-switch-over',
            options='-c statement_timeout=10000 -c lock_timeout=1000 -c idle_in_transaction_session_timeout=30000')

    # -- before any lock
    def inside(self,service,code):
        try:return json.loads(self.executor.docker('exec',service,'python','-c',code))
        except subprocess.CalledProcessError:need(False,'switch_service_unreachable')

    def same_board(self):
        """Both database files, the journal, the principal and the environment are the ones the live services use.
        A marker elsewhere would be permanent for nothing, and the locks and checks below would protect nobody."""
        database,owner=self.inside(WORKER,LIVE_WORKER);found=[database];mine=[self.principal,self.pin.environment]
        need(owner==mine,'switch_other_principal');need(self.inside(PORTAL,LIVE_PORTAL) in (mine,[None,None]),'switch_other_principal')
        for name in (DSN,ei.DSN):
            conn=self.connect(name)
            try:
                with conn,conn.cursor() as cur:cur.execute(WHICH);found.append(list(cur.fetchone()))
            finally:conn.close()
        need(found[0]==found[1]==found[2],'switch_other_database')
        journal=self.document['journal'];need(self.inside(TASKS,LIVE_JOURNAL)==[journal['device'],journal['inode']],'switch_other_journal')
        return dict(zip(('system','name','started'),found[0]))

    def image(self,name):
        try:return json.loads(self.executor.docker('container','inspect',name))[0]['Image']
        except subprocess.CalledProcessError:need(False,'switch_service_missing')

    def services(self):
        """The image of every service that hands out work, once each knows both markers."""
        out={}
        for name in SERVICES:
            try:doc=json.loads(self.executor.docker('container','inspect',name))[0]
            except subprocess.CalledProcessError:need(False,'switch_service_missing')
            root=doc['Config'].get('WorkingDir') or '/'
            for path,word in (*KNOWS,*([STEPS_ASIDE] if name==WORKER else [])):
                try:packed=self.executor.docker('container','cp',f'{name}:{Path(root)/path}','-')
                except subprocess.CalledProcessError:need(False,'switch_service_code_unknown')
                with tarfile.open(fileobj=io.BytesIO(packed)) as tar:
                    member=tar.next();need(member is not None and member.isreg(),'switch_service_code_unknown')
                    need(word in tar.extractfile(member).read(),'switch_service_is_older')
            out[name]=doc['Image']
        return out

    def ready(self):
        """Once the dispatcher is switched, nothing but this host can run the board's work."""
        for row in self.check.report():
            need(row['state']=='ok' or (row['check'],row['state'])==('board','next'),'switch_not_ready_'+row['check'])
        need(self.running(ADMISSIONS),'switch_admissions_not_running')
        # Running is not enough: before the switch it never asks for a card, so a wrong token would show only afterwards.
        from services.partnership_tasks.auth import Bindings
        from services.partnership_tasks.service import DRAINER_SEAT
        found=Bindings(self.config.json('task_bindings')).resolve(private_bytes(self.token,limit=512).decode().strip(),datetime.now(timezone.utc).isoformat())
        need(found is not None and (found.origin,found.seat)==('platform',DRAINER_SEAT) and 'outbox.record' in found.operations
             and self.document['data_scope'] in found.scopes&found.read_scopes,'switch_admissions_token')

    # -- under the locks of each step; `cur` belongs to the transaction that is kept or taken back
    def no_open_work(self,cur):
        from core.mc_delegation_dispatcher.store import TERMINAL
        cur.execute('SELECT count(*) FROM guild.mc_delegations WHERE principal_id=%s AND environment=%s AND NOT state=ANY(%s)',
                    (self.principal,self.pin.environment,list(TERMINAL)))
        need(cur.fetchone()[0]==0,'switch_work_is_open')

    def no_card_on_its_way(self,journal):
        """An approved card would have to be approved again, and one already sent could be answered twice. One whose
        approval is spent or too old needs a new one in any case."""
        from services.partnership_tasks.reconstruct import QUEUE_STATES
        from services.partnership_tasks.service import APPROVAL_WINDOW_S,DIRS
        folder=journal.root/DIRS['outbox'];now=datetime.now(timezone.utc)
        for path in sorted(folder.glob('*.json')) if folder.is_dir() else ():
            row=journal.read(f"{DIRS['outbox']}/{path.name}")
            if not row or row['operation']!='admit_bundle' or row['state'] not in QUEUE_STATES:continue
            given=row.get('approval') or {};approved=given.get('approved_at') if given.get('spent_at') is None else None
            fresh=approved is not None and (now-datetime.fromisoformat(approved.replace('Z','+00:00'))).total_seconds()<=APPROVAL_WINDOW_S
            need(row['state']=='pending' and not fresh,'switch_approved_card_waiting_'+row['operation_id'].replace('-','_'))

    def stops(self,cur):
        """Who gets no more work from this board: every runner it has ever heard from, however long ago. They name
        no principal, so this can list too many, never too few."""
        cur.execute("SELECT runner_id FROM guild.mc_delegation_runners WHERE (environment IS NULL OR environment=%s) "
                    "AND position('/' in runner_id)=0 ORDER BY 1",(self.pin.environment,))
        return [row[0] for row in cur.fetchall() if row[0]!=self.document['host_id']+':runner']

    # -- the steps
    def installation(self,keep):
        conn=self.connect();authority=InstallationAuthority()
        try:
            with conn,conn.cursor() as cur:
                cur.execute('LOCK TABLE guild.mc_installations IN SHARE ROW EXCLUSIVE MODE')
                cur.execute('SELECT installation,restore_epoch::text,active FROM guild.mc_installations WHERE environment=%s',(self.pin.environment,))
                rows=cur.fetchall();mine=[row for row in rows if row[0]==self.pin.installation]
                need(len(rows)==len(mine),'switch_other_installation')
                if mine:
                    need(mine[0][1]==self.pin.epoch,'installation_epoch_stale')
                    # Inactive means a restored database: its old writers must be contained first, which no command here can see.
                    need(mine[0][2],'installation_quarantined');return 'already',{}
                authority.initialize(conn,self.pin);authority.activate(conn,self.pin);keep({})
        finally:conn.close()
        return 'done',{}

    def directory(self,keep):
        self.ready();facts=dict(services=self.services());conn=self.connect();agents=installed_directory(Profile(**self.config.json('profile')))
        try:
            with conn,conn.cursor() as cur:
                transaction(conn);InstallationAuthority().check(conn,self.pin,execute=True)
                if agents.require_unified(conn,self.pin):return 'already',{}
                # Waits for every admission under way; a later one reads the marker after its own lock on this table.
                cur.execute('LOCK TABLE guild.mc_runtime_sessions IN EXCLUSIVE MODE')
                cur.execute("SELECT count(*) FROM guild.mc_runtime_bindings b JOIN guild.mc_runtime_sessions s USING(environment,runtime_id,session_key) "
                            "WHERE b.environment=%s AND s.enrollment_session_id IS NULL AND b.state IN ('awaiting_run','bound') "
                            "AND b.expires_at>clock_timestamp()",(self.pin.environment,))
                need(cur.fetchone()[0]==0,'switch_session_is_live')
                agents.activate_cutover(conn,self.pin,legacy_drained=True);keep(facts)
        finally:conn.close()
        return 'done',facts

    def dispatcher(self,keep):
        from core.mc_delegation_dispatcher.scoped_execution import JournalDispatcherScope
        from services.partnership_tasks.auth import Bindings
        from services.partnership_tasks.service import TaskService
        d=self.document;facts={}
        def nobody(*_):raise ValueError('switch_resolves_no_worker')
        service=TaskService(d['journal']['path'],d['environment'],Bindings(self.config.json('task_bindings')))
        scope=JournalDispatcherScope(service,pin=self.pin,principal=self.principal,data_scope=d['data_scope'],worker_resolver=nobody)
        agents=installed_directory(Profile(**self.config.json('profile')))
        def checked(cur):
            need(agents.require_unified(cur.connection,self.pin),'directory_cutover_required')
            self.no_open_work(cur);self.no_card_on_its_way(service.journal);facts['runners_that_stop']=self.stops(cur)
        self.ready();facts['services']=self.services()
        state=scope.activate(self.connect,checked=checked,keep=lambda:keep(facts))
        return ('already',{}) if state=='already_active' else ('done',facts)

    def run(self,step,given=None):
        need(step in STEPS,'installer_step');database=self.same_board();seen={}
        def keep(facts):
            """The last thing inside the transaction: raises unless the operator has seen exactly these facts."""
            # A service replaced since it was read, while this step waited for its locks, may not know the marker.
            need(all(self.image(name)==image for name,image in facts.get('services',{}).items()),'switch_services_changed')
            seen['facts']=dict(facts,step=step,database=database,installation=self.pin.installation,environment=self.pin.environment,
                restore_epoch=self.pin.epoch,principal=self.principal,board=self.document['journal']['path'])
            seen['code']=hashlib.sha256(json.dumps(seen['facts'],sort_keys=True).encode()).hexdigest()[:16]
            if given is None:raise Undone
            need(given==seen['code'],'switch_facts_changed')
        try:state,_=getattr(self,step)(keep)
        except Undone:
            return dict(seen['facts'],state='trial, taken back',permanent=step!='installation',to_keep_it=f'{step} {seen["code"]}')
        return dict(state=state,step=step) if state=='already' else dict(seen['facts'],state='done')


def main(argv):
    need(sys.platform=='linux' and os.geteuid()==0,'root_installer_required');os.umask(0o077)
    need(len(argv) in (1,2) and argv[0] in STEPS,'installer_step')
    print(json.dumps(SwitchOver().run(*argv),indent=1));return 0


if __name__=='__main__':entry(main)
