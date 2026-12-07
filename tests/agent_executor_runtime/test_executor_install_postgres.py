"""The research executor's installer on a real database: one card with exactly what it wrote, then a review beside it.

Same real and synthetic parts as test_reviewer_install_postgres and
test_executor_install: PostgreSQL, journal, approval, admission, dispatcher,
runner and the installed controller are real; the container engine, mounts,
cgroups and the qualification evidence are synthetic. No provider.
"""
from datetime import datetime,timezone
import json
from pathlib import Path
import sys
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'tests/minimoi_actions'),str(ROOT/'tests/mc_delegation_dispatcher')]
from tests.agent_executor_runtime import test_review_launch_postgres as launch,test_reviewer_install_postgres as installed
from tests.agent_executor_runtime.test_executor_install import Host
from tests.agent_executor_runtime.test_reviewer_install import signed_in,write
from tests.agent_executor_operator.test_operator import Engine
from tests.partnership import synth as syn
from postgres_fixture_support import DSN
from services.agent_executor_linux import registry as r,review_checkout as rc
from services.agent_executor_runtime import admissions,executor_install as ei,factory,readiness,reviewer_install as ri
from services.agent_executor_runtime.closure import RuntimeClosure
from services.agent_executor_runtime.configuration import RuntimeRefused,load

SEAT='claude-executor' # the fixture's own claude-code is another host's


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
        host.put('authority.json',values);host.put('database.dsn',DSN.encode())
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
        for code in ('dispatcher_cutover_required','directory_cutover_required'):
            with self.assertRaisesRegex(RuntimeRefused,code):self.installer().enroll(self.tid,self.evidence)
            if code.startswith('dispatcher'):self.executor.scope.activate(self.connect)
        with self.connect() as c:self.directory.activate_cutover(c,self.pin,legacy_drained=True)
        self.assertEqual((self.sessions(),Path(self.paths.config).read_bytes()),([],before))
        self.assertFalse(self.installer().enroll(self.tid,self.evidence)['started'])
        self.installed=load(self.paths.config);self.profile,streams,_=factory.validate(self.installed)
        self.ownership=Path(streams['ownership_directory']);self.registry=Path(streams['registry_directory'])
        self.executor,_=factory.enrolled_admissions(self.installed,self.profile);self.directory=self.executor.directory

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
        self.assertEqual(self.host_.check()['database'],('blocked','missing migrations: dispatcher 006, dispatcher 007')) # this fixture has none
        with patch.object(readiness,'TESTED',(1,)):self.assertRegex(self.host_.check()['database'][1],r'^PostgreSQL \d+ is not among the tested versions \(1\); ')
        for path in sorted((ROOT/'core/mc_delegation_dispatcher/sql').glob('00[67]*.sql')):
            with self.connect() as c,c.cursor() as cur:cur.execute(path.read_text())
        before=counts();found=self.host_.check();self.assertEqual(found['board'],('ok','switched to enrolled executors'),found)
        version=self.sql("SELECT current_setting('server_version_num')::int/10000 AS n")[0]['n']
        self.assertEqual(found['database'],('ok',f'PostgreSQL {version}, all migrations present'));self.assertEqual(found['installed'][0],'ok',found)
        self.assertEqual(counts(),before)
        with patch.object(readiness,'TESTED',(1,)),patch.object(readiness,'MIGRATIONS',(*readiness.MIGRATIONS,('actions 999','mc_no_such_table'),
                ('actions 998','mc_delegations.no_such_column'),('dispatcher 997','mc_task_operations_kind_check:no_such_kind'))):
            state,detail=self.host_.check()['database']
        self.assertEqual(state,'blocked');self.assertIn('not among the tested versions (1)',detail);self.assertTrue(detail.endswith('missing migrations: actions 999, actions 998, dispatcher 997'),detail)
        self.sql("UPDATE guild.mc_tool_policy SET policy_version='mc-policy:other:"+'0'*64+"' WHERE environment='dev'")
        self.assertEqual(self.host_.check()['board'],('blocked','policy_is_not_the_active_one'))
        self.sql('DROP ROLE IF EXISTS executor_check_fixture');self.sql('CREATE ROLE executor_check_fixture LOGIN')
        self.addCleanup(lambda:self.sql('DROP OWNED BY executor_check_fixture;DROP ROLE executor_check_fixture'))
        self.sql('GRANT USAGE ON SCHEMA guild TO executor_check_fixture;GRANT SELECT ON ALL TABLES IN SCHEMA guild TO executor_check_fixture;'
                 'REVOKE SELECT ON guild.mc_installations FROM executor_check_fixture')
        self.host_.put('database.dsn',DSN.replace('user=mc_fixture','user=executor_check_fixture').encode())
        self.assertEqual(self.host_.check()['database'],('blocked','this role may not read: mc_installations'))
        self.host_.put('database.dsn',DSN.encode())
        def write_try(cur):cur.execute('DELETE FROM guild.mc_installations')
        with self.assertRaisesRegex(Exception,'read-only'):readiness.Check(self.paths)._board(write_try)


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
only(ReviewerBesideInstalledExecutorTests,'test_edition_is_reviewed_by_its_own_seat_and_the_verdict_recorded')
