"""The installer's enrollment on a real database, then one review with exactly what it wrote.

Same real and synthetic parts as test_review_launch_postgres. The seat, its
host file, configuration, controller, card, session, binding, qualification and credential
all come from reviewer_install and the runtime's own composition; the
qualification evidence is synthetic.
"""
from datetime import datetime,timezone
import json
from pathlib import Path
import shutil
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'tests/minimoi_actions'),str(ROOT/'tests/mc_delegation_dispatcher')]
from tests.agent_executor_runtime import test_review_launch_postgres as launch
from tests.agent_executor_runtime.test_reviewer_install import first_installation,signed_in,trusted_directory,write
from tests.agent_executor_linux.test_build_registry import unseal
from tests.partnership import synth as syn
from tests.agent_executor_runtime.executor_role import executor_dsn
from core.mc_delegation_runner import host as host_module
from core.minimoi_actions.agent_directory import Card
from services.agent_executor_linux import registry as r
from services.agent_executor_runtime import factory,reviewer_install as ri,seat_install
from services.agent_executor_operator.store import Store
from services.agent_executor_runtime.closure import RuntimeClosure
from services.agent_executor_runtime.configuration import RuntimeRefused,load
from services.partnership_tasks.root_admission import JournalRootAdmission


class InstalledReviewerTests(launch.ReviewLaunchTests):
    host_id,operator_id='staging-reviewer','staging-reviewer-operator'

    def setUp(self):
        self.trusted=trusted_directory();self.addCleanup(lambda:(unseal(self.trusted),shutil.rmtree(self.trusted)))
        before=tempfile.tempdir;tempfile.tempdir=str(self.trusted);self.addCleanup(setattr,tempfile,'tempdir',before)
        super().setUp()

    def register_workers(self):r.register_worker(self.registry,'reviewer',identity_ref='fixture-account') # base fixture's own

    def enroll_seat(self):
        self.mp.setenv('HOME',str(self.work/'home'))
        self.seat='claude-reviewer'
        self.flow.ok(syn.cmd('task.assign','task',self.tid,dict(role='holder',seat=self.seat,reason='The review seat.'),
                             expected=self.flow.rev('task',self.tid)),'tok-mc')
        with patch.object(syn,'Bindings',lambda records:records):bindings=syn.bindings('dev')
        shared=dict(journal=Path(self.svc.journal.root),dsn=executor_dsn(),authority=self.authority_values(),task_bindings=bindings,
            policy=(self.secure/'policy.json').read_bytes(),policy_authority=(self.secure/'authority.json').read_bytes())
        self.paths,kernel,_=first_installation(self.work,self.mp,repository=launch.REPO,source=self.source,shared=shared,
            installation=self.pin.installation,restore_epoch=self.pin.epoch)
        self.installer=lambda:ri.Reviewer(self.paths,kernel)
        self.installer().seat();digest=self.installer().register()['runtime_digest'];self.credentials=signed_in(self.installer())
        self.evidence=str(write(self.work/'evidence.json',dict(schema=ri.Reviewer.EVIDENCE,runtime_digest=digest,observer='synthetic-observer',
            observed_at=datetime.now(timezone.utc).isoformat(),passed=True)))
        for code in ('dispatcher_cutover_required','directory_cutover_required'):
            with self.assertRaisesRegex(RuntimeRefused,code):self.installer().enroll(self.tid,self.evidence)
            if code.startswith('dispatcher'):self.executor.scope.activate(self.connect)
        with self.connect() as c:self.directory.activate_cutover(c,self.pin,legacy_drained=True)
        self.assertEqual(self.sessions(),[]);self.assertFalse(Path(self.paths.config).exists())
        out=self.installer().enroll(self.tid,self.evidence);self.assertEqual(out['started'],False)
        self.use(load(self.paths.config))

    def use(self,config):
        self.installed=config;self.profile,streams,_=factory.validate(config);factory.separate(load(self.paths.first),config)
        self.ownership=Path(streams['ownership_directory'])
        self.executor,_=factory.enrolled_admissions(config,self.profile);self.directory=self.executor.directory

    def compose(self,doc,authority,store,clock):
        """The installed controller itself; only the container engine and the Linux clock are replaced."""
        physical=factory.Physical(store,clock,self.engine,self.profile,RuntimeClosure(str(self.registry),self.profile,self.host_id,self.operator_id))
        with patch.object(factory,'physical',lambda config:physical):controller=factory.compose_controller(self.installed)
        self.addCleanup(controller.lock.release);self.lock=controller.lock
        self.launches=controller.authority;self.store=self.port.store=self.launches.store;self.scope=self.launches.admissions.scope
        self.port.root_admission=JournalRootAdmission(self.scope.service,'tok-drainer')
        return controller.runtime

    def sessions(self):
        return self.sql("SELECT enrollment_session_id::text AS id,enrollment_revoked_at IS NULL AS live FROM guild.mc_runtime_sessions "
                        "WHERE seat_id='claude-reviewer' AND installation=%s ORDER BY enrolled_at",(self.pin.installation,))

    def test_enrolling_again_replaces_the_configuration_and_keeps_the_card(self):
        self.lock.release();old=Path(self.paths.config).read_bytes();self.installer().enroll(self.tid,self.evidence)
        self.assertNotEqual(Path(self.paths.config).read_bytes(),old);self.assertEqual(len(self.sessions()),2)
        self.assertEqual(self.sql("SELECT card_revision FROM guild.mc_agent_seats WHERE seat_id='claude-reviewer' AND installation=%s",
            (self.pin.installation,)),self.sql('SELECT 1::bigint AS card_revision'))
        factory.validate(load(self.paths.config))

    def refuses(self,code,error=RuntimeRefused,task=None):
        before=Path(self.paths.config).read_bytes()
        with self.assertRaisesRegex(error,code):self.installer().enroll(task or self.tid,self.evidence)
        self.assertEqual(Path(self.paths.config).read_bytes(),before)

    def test_refusals_leave_the_installed_configuration_and_no_live_session(self):
        self.refuses('reviewer_task',task='TK-syn-pub')                    # held by codex
        self.refuses('host_lock_held',host_module.HostRefused)            # its controller is running
        self.lock.release()
        with patch.object(Store,'active',lambda _:[{}]):self.refuses('reviewer_busy')
        real=factory.enrolled_admissions
        def broken(*a):
            admissions,connect=real(*a);return SimpleNamespace(issue_to_file=lambda *a,**k:(_ for _ in ()).throw(OSError('synthetic disk'))),connect
        with patch.object(seat_install,'enrolled_admissions',broken):self.refuses('synthetic disk',OSError)
        self.assertEqual([s['live'] for s in self.sessions()],[True,False])
        with patch.object(ri,'separate',side_effect=RuntimeRefused('synthetic_shared')):self.refuses('synthetic_shared')
        self.assertEqual([s['live'] for s in self.sessions()],[True,False,False])
        self.credentials.unlink();self.refuses('reviewer_not_signed_in')

    def test_a_seat_that_means_something_else_is_never_taken_over(self):
        self.lock.release();seat="WHERE seat_id='claude-reviewer' AND installation=%s"
        self.sql("UPDATE guild.mc_agent_seats SET enabled=false "+seat,(self.pin.installation,));self.refuses('reviewer_seat_taken')
        self.sql("UPDATE guild.mc_agent_seats SET enabled=true "+seat,(self.pin.installation,))
        agents=self.directory
        with self.connect() as c:
            card=agents.read_card(c,self.pin,'principal','claude-reviewer',1,read_scopes=('personal',))['card']
            for name in ('work_kinds','operations','scopes'):card[name]=tuple(card[name])
            agents.put_card(c,self.pin,'principal','claude-reviewer',Card(**dict(card,host_ref='another-host')),request_id=str(uuid4()),expected_version=1)
        self.refuses('reviewer_seat_taken')

    def test_reviewer_still_loads_after_the_first_installation_changed(self):
        doc=json.loads(Path(self.paths.first).read_bytes())
        for name in ('policy','policy_authority','task_bindings','authority','host'):write(doc['files'][name]['path'],{'changed':name})
        with self.assertRaises(RuntimeRefused):load(self.paths.first)
        factory.validate(load(self.paths.config))


# Beside its own tests, the installed seat runs the one complete review.
KEEP={name for name in InstalledReviewerTests.__dict__ if name.startswith('test_')}|{
    'test_edition_is_reviewed_by_its_own_seat_and_the_verdict_recorded'}
for name in dir(launch.ReviewLaunchTests):
    if name.startswith('test_') and name not in KEEP:setattr(InstalledReviewerTests,name,None)
