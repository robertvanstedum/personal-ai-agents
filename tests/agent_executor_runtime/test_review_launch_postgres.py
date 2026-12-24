"""One edition's independent review, through the whole installed path.

Real: PostgreSQL, task journal, owner approval, drainer, dispatcher, host
runner, launch authority with its retained closure, operator, registry, packet
and verdict. Synthetic: the container engine (its "reviewer" answers from the
brief alone), host bind mounts and cgroups, enrollment evidence. No provider.
"""
from dataclasses import asdict,replace
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import time
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import pytest

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'tests/minimoi_actions'),str(ROOT/'tests/mc_delegation_dispatcher')]
import test_executor_admission_postgres as base
import test_executor_directory_postgres as linked
import test_cards_postgres as cards_fixture
from tests.partnership import synth as syn
from tests.agent_executor_linux.test_build_registry import deadline,make_repo,owner_seam,unseal
from tests.agent_executor_linux.test_registry import synthetic_mount
from tests.agent_executor_linux.test_review_registry import Binds,edition,reviewer_seat
from tests.agent_executor_operator.test_operator import Clock,Engine,busy,monitor
from tests.mc_delegation_runner.test_host_runtime import host_doc
from core.agent_publisher.contracts import Publication
from core.agent_publisher.retained import Retained
from core.mc_delegation_dispatcher.store import Authority,DispatcherStore
from core.mc_delegation_runner import cli,commands,container_backend as contracts,host as host_module
from core.mc_delegation_runner.dispatcher_adapter import StoreDispatcherV2
from core.minimoi_actions.agent_directory import Card
from core.minimoi_actions.context import ActionContractError
from services.agent_coordinator.installed_admission import Requirement
from services.agent_executor_linux import build_workspace as bw,registry as r
from services.agent_executor_operator.core import Operator
from services.agent_executor_operator.store import Store
from services.agent_executor_runtime.authority import LaunchAuthority
from services.agent_executor_runtime.closure import RuntimeClosure
from services.agent_executor_runtime.configuration import TRANSPORT
from services.agent_publisher_runtime.review_launch import ReviewLaunches
from services.agent_publisher_runtime.review_packet import SCHEMA

REPO='personal-ai-agents'
CAPS=[f'repo:{REPO}','scope:research','actor:claude-code',contracts.REVIEW_CAPABILITY]


class ReviewerEngine(Engine):
    """The synthetic CLI knows nothing but its brief, as the real reviewer does."""
    answer=staticmethod(lambda binding:dict(schema=SCHEMA,artifact_sha256=binding['artifact_sha256'],
        result_revision=binding['result_revision'],verdict='rejected',blocking_findings=['no test for the new file']))
    exit_code=0

    def start(self,cid,brief):
        super().start(cid,brief)
        if brief is None:return
        binding=json.loads(re.search(r'## Binding\n```json\n(.*?)\n```',brief,re.S)[1])
        text='Read the change.\n```minimoi-review-verdict\n'+json.dumps(self.answer(binding))+'\n```'
        out=json.dumps(dict(type='result',subtype='success',is_error=False,result=text))
        self.change(cid,lambda row:row.update(stdout=out,stopped=True,exit_code=self.exit_code,descendants_empty=True,complete=True))


class ReviewLaunchTests(linked.DirectoryExecutorTests):
    host_id,operator_id='host-a','fixture-operator'

    def setUp(self):
        self.mp=pytest.MonkeyPatch();self.addCleanup(self.mp.undo)
        owner_seam(self.mp,{});self.binds=Binds()
        proof=synthetic_mount(self.mp).proof
        def mounted(_,tree,deadline):
            r.need(str(tree) in self.binds.points);return proof(tree,deadline)
        self.mp.setattr(r.ReadOnlyCheckoutMount,'proof',mounted)
        self.mp.setattr(r,'WORKER_UID',os.geteuid()) # TEST ONLY; production fixed non-root 65531.
        import tempfile
        self.work=Path(tempfile.mkdtemp(prefix='review-e2e-')).resolve()
        self.addCleanup(lambda:(unseal(self.work),shutil.rmtree(self.work)))
        self.source=make_repo(self.work);self.registry,repo,self.base_commit,_=self.source;r.initialize(self.registry)
        self.register_workers()
        self.profile,_,_=reviewer_seat(self.work,self.registry,self.mp,REPO,operator_id='fixture-operator')
        p=self.profile

        def requirement(proposal,mode,*_):
            return Requirement(proposal,mode,p.profile_id,p.cli_image[7:],p.code_digest[7:],p.config_digest[7:])
        def card(*args,**kwargs):return replace(Card(*args,**kwargs),transport_ref=TRANSPORT)
        promote=syn.Flow.promoted_task
        def held_by_reviewer(flow,n='0001',lead='mc'):
            with patch.object(flow,'promote',side_effect=lambda rid,tid,lead,holder:
                    syn.Flow.promote(flow,rid,tid,lead=lead,holder='claude-code')):return promote(flow,n,lead)
        with patch.object(base,'Requirement',side_effect=requirement),patch.object(linked,'Card',side_effect=card), \
                patch.object(syn.Flow,'promoted_task',held_by_reviewer):
            super().setUp()                                         # self.tid: the review's own root task
        self.assertEqual(self.seat,'claude-code')
        self.enroll_seat()
        self.publish_side(repo)
        self.executor_side()

    def register_workers(self):
        for seat in ('author','reviewer'):r.register_worker(self.registry,seat,identity_ref=seat+'-account')
        self.ownership=self.work/'ownership'

    def enroll_seat(self):self.issue()

    def authority_values(self):
        doc=json.loads(json.dumps(cards_fixture.TEST_VALUES));doc['launch_closure']='verified' # SYNTHETIC FIXTURE ONLY
        doc['routes']['claude-code.subscription']=dict(unit='minutes',actors=['claude-code'],per_day=30,per_item=5,supervised_only=False)
        return doc

    def host_file(self,doc):
        values=self.work/'authority.json';values.write_text(json.dumps(doc))
        host=self.work/'host.yaml';host.write_text(json.dumps(host_doc(self.work,self.work/'repo',host_id='host-a',
            principal='principal',roles=['worker'],capabilities=CAPS,effect_sink=None)))
        return host

    def publish_side(self,repo):
        sha=bw.capture_base(self.registry,repo,self.base_commit,repository_id=REPO,deadline=deadline())
        operation=str(uuid4());raw,result=edition(self.registry,sha,operation=operation)
        snapshots=self.work/'snapshots';snapshots.mkdir(mode=0o700)
        _,_,kept_base=bw.registered_base(self.registry,sha,deadline=deadline())
        shutil.copytree(kept_base/'snapshot',snapshots/sha)
        # The published task: written by codex, led by mc, verified by the reviewer seat.
        f=self.flow;f.source('SE-syn-pub','Publish the change.');f.interpret('IN-syn-pub',['SE-syn-pub'],'A published change.')
        f.adopt('IN-syn-pub');f.request('RQ-syn-pub','SE-syn-pub','Publish.',iid='IN-syn-pub')
        f.promote('RQ-syn-pub','TK-syn-pub',lead='mc',holder='codex')
        f.ok(syn.cmd('task.assign','task','TK-syn-pub',dict(role='verifier',seat=self.seat,reason='Independent review.'),
                     expected=f.rev('task','TK-syn-pub')),'tok-mc')
        moved=f.transition('TK-syn-pub','working',token='tok-codex',evidence=[syn.ref('records','started')]);self.assertEqual(moved['outcome'],'accepted',moved)
        task=self.svc.get('task','TK-syn-pub','tok-principal');self.control=f"{task['revision']}:{task['fence_generation']}"
        self.pub=Publication(operation_id=operation,principal_id='principal',environment='dev',installation_id=self.pin.installation,
            restore_epoch=self.pin.epoch,task_id='TK-syn-pub',control_version=self.control,
            artifact_sha256=hashlib.sha256(raw).hexdigest(),base_revision=self.base_commit,result_revision=result,
            target='github-test',target_version='absent',quality_ref=str(uuid4()),required_checks=('unit',))
        kept=Retained(self.work/'kept');kept.put(raw)
        self.config=dict(registry_root=str(self.registry),ownership_directory=str(self.ownership),base_snapshots=str(snapshots),
            profile_digest=self.profile.digest,author_worker_ref='author',repository_id=REPO,limits=asdict(bw.limits()),
            minutes=5,cost_cap_usd=1,step_deadline_s=600)
        self.reviews=ReviewLaunches(self.config,data_scope='personal',kept=kept,service=self.svc,connect=self.connect,
                                    binds=self.binds)
        self.lead=SimpleNamespace(submit=lambda command:self.svc.submit(command,'tok-mc'))
        self.recorded=[]
        self.session=SimpleNamespace(_review_launched=lambda **kw:self.recorded.append(kw) or 'recorded')

    def executor_side(self):
        doc=self.authority_values();authority=Authority.parse(doc)
        self.store=DispatcherStore.enrolled(self.connect,scope_adapter=self.executor.scope,principal='principal',environment='dev',
            authority=authority,grants=cards_fixture.GRANTS)
        self.scope=self.executor.scope;self.port.store=self.store;self.scope.activate(self.connect)
        with self.connect() as c:self.directory.activate_cutover(c,self.pin,legacy_drained=True)
        self.addCleanup(self.drop_cutover)
        clock=Clock(str(uuid4()));store=Store(self.ownership);self.engine=ReviewerEngine(self.work/'engine.sqlite')
        ctx=multiprocessing.get_context('spawn');stop=ctx.Event()
        watchdog=ctx.Process(target=monitor,args=(str(store.root),self.engine.path,self.profile,clock.boot_id,stop,self.operator_id));watchdog.start()
        self.stop_watchdog=lambda:(stop.set(),watchdog.join(5),watchdog.kill());self.addCleanup(self.stop_watchdog)
        end=time.monotonic()+10
        while store.heartbeat() is None and time.monotonic()<end:time.sleep(.02)
        self.runtime=self.compose(doc,authority,store,clock)
        self.runtime.cfg.max_output_bytes=self.launches.output_limit_bytes;self.runtime.cfg.tick_s=.05
        self.addCleanup(self.runtime.stop_contact);self.assertTrue(self.runtime.contact())

    def compose(self,doc,authority,store,clock):
        closure=RuntimeClosure(str(self.registry),self.profile,self.host_id,self.operator_id)
        self.launches=LaunchAuthority(store=self.store,admissions=self.executor,profile=self.profile,ownership=store,
            closure=closure,clock=clock,host_id=self.host_id,output_limit_bytes=65536,clock_bound_s=.1)
        operator=Operator(contracts=contracts,store=store,engine=self.engine,profiles=(self.profile,),
            qualification=self.launches.qualified,clock=clock,operator_id=self.operator_id)
        self.backend=contracts.Backend(operator,self.operator_id,self.profile.digest,self.profile.profile_id)
        host=self.host_file(doc)
        self.mp.setenv('HOME',str(self.work/'home'))
        return cli.runtime_for(host_module.load(host),authority,StoreDispatcherV2(self.store),digest='sha256:'+'0'*64,
            subscription_research=True,container_backend=self.backend,container_authority=self.launches)

    def drop_cutover(self):
        # Privileged disposable fixture cleanup only, never a product rollback.
        with self.connect() as c,c.cursor() as cur:
            cur.execute('ALTER TABLE guild.mc_agent_directory_cutovers DISABLE TRIGGER USER')
            cur.execute('DELETE FROM guild.mc_agent_directory_cutovers WHERE installation=%s',(self.pin.installation,))
            cur.execute('ALTER TABLE guild.mc_agent_directory_cutovers ENABLE TRIGGER USER')

    def ask(self):return self.reviews.request(self.pub,self.tid,self.lead)
    def record(self,**changes):return self.reviews.record(self.session,replace(self.pub,**changes),self.tid)

    def admitted(self):
        asked=self.ask();op=asked['operation_id']
        self.assertEqual(syn.approve_admission(self.svc,op)['outcome'],'accepted')
        self.assertEqual(self.send(op),'acknowledged')
        return asked

    def reviewed(self):
        asked=self.admitted();out=self.runtime.pass_once()
        self.assertEqual(out['state'],'completed',out)
        return asked

    def refused(self,code,**changes):
        with self.assertRaisesRegex(ActionContractError,code):self.record(**changes)
        self.assertEqual(self.recorded,[])

    def test_edition_is_reviewed_by_its_own_seat_and_the_verdict_recorded(self):
        asked=self.ask();self.assertEqual(asked['state'],'pending')
        self.assertEqual(self.ask(),asked)                       # a repeat finds the same card
        self.assertEqual(self.runtime.pass_once()['state'],'idle')  # nothing runs before the owner approves
        self.refused('review_item_missing')
        self.assertEqual(syn.approve_admission(self.svc,asked['operation_id'])['outcome'],'accepted')
        self.assertEqual(self.send(asked['operation_id']),'acknowledged')
        self.refused('review_item_unfinished')
        out=self.runtime.pass_once();self.assertEqual(out['state'],'completed',out)
        spec=next(x['spec'] for x in self.engine.all() if x['spec']['role']=='tools')
        self.assertEqual(spec['labels']['commit'],self.pub.result_revision)
        self.assertEqual(self.record(),'recorded')
        (call,)=self.recorded
        self.assertEqual((call['verdict'],call['blocking_findings']),('rejected',('no test for the new file',)))
        # Reviewing never touched the published task: the candidate is still the approved one.
        task=self.svc.get('task','TK-syn-pub','tok-principal')
        self.assertEqual(f"{task['revision']}:{task['fence_generation']}",self.control)
        self.assertEqual(self.ask()['operation_id'],asked['operation_id'])  # no second review for the edition

    def test_verdict_about_another_edition_is_refused(self):
        self.engine.answer=lambda binding:dict(ReviewerEngine.answer(binding),result_revision=self.base_commit)
        self.reviewed();self.refused('review_other_edition')

    def test_failed_reviewer_gives_no_verdict(self):
        self.engine.exit_code=1
        self.admitted();out=self.runtime.pass_once();self.assertEqual(out['state'],'failed',out)
        self.refused('review_item_unfinished')

    def held_from(self,target,name,when=lambda *_:True):
        """The ownership store is held for a moment, as a slow disk holds it, from the matching call of `name` on."""
        real=getattr(target,name);holds=[]
        def call(*args):
            if when(*args):holds.append(busy(self.ownership/'ownership.sqlite',.8));holds[-1].__enter__()
            return real(*args)
        self.mp.setattr(target,name,call)
        self.addCleanup(lambda:[h.__exit__(None,None,None) for h in holds]);return holds

    def test_busy_store_as_the_launch_begins_leaves_a_failed_review_failed(self):
        self.engine.exit_code=1;holds=self.held_from(self.backend.operator,'launch')
        self.admitted();out=self.runtime.pass_once();self.assertEqual(out['state'],'failed',out);self.assertEqual(len(holds),1)

    def test_busy_store_as_the_containers_are_made_leaves_a_finished_review_completed(self):
        holds=self.held_from(self.engine,'create',lambda plan:plan['role']=='cli')
        self.reviewed();self.assertEqual(len(holds),1);self.assertEqual(self.record(),'recorded')

    def test_busy_store_does_not_withdraw_the_launch_authority(self):
        self.admitted()
        self.store.heartbeat('host-a:runner','online',CAPS,protocol=2,facts=cards_fixture.facts('host-a',roles=['worker']))
        intent=self.intent(self.store.claim('host-a:runner',CAPS,protocol=2))
        with busy(self.ownership/'ownership.sqlite',.5,'EXCLUSIVE'):self.launches.permit(intent)

    def test_changed_board_rows_are_refused(self):
        self.reviewed()
        for change,undo,code in (
                ("brief=brief||' x'","brief=left(brief,-2)",'review_item_changed'),
                ("ref='"+'f'*40+"'","ref='"+self.pub.result_revision+"'",'review_item_changed'),
                ("cancel_requested=true","cancel_requested=false",'review_item_unfinished'),
                ("generation=generation+1","generation=generation-1",'review_launch_missing')):
            with self.subTest(change):
                self.sql('UPDATE guild.mc_delegations SET '+change);self.refused(code)
                self.sql('UPDATE guild.mc_delegations SET '+undo)
        self.assertEqual(self.record(),'recorded')

    def test_retained_launch_must_agree_with_the_board(self):
        self.reviewed();path=self.ownership/'ownership.sqlite'
        self.stop_watchdog()                                     # it would finish the record whose ending is taken away below
        def rewrite(change):
            with sqlite3.connect(path) as c:
                (key,body),=c.execute('SELECT id,body FROM allocations').fetchall();doc=json.loads(body);change(doc)
                c.execute('UPDATE allocations SET body=? WHERE id=?',(json.dumps(doc),key));return body
        for change,code in ((lambda d:d.update(terminal=None),'review_launch_incomplete'),
                            (lambda d:d.update(stop=True),'review_launch_incomplete'),
                            (lambda d:d['intent'].update(cap_ms=1),'review_launch_incomplete'),
                            (lambda d:d['terminal'].update(stdout=''),'review_launch_failed'),
                            (lambda d:d['intent'].update(generation=9),'review_launch_missing')):
            with self.subTest(code):
                before=rewrite(change);self.refused(code);rewrite(lambda d:(d.clear(),d.update(json.loads(before))))
        self.assertEqual(self.record(),'recorded')

    def test_author_on_the_reviewers_account_is_refused(self):
        self.reviewed()
        r.register_worker(self.registry,'twin',identity_ref='reviewer-account')
        for seat in ('twin','reviewer'):
            self.reviews.config['author_worker_ref']=seat;self.refused('review_same_seat')

    def test_review_task_must_belong_to_the_verifier_and_stay_apart(self):
        for task in ('TK-syn-pub','TK-syn-none'):
            with self.assertRaisesRegex(ActionContractError,'review_task'):self.reviews.request(self.pub,task,self.lead)
        self.flow.ok(syn.cmd('task.assign','task',self.tid,dict(role='holder',seat='codex',reason='Wrong hands.'),
                             expected=self.flow.rev('task',self.tid)),'tok-mc')
        with self.assertRaisesRegex(ActionContractError,'review_task'):self.ask()
        self.assertEqual(self.binds.calls,0)                     # refused before anything is installed

    def test_changed_published_task_stops_request_and_record(self):
        self.reviewed()
        self.flow.ok(syn.cmd('task.assign','task','TK-syn-pub',dict(role='holder',seat='mc',reason='Handover.'),
                             expected=self.flow.rev('task','TK-syn-pub')),'tok-mc')
        self.refused('task_fenced')
        with self.assertRaisesRegex(ActionContractError,'task_fenced'):self.ask()

    def test_review_card_runs_on_the_reviewer_seat_only(self):
        caps=[c for c in CAPS if c!=contracts.REVIEW_CAPABILITY]
        self.admitted()
        facts=cards_fixture.facts('host-a',roles=['worker'])
        self.store.heartbeat('host-a:runner','online',caps,protocol=2,facts=facts)
        self.assertIsNone(self.store.claim('host-a:runner',caps,protocol=2))    # without the seat: never offered
        # The launch authority holds the same line by itself, in both directions.
        claim=self.store.claim('host-a:runner',CAPS,protocol=2);intent=self.intent(claim)
        self.launches.check(intent,renew=False)
        research=replace(self.profile,profile_id=contracts.PROFILE,commit=self.pub.result_revision,checkout_ref='checkout')
        with patch.object(self.launches,'profile',research),self.assertRaisesRegex(ValueError,'runtime_review_seat_mismatch'):
            with self.store._tx() as cur:self.launches._item(cur,intent)

    def intent(self,claim):
        env=claim['envelope'];p=self.profile
        return contracts.LaunchIntent(str(uuid4()),env['request_id'],env['generation'],'principal','dev',p.profile_id,p.digest,
            env['repository'],env['ref'],commands.PREAMBLE+env['brief'],env['deadline'],60000,65536)

    def test_ordinary_research_is_never_given_to_the_reviewer(self):
        card=dict(schema='minimoi.card.v1',card_id='C-root-1',repository=REPO,ref=self.pub.result_revision,
            workers=dict(reviewer=dict(actor='claude-code',route='claude-code.subscription',amount=1,cost_cap_usd=1)),
            briefs=dict(review='Ordinary research.'),attempts=1,step_deadline_s=600,**{'class':'review','class_version':1})
        self.request(doc=card);self.assertEqual(self.send(),'acknowledged')
        self.assertEqual(self.runtime.pass_once()['state'],'idle')
        self.reviewed()                                          # nor does it hold up the review behind it
        caps=[c for c in CAPS if c!=contracts.REVIEW_CAPABILITY]
        claim=self.store.claim('host-a:runner',caps,protocol=2)
        with self.assertRaisesRegex(ValueError,'runtime_review_seat_mismatch'):self.launches.check(self.intent(claim),renew=False)

    def unready(self,break_it):
        self.admitted();break_it();out=self.runtime.pass_once()
        self.assertEqual((out['state'],out.get('code')),('refused','container_authority_refused'),out)
        # Nothing was allocated, so the seat is free for the next review.
        with sqlite3.connect(self.ownership/'ownership.sqlite') as c:
            self.assertEqual(c.execute('SELECT count(*) FROM allocations').fetchone(),(0,))
        self.assertEqual(self.engine.all(),[]);self.refused('review_item_unfinished')

    def test_edition_without_its_mount_is_refused_before_anything_is_allocated(self):
        self.unready(self.binds.points.clear)

    def test_edition_never_installed_is_refused_before_anything_is_allocated(self):
        self.unready(lambda:[p.unlink() for p in (self.registry/'editions').iterdir()])


# Reuse actual fixture construction, not its unrelated inherited test cases.
for name in dir(linked.DirectoryExecutorTests):
    if name.startswith('test_') and name not in ReviewLaunchTests.__dict__:
        setattr(ReviewLaunchTests,name,None)
