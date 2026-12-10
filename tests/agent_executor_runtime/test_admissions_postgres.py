"""After the cutover: the container's worker steps aside and the host process admits.

Same real and synthetic parts as test_reviewer_install_postgres, whose installed
files this process reads. Both workers here are the shipped code.
"""
from datetime import datetime,timedelta,timezone
import hashlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'tests/minimoi_actions'),str(ROOT/'tests/mc_delegation_dispatcher')]
from tests.agent_executor_runtime.test_reviewer_install import write
from tests.agent_executor_runtime import test_reviewer_install_postgres as installed
from tests.partnership import synth as syn
import psycopg2
from core.mc_delegation_dispatcher import production
from core.mc_delegation_dispatcher.cards import CardRefused
from core.mc_delegation_dispatcher.store import Authority,DispatcherStore
from services.agent_executor_runtime import admissions
from services.partnership_tasks import worker
from services.partnership_tasks.harness_port import HarnessDispatcher
from services.partnership_tasks.outbox import HarnessRefused
from services.partnership_tasks.reconstruct import outbox_queue
from services.partnership_tasks.root_admission import JournalRootAdmission

TOKEN='tok-drainer'


class AdmissionTests(installed.InstalledReviewerTests):
    def setUp(self):
        super().setUp();self.host=admissions.Admissions(TOKEN,paths=(self.paths.first,self.paths.config))
        # The container's worker: the ordinary store, exactly as worker.main builds it.
        ordinary=production.store(self.connect,principal='principal',environment='dev',authority=Authority.parse(self.authority_values()))
        self.container=HarnessDispatcher(ordinary,lambda op:self.svc.get('outbox',op,TOKEN),owner='principal',
                                         unreachable=(psycopg2.OperationalError,psycopg2.InterfaceError))

    def container_pass(self):
        return worker.one_pass(drainer=SimpleNamespace(outbox_pending=lambda:outbox_queue(self.svc,TOKEN)),svc=self.svc,
                               harness=self.container,notices=None,door=None,token=TOKEN)

    def entry(self,op):return self.svc.get('outbox',op,TOKEN)

    def approved(self):
        op=self.ask()['operation_id'];self.assertEqual(syn.approve_admission(self.svc,op)['outcome'],'accepted');return op

    def held(self,op,code):
        report=self.host.pass_once();self.assertIn(code,report['held'].get(op,''),report);self.assertEqual(report['drained'],[])
        entry=self.entry(op);self.assertEqual((entry['state'],entry['attempts'],entry['approval']['spent_at']),('pending',[],None))

    def test_the_host_admits_what_the_container_leaves_and_the_review_runs(self):
        op=self.ask()['operation_id'];self.assertEqual(self.host.pass_once()['drained'],[])     # the owner has not approved
        self.assertEqual(syn.approve_admission(self.svc,op)['outcome'],'accepted')
        out=self.container_pass();self.assertEqual(out['drained'],[]);self.assertNotIn('revoked',out)
        self.assertEqual(self.entry(op)['attempts'],[])
        out=self.host.pass_once();self.assertEqual(out['drained'],[(op,'acknowledged')],out)
        self.assertEqual(list(out['problems']),['first.json'])       # an unusable neighbour holds up nothing else
        self.assertEqual(self.host.pass_once()['drained'],[])
        done=self.runtime.pass_once();self.assertEqual(done['state'],'completed',done);self.assertEqual(self.record(),'recorded')

    def test_nothing_happens_before_the_cutover(self):
        op=self.approved()
        with patch.object(DispatcherStore,'enrolled_installation',lambda _:None):
            self.assertEqual(self.host.pass_once()['state'],'before_cutover')
            self.assertFalse(self.container.admits_elsewhere())
        self.assertEqual(self.entry(op)['attempts'],[])

    def test_an_executor_that_is_not_ready_keeps_the_approval(self):
        op=self.approved();where=' WHERE installation=%s AND environment=%s';pin=(self.pin.installation,'dev')
        self.sql('UPDATE guild.mc_installations SET active=false'+where,pin);self.held(op,'installation_quarantined')
        self.sql('UPDATE guild.mc_installations SET active=true'+where,pin)
        mapping,=self.installed.json('executor_mappings');path=Path(mapping['credential_path']);kept=path.read_bytes()
        path.chmod(0o600);path.write_bytes(json.dumps(dict(json.loads(kept),token='x'*43)).encode());self.held(op,'enrollment')
        path.write_bytes(kept);self.held(op,'executor_credential_changed')  # put right: read afresh, without a restart
        self.assertEqual(self.host.pass_once()['drained'],[(op,'acknowledged')])

    def test_a_card_for_another_commit_or_another_host_waits_with_its_approval(self):
        op=self.approved();real=admissions.Installed;ref=self.entry(op)['packet']['ref']
        def seat(commit,host=None):
            def build(config,token):
                s=real(config,token)
                if commit:s.profile=SimpleNamespace(profile_id='claude-subscription-research-v1',commit=commit)
                if host:s.config=SimpleNamespace(digest=config.digest,document=dict(config.document,host_id=host))
                return s
            self.host._kept.clear();return patch.object(admissions,'Installed',build)
        with seat('f'*40):self.held(op,'executor_other_commit')
        with seat(None,'other-host'):self.held(op,'executor_runner_mismatch')
        with seat(ref):self.assertEqual(self.host.pass_once()['drained'],[(op,'acknowledged')])

    def test_a_task_no_installation_or_two_installations_claim_waits(self):
        op=self.approved();copy=str(write(Path(self.paths.config).with_name('copy.json'),Path(self.paths.config).read_bytes()))
        self.host.paths=(self.paths.config,copy);self.held(op,'executor_mapping_ambiguous')
        self.host.paths=(self.paths.config,);self.host._kept.clear();real=admissions.Installed
        def elsewhere(config,token):seat=real(config,token);seat.tasks=set();return seat
        with patch.object(admissions,'Installed',elsewhere):self.held(op,'executor_mapping_missing')

    def test_a_second_board_is_never_mixed_in(self):
        op=self.approved();doc=json.loads(Path(self.paths.config).read_bytes());doc['data_scope']='other'
        other=str(write(Path(self.paths.config).with_name('other.json'),doc));self.host.paths=(self.paths.config,other)
        report=self.host.pass_once();self.assertEqual(report['problems'],{'other.json':'admissions_other_board'})
        self.assertEqual(report['drained'],[(op,'acknowledged')])

    def test_a_lost_answer_is_looked_up_and_never_sent_twice(self):
        op=self.approved();real=DispatcherStore.admit_card_for_task
        def lost(*a,**k):real(*a,**k);raise psycopg2.OperationalError('synthetic')
        with patch.object(DispatcherStore,'admit_card_for_task',lost):self.assertEqual(self.host.pass_once()['drained'],[(op,'unknown')])
        self.assertEqual(self.container_pass()['drained'],[])
        self.assertEqual(self.host.pass_once()['drained'],[(op,'acknowledged')])
        self.assertEqual(self.sql("SELECT count(*)::int AS n FROM guild.mc_delegations"),self.sql('SELECT 1 AS n'))

    def test_a_cancelled_task_stops_its_card_from_the_host(self):
        op=self.approved();self.assertEqual(self.host.pass_once()['drained'],[(op,'acknowledged')])
        moved=self.flow.transition(self.tid,'canceled',reason='synthetic Stop',evidence=[syn.ref('records','stop')])
        self.assertEqual(moved['outcome'],'accepted',moved)
        out=self.host.pass_once();self.assertEqual((out['drained'],out['held']),([],{}))
        out=self.container_pass();self.assertEqual([s for _,s in out['drained']],['acknowledged'],out)   # the fence is the container's
        self.assertNotIn('revoked',out)
        out=self.host.pass_once();self.assertEqual([s for _,s in out['revoked']],['revoked'],out)
        self.assertEqual(self.runtime.pass_once()['state'],'idle')

    def test_an_approved_card_of_a_task_that_moved_on_is_closed_without_a_send(self):
        op=self.approved();moved=self.flow.transition(self.tid,'waiting',waiting=dict(reason='input',who_can_unblock='principal'))
        self.assertEqual(moved['outcome'],'accepted',moved);self.assertEqual(self.container_pass()['drained'],[])
        report=self.host.pass_once();self.assertEqual((report['held'],report['drained']),({},[(op,'fenced')]))
        self.assertEqual(self.sql("SELECT count(*)::int AS n FROM guild.mc_delegations"),self.sql('SELECT 0 AS n'))

    def test_a_card_approved_at_the_moment_of_the_cutover_is_not_lost(self):
        op=self.approved()
        with patch.object(HarnessDispatcher,'admits_elsewhere',lambda _:False):      # read just before the cutover
            self.assertEqual(self.container_pass()['drained'],[(op,'unknown')])
        self.assertEqual(self.host.pass_once()['drained'],[(op,'pending')])           # nothing was admitted
        self.assertEqual(syn.approve_admission(self.svc,op,event='SE-syn-again')['outcome'],'accepted')
        self.assertEqual(self.host.pass_once()['drained'],[(op,'acknowledged')])

    def test_a_host_behind_the_task_service_keeps_the_approval(self):
        op=self.approved();self.beside_another()
        compiled='core.mc_delegation_dispatcher.cards.Catalogue.compile'
        with patch(compiled,side_effect=CardRefused('card_class_unknown')):self.held(op,'card_class_unknown')
        seat=self.host._kept[self.paths.config];known=seat.service.bindings._by_hash
        for gone in ('mc','outbox-drainer'):
            seat.service.bindings._by_hash={k:b for k,b in known.items() if b.seat!=gone}
            self.held(op,'lineage_')
        seat.service.bindings._by_hash=known
        self.assertEqual(self.host.pass_once()['drained'],[(op,'acknowledged')])

    def test_a_card_that_is_itself_wrong_is_refused_where_the_owner_sees_it(self):
        op=self.approved()
        def child(*a):raise HarnessRefused('paid_child_task_refused')
        with patch.object(JournalRootAdmission,'_run',child):self.assertEqual(self.host.pass_once()['drained'],[(op,'refused')])
        self.assertEqual(self.entry(op)['reason'],'paid_child_task_refused')

    def test_an_executor_about_to_expire_is_not_given_a_card(self):
        op=self.approved()
        self.sql("UPDATE guild.mc_runtime_enrollments SET expires_at=clock_timestamp()+interval '9 minutes' WHERE installation=%s",(self.pin.installation,))
        self.held(op,'executor_authority_too_short')                 # the card's step may take ten

    def test_a_card_left_behind_does_not_block_the_seats_next_task(self):
        op=self.approved();self.assertEqual(self.host.pass_once()['drained'],[(op,'acknowledged')])
        self.launches.admissions._mappings={'TK-next':None}          # the seat is enrolled for another task now
        self.assertEqual(self.runtime.pass_once()['state'],'idle')

    def beside_another(self):
        """A usable first installation that runs other tasks, then the reviewer's."""
        doc=json.loads(Path(self.paths.config).read_bytes());folder=Path(self.paths.config).parent
        mappings=[dict(m,task_id='TK-other') for m in self.installed.json('executor_mappings')];path=write(folder/'other-mappings.json',mappings)
        doc['files']['executor_mappings']={'path':str(path),'sha256':hashlib.sha256(path.read_bytes()).hexdigest()}
        self.host.paths=(str(write(folder/'other.json',doc)),self.paths.config)

    def test_the_task_decides_which_installation_admits(self):
        op=self.approved();self.beside_another()
        report=self.host.pass_once();self.assertEqual((report['problems'],report['drained']),({},[(op,'acknowledged')]),report)

    def test_the_process_recovers_from_a_changed_database_credential_by_itself(self):
        op=self.approved();dsn=Path(self.installed.document['database_dsn_file']);good=dsn.read_bytes();write(dsn,b'host=/nonexistent')
        token=write(dsn.with_name('admissions.token'),TOKEN.encode());waits,lines=[],[]
        class Stopped:
            is_set=staticmethod(lambda:len(waits)==4)
            def wait(_,seconds):
                waits.append(seconds)
                if len(waits)==2:write(dsn,good)
                if len(waits)==3:                                    # a second process finds the first one's lock
                    with self.assertRaises(BlockingIOError):admissions.run(Stopped())
        paths=admissions.Admissions.__init__.__kwdefaults__
        with patch.object(admissions,'TOKEN',str(token)),patch.dict(paths,paths=(self.paths.config,)), \
                patch('builtins.print',lambda line,**_:lines.append(line)):admissions.run(Stopped())
        self.assertEqual(waits,[admissions.FAILED_S]*2+[admissions.IDLE_S]*2);self.assertEqual(self.entry(op)['state'],'acknowledged')
        self.assertEqual([json.loads(l)['state'] for l in lines],['pass_failed','pass','pass'])  # a repeated failure is logged once
        self.assertFalse([l for l in lines if TOKEN in l or 'nonexistent' in l])

    def test_a_container_that_cannot_tell_spends_no_approval(self):
        op=self.approved()
        with patch.object(DispatcherStore,'enrolled_installation',side_effect=psycopg2.OperationalError('synthetic')):
            self.assertEqual(self.container_pass()['drained'],[])
        self.assertEqual(self.entry(op)['attempts'],[])

    def test_an_approval_about_to_lapse_is_not_sent(self):
        op=self.approved();self.host.clock=lambda:datetime.now(timezone.utc)+timedelta(minutes=14,seconds=30)
        report=self.host.pass_once();self.assertEqual((report['drained'],report['held']),([],{}));self.assertEqual(self.entry(op)['attempts'],[])

    def test_the_containers_role_can_read_the_marker(self):
        """With the grants the setup tool gives, and the marker's migration applied after the role was made."""
        sys.path.insert(0,str(ROOT/'scripts/operations'))
        import minimoi_1_2_prod_bind as bind
        with self.connect() as c,c.cursor() as cur:
            cur.execute('CREATE ROLE partnership_worker');self.addCleanup(self.drop_role)
            cur.execute('GRANT USAGE ON SCHEMA guild TO partnership_worker')
            for table,rights in bind.WORKER_TABLES.items():
                if table in bind.OPTIONAL_TABLES:continue
                cur.execute(f'GRANT {rights} ON {table} TO partnership_worker')
            cur.execute((ROOT/'core/mc_delegation_dispatcher/sql/005_dispatcher_cutover.sql').read_text())
        def limited():
            conn=self.connect()
            with conn.cursor() as cur:cur.execute('SET ROLE partnership_worker')
            conn.commit();return conn
        self.container.store._connect=limited
        self.assertTrue(self.container.admits_elsewhere())
        self.assertEqual(self.container.store.lookup_task_operation('OB-none-1',attempt=1),{'state':'absent'})

    def drop_role(self):
        with self.connect() as c,c.cursor() as cur:cur.execute('DROP OWNED BY partnership_worker;DROP ROLE partnership_worker')


# Reuse the installed fixture, not its own test cases.
for name in dir(installed.InstalledReviewerTests):
    if name.startswith('test_') and name not in AdmissionTests.__dict__:setattr(AdmissionTests,name,None)
