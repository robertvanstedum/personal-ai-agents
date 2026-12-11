"""The research executor's installer on a real database: one card with exactly what it wrote, then a review beside it.

Same real and synthetic parts as test_reviewer_install_postgres and
test_executor_install: PostgreSQL, journal, approval, admission, dispatcher,
runner and the installed controller are real; the container engine, mounts,
cgroups and the qualification evidence are synthetic. No provider.
"""
from dataclasses import replace
from datetime import datetime,timezone
import json
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg2
from psycopg2.extensions import make_dsn,parse_dsn

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'tests/minimoi_actions'),str(ROOT/'tests/mc_delegation_dispatcher')]
from tests.agent_executor_runtime import test_review_launch_postgres as launch,test_reviewer_install_postgres as installed
from tests.agent_executor_runtime.executor_role import ROLE,admin,executor_dsn
from services.agent_executor_runtime.database_role import statements
from tests.agent_executor_runtime.test_executor_install import Host
from tests.agent_executor_runtime.test_reviewer_install import signed_in,write
from tests.agent_executor_operator.test_operator import Engine
from tests.partnership import synth as syn
from postgres_fixture_support import DSN
from core.minimoi_actions.installation import EpochPin
from core.minimoi_actions.receipts import ActionContractError,ReceiptStore
from services.agent_executor_linux import registry as r,review_checkout as rc
from services.agent_executor_runtime import admissions,executor_install as ei,factory,readiness,reviewer_install as ri,switch_over as so
from services.agent_executor_runtime.closure import RuntimeClosure
from services.partnership_tasks.auth import Bindings
from services.partnership_tasks.service import DIRS
from services.agent_executor_runtime.configuration import RuntimeRefused,load

SEAT='claude-executor' # the fixture's own claude-code is another host's
DATABASE=parse_dsn(DSN)['dbname'] if DSN else '' # whatever the disposable database is called


class ResearchEngine(Engine):
    def start(self,cid,brief):
        super().start(cid,brief)
        if brief is not None:
            out=json.dumps(dict(type='result',subtype='success',is_error=False,result='Synthetic research answer.'))
            self.change(cid,lambda row:row.update(stdout=out,stopped=True,exit_code=0,descendants_empty=True,complete=True))


class FromAnEmptyHost:
    def empty_host(self):
        values=dict(self.authority_values(),hosts=self.authority_values().get('hosts') or dict(contact_interval_s=1,contact_timeout_s=3,renew_s=1,offline_hold_s=1))
        host=Host(self.work,self.mp,repository=launch.REPO,source=self.source,seat=SEAT,journal_root=Path(self.svc.journal.root),
                  installation=self.pin.installation,restore_epoch=self.pin.epoch)
        host.binds,host.mounts=self.binds,r.ReadOnlyCheckoutMount()
        host.put('authority.json',values);host.put('database.dsn',executor_dsn().encode())
        for name in ('policy','policy-authority'):host.put(name+'.json',(self.secure/{'policy':'policy.json','policy-authority':'authority.json'}[name]).read_bytes())
        self.mp.setattr(rc,'ReadOnlyBind',lambda:self.binds);self.host_=host
        return host

    def evidence_for(self,kind,digest):
        return str(write(self.work/'evidence.json',dict(schema=kind.EVIDENCE,runtime_digest=digest,observer='synthetic-observer',
            observed_at=datetime.now(timezone.utc).isoformat(),passed=True)))

    def hold(self,seat):
        self.seat=seat
        self.flow.ok(syn.cmd('task.assign','task',self.tid,dict(role='holder',seat=seat,reason='The installed seat.'),
                             expected=self.flow.rev('task',self.tid)),'tok-mc')


class InstalledExecutorTests(FromAnEmptyHost,installed.InstalledReviewerTests):
    host_id,operator_id='staging-executor','staging-executor-operator'

    def setUp(self):
        with patch.object(launch,'ReviewerEngine',ResearchEngine):super().setUp()

    def enroll_seat(self):
        host=self.empty_host();self.hold(SEAT);digest=host.install()['runtime_digest'];self.credentials=signed_in(host.executor())
        self.evidence=self.evidence_for(ei.Executor,digest);self.installer=host.executor;self.paths=host.paths
        before=Path(self.paths.config).read_bytes();self.assertEqual(host.check()['board'][0],'next')
        for path in sorted((ROOT/'core/mc_delegation_dispatcher/sql').glob('00[67]*.sql')):
            with self.connect() as c,c.cursor() as cur:cur.execute(path.read_text())
        host.put(so.DSN,DSN.encode());self.admissions_run=True
        host.engine.service_code={name:{'/app/'+path:(ROOT/path).read_bytes() for path,_ in (*so.KNOWS,so.STEPS_ASIDE)} for name in so.SERVICES}
        host.put('admissions.token',b'tok-drainer');named=dict(MINIMOI_MC_DELEGATION_PRINCIPAL='principal',MINIMOI_MC_DELEGATION_ENV='dev')
        host.engine.service_env={so.PORTAL:named,so.WORKER:dict(named,DATABASE_URL=DSN),so.TASKS:{'PARTNERSHIP_ROOT':str(host.journal)}}
        with self.assertRaisesRegex(RuntimeRefused,'switch_session_is_live'):self.switch('directory')    # the base fixture's own, not yet drained
        self.sql("UPDATE guild.mc_runtime_bindings SET state='revoked' WHERE environment='dev' AND state IN ('awaiting_run','bound')")
        self.before_switching()
        for step in ('directory','dispatcher'):
            if step in self.markers():continue
            with self.assertRaisesRegex(RuntimeRefused,'dispatcher_cutover_required'):self.installer().enroll(self.tid,self.evidence)
            trial=self.switch(step);self.assertEqual(self.markers(),('directory',)*(step=='dispatcher'))
            self.assertTrue(trial['permanent']);self.assertEqual(self.switch(*trial['to_keep_it'].split())['state'],'done')
            self.assertEqual(self.switch(step),dict(state='already',step=step))
        self.assertEqual(self.markers(),('directory','dispatcher'))
        self.assertEqual((self.sessions(),Path(self.paths.config).read_bytes()),([],before))
        self.assertFalse(self.installer().enroll(self.tid,self.evidence)['started'])
        self.installed=load(self.paths.config);self.profile,streams,_=factory.validate(self.installed)
        self.ownership=Path(streams['ownership_directory']);self.registry=Path(streams['registry_directory'])
        self.executor,_=factory.enrolled_admissions(self.installed,self.profile);self.directory=self.executor.directory

    def before_switching(self):pass

    def switch(self,step,code=None):
        rows=lambda:[dict(check=k,state=s,detail=d) for k,(s,d) in self.host_.check().items()]
        return so.SwitchOver(self.installer(),check=SimpleNamespace(report=rows),running=lambda unit:self.admissions_run,token=str(self.host_.files/'admissions.token')).run(step,code)

    def markers(self):
        row=self.sql('SELECT EXISTS(SELECT 1 FROM guild.mc_agent_directory_cutovers WHERE installation=%s) AS directory,'
                     'EXISTS(SELECT 1 FROM guild.mc_dispatcher_cutovers WHERE installation=%s) AS dispatcher',(self.pin.installation,)*2)[0]
        return tuple(k for k in ('directory','dispatcher') if row[k])

    def sessions(self):
        return self.sql("SELECT enrollment_session_id::text AS id,enrollment_revoked_at IS NULL AS live FROM guild.mc_runtime_sessions "
                        "WHERE seat_id=%s AND installation=%s ORDER BY enrolled_at",(SEAT,self.pin.installation))

    def card(self):
        return dict(schema='minimoi.card.v1',card_id='C-root-1',repository=launch.REPO,ref=self.base_commit,
            workers=dict(reviewer=dict(actor='claude-code',route='claude-code.subscription',amount=1,cost_cap_usd=1)),
            briefs=dict(review='Ordinary research.'),attempts=1,step_deadline_s=600,**{'class':'review','class_version':1})

    def test_an_approved_card_is_admitted_and_run_by_the_installed_executor(self):
        self.request(doc=self.card());host=admissions.Admissions('tok-drainer',paths=(self.paths.config,))
        out=host.pass_once();self.assertEqual([s for _,s in out['drained']],['acknowledged'],out)
        done=self.runtime.pass_once();self.assertEqual(done['state'],'completed',done)
        cli,tools=(next(x['spec'] for x in self.engine.all() if x['spec']['role']==role) for role in ('cli','tools'))
        self.assertEqual((cli['image'],cli['auth_ref'],tools['labels']['commit']),(self.profile.cli_image,'claude-code',self.base_commit))

    def test_enrolling_again_starts_from_what_was_registered(self):
        self.lock.release();base=Path(self.paths.files)/'runtime.json';kept,old=base.read_bytes(),Path(self.paths.config).read_bytes()
        self.installer().enroll(self.tid,self.evidence);new=load(self.paths.config)
        self.assertNotEqual(Path(self.paths.config).read_bytes(),old);self.assertEqual(base.read_bytes(),kept)
        self.assertEqual((len(self.sessions()),len(new.json('executor_mappings'))),(2,1));factory.validate(new)

    def test_refusals_leave_the_installed_configuration(self):
        from core.mc_delegation_runner import host as host_module
        self.refuses('executor_task',task='TK-syn-pub');self.refuses('host_lock_held',host_module.HostRefused);self.lock.release()
        self.host_.engine.running=False;self.refuses('',Exception);self.host_.engine.running=True
        self.credentials.unlink();self.refuses('executor_not_signed_in');self.assertEqual([s['live'] for s in self.sessions()],[True])

    def test_check_sees_the_board_and_changes_nothing(self):
        counts=lambda:self.sql("SELECT relname,n_tup_ins+n_tup_upd+n_tup_del AS n FROM pg_stat_xact_user_tables ORDER BY 1")
        with patch.object(readiness,'TESTED',(1,)):self.assertRegex(self.host_.check()['database'][1],r'^PostgreSQL \d+ is not among the tested versions \(1\)$')
        before=counts();found=self.host_.check();self.assertEqual(found['board'],('ok','switched to enrolled executors'),found)
        version=self.sql("SELECT current_setting('server_version_num')::int/10000 AS n")[0]['n']
        self.assertEqual(found['database'],('ok',f'PostgreSQL {version}, all migrations present, the role as listed'));self.assertEqual(found['installed'][0],'ok',found)
        self.assertEqual(counts(),before)
        with patch.object(readiness,'TESTED',(1,)),patch.object(readiness,'MIGRATIONS',(*readiness.MIGRATIONS,('actions 999','mc_no_such_table'),
                ('actions 998','mc_delegations.no_such_column'),('dispatcher 997','mc_task_operations_kind_check:no_such_kind'))):
            state,detail=self.host_.check()['database']
        self.assertEqual(state,'blocked');self.assertIn('not among the tested versions (1)',detail);self.assertTrue(detail.endswith('missing migrations: actions 999, actions 998, dispatcher 997'),detail)
        self.sql("UPDATE guild.mc_tool_policy SET policy_version='mc-policy:other:"+'0'*64+"' WHERE environment='dev'")
        self.assertEqual(self.host_.check()['board'],('blocked','policy_is_not_the_active_one'))
        def write_try(cur):cur.execute('DELETE FROM guild.mc_installations')
        with self.assertRaisesRegex(Exception,'read-only'):readiness.Check(self.paths)._board(write_try)

    def test_check_names_what_the_role_lacks_and_what_is_too_much(self):
        database=lambda:self.host_.check()['database']
        def given(dsn,expected):self.host_.put('database.dsn',dsn.encode());self.assertEqual(database(),expected)
        given(executor_dsn(mc_installations='',mc_runtime_sessions='SELECT,UPDATE(generation)'),('blocked','this role lacks: SELECT mc_installations, '
              'UPDATE mc_installations, INSERT mc_runtime_sessions, UPDATE mc_runtime_sessions'))
        given(executor_dsn(mc_installations='SELECT,UPDATE(installation,active)',mc_dispatcher_cutovers='SELECT,INSERT(principal_id)',mc_agent_seats='SELECT,INSERT,UPDATE,DELETE'),
              ('blocked','this role has too much: DELETE mc_agent_seats, UPDATE mc_agent_seats, INSERT mc_dispatcher_cutovers, UPDATE mc_installations'))
        dsn=executor_dsn();admin('CREATE TABLE public.other_fixture(a int)');self.addCleanup(admin,'DROP TABLE public.other_fixture')
        admin('GRANT SELECT ON public.other_fixture TO PUBLIC');given(dsn,('ok',database()[1]))
        for sql,undo,found in ((f'GRANT INSERT ON public.other_fixture TO {ROLE}',f'REVOKE INSERT ON public.other_fixture FROM {ROLE}','table other_fixture'),
                (f'GRANT CREATE ON DATABASE {DATABASE} TO {ROLE}',f'REVOKE CREATE ON DATABASE {DATABASE} FROM {ROLE}',f'database {DATABASE}'),
                (f'ALTER TABLE public.other_fixture OWNER TO {ROLE}','ALTER TABLE public.other_fixture OWNER TO CURRENT_USER','table other_fixture'),
                (f'GRANT EXECUTE ON FUNCTION pg_read_file(text) TO {ROLE}',f'REVOKE EXECUTE ON FUNCTION pg_read_file(text) FROM {ROLE}','function pg_read_file(text)'),
                (f'GRANT SELECT ON guild.mc_delegations TO {ROLE} WITH GRANT OPTION',f'REVOKE GRANT OPTION FOR SELECT ON guild.mc_delegations FROM {ROLE}','SELECT to pass on mc_delegations'),
                (f'GRANT CREATE ON SCHEMA guild TO {ROLE}',f'REVOKE CREATE ON SCHEMA guild FROM {ROLE}','new tables in guild'),
                (f'ALTER ROLE {ROLE} CREATEROLE',f'ALTER ROLE {ROLE} NOCREATEROLE','special powers'),(f'GRANT pg_read_all_stats TO {ROLE}',f'REVOKE pg_read_all_stats FROM {ROLE}','another role')):
            admin(sql);self.assertEqual(database(),('blocked','this role has too much: '+found));admin(undo)
        if admin("SELECT current_setting('server_version_num')::int")[0][0]>=170000:
            admin(f'GRANT MAINTAIN ON guild.mc_delegations TO {ROLE}');self.assertEqual(database(),('blocked','this role has too much: MAINTAIN mc_delegations'));admin(f'REVOKE MAINTAIN ON guild.mc_delegations FROM {ROLE}')
        # An owner can always take back what it gave up, so exactly the listed rights are not enough.
        table='guild.mc_action_receipts';admin(f'ALTER TABLE {table} OWNER TO {ROLE};REVOKE ALL ON {table} FROM {ROLE};GRANT SELECT,UPDATE(updated_at) ON {table} TO {ROLE}')
        try:self.assertEqual(database(),('blocked','this role has too much: table guild.mc_action_receipts'))
        finally:admin(f'ALTER TABLE {table} OWNER TO CURRENT_USER;GRANT ALL ON {table} TO CURRENT_USER')
        self.host_.put('database.dsn',executor_dsn().encode());self.assertEqual(database()[0],'ok')
        admin(f'REVOKE USAGE ON SCHEMA guild FROM {ROLE}');self.assertEqual(database(),('blocked','this role lacks: schema guild'))
        self.host_.put('database.dsn',DSN.encode());self.assertRegex(database()[1],'^this role has too much: special powers, new tables in guild, .* and [0-9]+ more$')

    def test_the_executors_role_cannot_do_what_only_the_owner_may(self):
        self.assertEqual(len([s for s in statements().splitlines() if 'CREATE ROLE' in s and ' NOLOGIN ' in s and 'PASSWORD' not in s]),1) # unusable until the owner acts
        dsn=executor_dsn();conn=psycopg2.connect(dsn);conn.autocommit=True;self.addCleanup(conn.close)
        for sql in ('INSERT INTO guild.mc_dispatcher_cutovers(principal_id) VALUES(1)','INSERT INTO guild.mc_agent_directory_cutovers(installation) VALUES(1)',
                'UPDATE guild.mc_installations SET active=true','UPDATE guild.mc_installations SET restore_epoch=gen_random_uuid()','UPDATE guild.mc_agent_seats SET enabled=true','UPDATE guild.mc_agent_seats SET version=1',
                'UPDATE guild.mc_observed_qualifications SET revoked_at=NULL','UPDATE guild.mc_runtime_enrollments SET revoked_at=NULL','UPDATE guild.mc_action_receipts SET state=1',
                'UPDATE guild.mc_scoped_controls SET version=2','INSERT INTO guild.mc_scoped_controls(installation) VALUES(1)','UPDATE guild.mc_tool_policy SET policy_version=1',
                'UPDATE guild.mc_runtime_sessions SET enrollment_expires_at=now()','UPDATE guild.mc_observed_qualifications SET expires_at=now()',
                'UPDATE guild.mc_runtime_enrollments SET expires_at=now()','DELETE FROM guild.mc_delegation_events','DELETE FROM guild.mc_action_grants','SELECT 1 FROM guild.mc_tool_turns'):
            with conn.cursor() as cur,self.assertRaises(psycopg2.errors.InsufficientPrivilege,msg=sql):cur.execute(sql)
        other=psycopg2.connect(dsn);self.addCleanup(other.close)                                     # it can look one up, with the lock that takes
        with self.assertRaisesRegex(ActionContractError,'receipt_not_found'):ReceiptStore().read(other,'principal','dev',str(uuid4()))
        other.close()
        # The columns it may change only to lock a row cannot really be changed.
        for table in ('mc_installations','mc_agent_seats','mc_observed_qualifications','mc_runtime_enrollments'):
            with conn.cursor() as cur:
                cur.execute(f'SELECT count(*) FROM guild.{table} WHERE installation=%s',(self.pin.installation,));self.assertTrue(cur.fetchone()[0],table)
                with self.assertRaises(psycopg2.errors.ForeignKeyViolation,msg=table):cur.execute(f'UPDATE guild.{table} SET installation=%s WHERE installation=%s',(str(uuid4()),self.pin.installation))
        with conn.cursor() as cur,self.assertRaisesRegex(Exception,'revo'):
            cur.execute('UPDATE guild.mc_runtime_sessions SET enrollment_revoked_at=now() WHERE seat_id=%s',(SEAT,));cur.execute('UPDATE guild.mc_runtime_sessions SET enrollment_revoked_at=NULL WHERE seat_id=%s',(SEAT,))


class SwitchOverTests(InstalledExecutorTests):
    """Every refusal before the switch; afterwards the set-up goes on and the card test below really runs on the switched board."""
    def refused(self,code,step='dispatcher',given=None,error=RuntimeRefused):
        kept=self.markers()
        with self.assertRaisesRegex(error,code):self.switch(step,given)
        self.assertEqual(self.markers(),kept)

    def open_item(self,state):
        self.sql("INSERT INTO guild.mc_delegations(request_id,job_id,principal_id,environment,actor,scope,repository,ref,brief,cost_cap_usd,deadline,state) "
                 "VALUES(gen_random_uuid(),%s,'principal','dev','claude-code','research','repo',%s,'b',1,clock_timestamp()+interval '1 hour',%s)",(f'switch-{uuid4()}','0'*40,state))

    def before_switching(self):
        engine=self.host_.engine;path,other=(f'/app/{p}' for p,_ in so.KNOWS);code=engine.service_code
        self.refused('directory_cutover_required')                                                  # the harmless one comes first
        for step in ('directory','dispatcher'):
            for name in so.SERVICES:
                kept=code[name]
                code[name]=dict(kept,**{path:b'an older release'});self.refused('switch_service_is_older',step)
                code[name]=dict(kept,**{other:b'an older release'});self.refused('switch_service_is_older',step)
                code[name]={path:kept[path]};self.refused('switch_service_code_unknown',step)
                del code[name];self.refused('switch_service_missing',step);code[name]=kept
        path='/app/'+so.STEPS_ASIDE[0];kept=code[so.WORKER];code[so.WORKER]=dict(kept,**{path:b'an older release'})
        for step in ('directory','dispatcher'):self.refused('switch_service_is_older',step)
        code[so.WORKER]=kept;env=engine.service_env;other=make_dsn(DSN,dbname='postgres');url=str(write(self.work/'db.url',other.encode()))
        live=env[so.WORKER];who='MINIMOI_MC_DELEGATION_PRINCIPAL'
        for service,settings,why in ((so.WORKER,dict(live,DATABASE_URL=other),'switch_other_database'),(so.WORKER,dict(live,DATABASE_URL_FILE=url),'switch_other_database'),
                (so.WORKER,dict(live,**{who:'owner:principal'}),'switch_other_principal'),(so.WORKER,{k:v for k,v in live.items() if k!=who},'switch_other_principal'),
                (so.WORKER,dict(live,MINIMOI_MC_DELEGATION_ENV='prod'),'switch_other_principal'),(so.PORTAL,dict(env[so.PORTAL],**{who:'owner:principal'}),'switch_other_principal'),
                (so.TASKS,{'PARTNERSHIP_ROOT':str(self.work)},'switch_other_journal'),(so.TASKS,{},'switch_service_unreachable'),(so.WORKER,None,'switch_service_unreachable')):
            kept=env.pop(service)
            if settings is not None:env[service]=settings
            for step in so.STEPS:self.refused(why,step)
            env[service]=kept
        env[so.PORTAL]={}                                                                          # a portal that hands out nothing
        engine.running=False;self.refused('switch_not_ready_egress','directory');engine.running=True
        kept=(self.host_.files/ei.DSN).read_bytes();self.host_.put(ei.DSN,kept.replace(b'dbname='+DATABASE.encode(),b'dbname=postgres'));self.refused('switch_other_database');self.host_.put(ei.DSN,kept)
        for token in (b'tok-unknown',b'tok-platform-recorder',b'tok-platform',b'tok-principal'):self.host_.put('admissions.token',token);self.refused('switch_admissions_token','directory')
        self.host_.put('admissions.token',b'tok-drainer')
        switch=so.SwitchOver(self.installer(),check=SimpleNamespace(report=lambda:[]),running=lambda unit:True,token=str(self.host_.files/'admissions.token'));switch.ready()
        real=Bindings.resolve
        with patch.object(Bindings,'resolve',lambda *a:replace(real(*a),operations=frozenset())),self.assertRaisesRegex(RuntimeRefused,'switch_admissions_token'):switch.ready()
        switch.document=dict(switch.document,data_scope='shared:build')
        with self.assertRaisesRegex(RuntimeRefused,'switch_admissions_token'):switch.ready()
        self.refused('switch_facts_changed','directory','0'*16)
        code_now=self.switch('directory')['to_keep_it'].split()[1];self.assertEqual(self.markers(),())
        with self.connect() as c,c.cursor() as cur:                                                # what a trial takes is given back
            cur.execute("SET lock_timeout='1s'");cur.execute('LOCK TABLE guild.mc_runtime_sessions IN EXCLUSIVE MODE')
        for step,given in (('directory',code_now),('directory',None)):                             # replaced while the step waited for its locks
            with patch.object(so.SwitchOver,'image',lambda self,name:'sha256:'+'9'*64):self.refused('switch_services_changed',step,given)
        self.switch('directory',code_now)

        self.admissions_run=False;self.refused('switch_admissions_not_running');self.admissions_run=True
        engine.running=False;self.refused('switch_not_ready_egress');engine.running=True
        policy=self.sql("SELECT policy_version AS v FROM guild.mc_tool_policy WHERE environment='dev'")[0]['v'];change="UPDATE guild.mc_tool_policy SET policy_version=%s WHERE environment='dev'"
        self.sql(change,('mc-policy:other:'+'0'*64,));self.refused('switch_not_ready_board');self.sql(change,(policy,))
        with patch.object(so.SwitchOver,'no_card_on_its_way',side_effect=RuntimeRefused('a_card')):self.refused('a_card')
        for state in ('proposed','queued','running'):
            self.open_item(state);self.refused('switch_work_is_open')
            self.sql("DELETE FROM guild.mc_delegations WHERE job_id LIKE 'switch-%%' AND state=%s",(state,))
        self.sql("DELETE FROM guild.mc_delegation_runners WHERE runner_id LIKE 'switch-%%'")
        runner="INSERT INTO guild.mc_delegation_runners(runner_id,state,capabilities,seen_at,environment) VALUES(%s,'idle','[]',clock_timestamp()-%s::interval,%s)"
        for row in (('switch-mac','1 minute',None),('switch-prod','1 minute','prod'),('switch-gone','30 days','dev')):self.sql(runner,row)
        trial=self.switch('dispatcher');stops=trial['runners_that_stop']
        self.assertEqual([n for n in stops if n.startswith('switch-')],['switch-gone','switch-mac']);self.assertFalse([n for n in stops if '/' in n])
        self.sql(runner,('switch-new','1 minute','dev'))
        self.refused('switch_facts_changed',given=trial['to_keep_it'].split()[1])                  # another runner than was shown
        self.host_.put(so.DSN,make_dsn(DSN,dbname='postgres').encode());self.refused('switch_other_database')
        self.host_.put(so.DSN,DSN.encode())

    def test_an_approved_card_on_its_way_holds_up_the_switch(self):
        journal=self.svc.journal;check=lambda:journal.view(lambda:so.SwitchOver(self.installer()).no_card_on_its_way(journal))
        check();self.request(doc=self.card())
        with self.assertRaisesRegex(RuntimeRefused,'switch_approved_card_waiting'):check()
        (path,)=[p for p in (journal.root/DIRS['outbox']).glob('*.json') if json.loads(p.read_text())['operation']=='admit_bundle'];row=json.loads(path.read_text());given=row['approval']
        switch=so.SwitchOver(self.installer())
        def made_up(fine,**change):
            fake=SimpleNamespace(root=journal.root,read=lambda name:dict(row,**change) if Path(name).name==path.name else None)
            if fine:return switch.no_card_on_its_way(fake)
            with self.assertRaisesRegex(RuntimeRefused,'^switch_approved_card_waiting_'+row['operation_id'].replace('-','_')):switch.no_card_on_its_way(fake)
        made_up(False);made_up(True,approval=None);made_up(True,approval=dict(given,spent_at=given['approved_at']));made_up(True,approval=dict(given,approved_at='2026-01-01T00:00:00Z'))
        for state in ('attempted','unknown'):made_up(False,state=state,approval=dict(given,spent_at=given['approved_at']))
        made_up(True,state='acknowledged')
        admissions.Admissions('tok-drainer',paths=(self.paths.config,)).pass_once();check()


@unittest.skipUnless(DSN,'disposable PostgreSQL required')
class FirstInstallationTests(unittest.TestCase):
    """A database that has never had an installation: one of its own, dropped afterwards."""
    def setUp(self):
        self.name='switch_'+uuid4().hex[:12];self.admin('CREATE DATABASE '+self.name);self.addCleanup(self.admin,f'DROP DATABASE {self.name} WITH (FORCE)')
        self.dsn=make_dsn(DSN,dbname=self.name);self.assertNotEqual(self.dsn,DSN)
        with self.connect() as c,c.cursor() as cur:
            cur.execute('CREATE SCHEMA IF NOT EXISTS guild')
            for name in ('001_runtime_bindings','004_action_receipts','005_action_grants','007_installation_authority'):cur.execute((ROOT/f'core/minimoi_actions/sql/{name}.sql').read_text())
        self.switch=so.SwitchOver.__new__(so.SwitchOver);self.switch.pin=EpochPin('home','dev',str(uuid4()));self.switch.principal='principal'
        self.switch.document=dict(journal=dict(path='/journal',device=1,inode=2));self.switch.connect=lambda name=None:psycopg2.connect(self.dsn)
        self.switch.inside=lambda service,code:{so.TASKS:[1,2],so.PORTAL:['principal','dev']}.get(service) or [list(self.rows(so.WHICH)[0]),['principal','dev']]

    def admin(self,sql):
        conn=psycopg2.connect(DSN);conn.autocommit=True
        try:
            with conn.cursor() as cur:cur.execute(sql)
        finally:conn.close()

    def connect(self):return psycopg2.connect(self.dsn)
    def rows(self,sql='SELECT installation,restore_epoch::text,active FROM guild.mc_installations'):
        conn=self.connect()
        try:
            with conn.cursor() as cur:cur.execute(sql);return cur.fetchall() if cur.description else conn.commit()
        finally:conn.close()

    def test_trial_then_kept_then_repeated(self):
        trial=self.switch.run('installation');self.assertEqual((self.rows(),trial['permanent']),([],False))
        with self.assertRaisesRegex(RuntimeRefused,'switch_facts_changed'):self.switch.run('installation','0'*16)
        self.assertEqual(self.rows(),[]);code=trial['to_keep_it'].split()[1]
        board=list(self.rows(so.WHICH)[0]);moved=[*board[:2],'1.0']       # the same database, started again or restored
        with patch.object(so.SwitchOver,'same_board',lambda self:dict(zip(('system','name','started'),moved))):
            with self.assertRaisesRegex(RuntimeRefused,'switch_facts_changed'):self.switch.run('installation',code)
        self.assertEqual((self.rows(),trial['database']['name']),([],self.name))
        self.assertEqual(self.switch.run('installation',code)['state'],'done');self.assertEqual(self.rows(),[('home',self.switch.pin.epoch,True)])
        self.assertEqual(self.switch.run('installation',code)['state'],'already')
        self.rows('UPDATE guild.mc_installations SET active=false')                              # as after a restore
        with self.assertRaisesRegex(RuntimeRefused,'installation_quarantined'):self.switch.run('installation',code)
        pin=self.switch.pin;self.switch.pin=EpochPin('home','dev',str(uuid4()))
        with self.assertRaisesRegex(RuntimeRefused,'installation_epoch_stale'):self.switch.run('installation')
        self.switch.pin=EpochPin('another','dev',pin.epoch)
        with self.assertRaisesRegex(RuntimeRefused,'switch_other_installation'):self.switch.run('installation')
        self.assertEqual(len(self.rows()),1)


class ReviewerBesideInstalledExecutorTests(FromAnEmptyHost,installed.InstalledReviewerTests):
    """The complete review, where the first installation also came from its installer."""
    def enroll_seat(self):
        def first(work,mp,**_):
            host=self.empty_host();host.install();etc=host.etc
            given=json.loads((Path(ri.__file__).parent/'reviewer.example.json').read_text());write(etc/'reviewer/reviewer.json',dict(given,worker_identity_ref='reviewer-sign-in'))
            return ri.Paths(host.paths.config,str(etc/'second.json'),str(etc/'streams-second.json'),str(etc/'reviewer'),str(work/'reviewer-state')),host.kernel,None
        with patch.object(installed,'first_installation',first):super().enroll_seat()
        self.registry=Path(self.installed.json('streams')['registry_directory']) # publication and review share it, as on a host

    def publish_side(self,repo):
        super().publish_side(repo);self.reviews.config['author_worker_ref']=load(self.paths.first).json('profile')['worker_auth_ref']


def only(cls,*keep):
    for name in dir(cls):
        if name.startswith('test_') and name not in cls.__dict__ and name not in keep:setattr(cls,name,None)


only(InstalledExecutorTests)
only(SwitchOverTests,'test_an_approved_card_is_admitted_and_run_by_the_installed_executor')
only(ReviewerBesideInstalledExecutorTests,'test_edition_is_reviewed_by_its_own_seat_and_the_verdict_recorded')
