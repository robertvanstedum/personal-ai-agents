"""Canonical questions and signed owner input; no executable resume bridge."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import replace
import json
import threading
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg2
import requests
import tests.partnership.test_root_admission_postgres as fixture
from tests.partnership.test_root_admission_postgres import DSN, PostgresFixture
from tests.partnership.test_http_api import KEY, Spend, OwnerClient, bearer
from services.partnership_tasks.http_api import create_app, OWNER_HEADER, OWNER_AUDIENCE
from services.partnership_tasks.question_service import QuestionService
from services.partnership_tasks.journal import Refused
from services.partnership_tasks.auth import token_sha256
from services.partnership_tasks import contracts
from services.partnership_tasks.client import TaskClient, TaskServiceUnavailable
from core.minimoi_actions.installation import EpochPin, InstallationAuthority
from core.minimoi_actions.scoped_control import ScopedControls, Command, Target
from core import portal_assertion as PA

class Crash(BaseException): pass

@unittest.skipUnless(DSN,'requires disposable MC_BINDING_TEST_DSN')
class OwnerQuestionTests(PostgresFixture, unittest.TestCase):
    migrations=(*fixture.RootAdmissionTests.migrations,'core/minimoi_actions/sql/007_installation_authority.sql',
                'core/minimoi_actions/sql/010_scoped_controls.sql')
    setUpBase=fixture.RootAdmissionTests.setUp
    def setUp(self):
        self.setUpBase()
        self.pin=EpochPin('question-'+str(uuid4()),'dev',str(uuid4()))
        with self.connect() as conn:
            InstallationAuthority().initialize(conn,self.pin);InstallationAuthority().activate(conn,self.pin)
        self.questions=QuestionService(self.svc,self.connect,pin=self.pin,principal='principal',owner_seat='principal')
        self.app=create_app(self.svc,owner_key=KEY,owner_env='test',owner_subject='owner:1',spend=Spend(),owner_questions=self.questions)
        self.http=OwnerClient(self.app.test_client());self.tid=self.canonical('mc','mc')
        self.qid='Q-'+str(uuid4())

    def canonical(self,lead,suffix,source_token='tok-platform'):
        sid,iid,rid,tid=('SE-q-'+suffix,'IN-q-'+suffix,'RQ-q-'+suffix,'TK-q-'+suffix)
        self.flow.ok(fixture.syn.cmd('source_event.record','source_event',sid,
            dict(source=dict(store='mc-floor' if lead=='mc' else 'cos-history',id='conversation-'+suffix+':turn-1',position=1),
                 content='Synthetic owner intent',correction_of=None)),source_token)
        self.flow.interpret(iid,[sid],'Synthetic result');self.flow.adopt(iid)
        self.flow.request(rid,sid,'Synthetic owner intent',iid=iid);self.flow.promote(rid,tid,lead=lead,holder=lead)
        return tid

    def task(self):return self.svc.get('task',self.tid,'tok-principal')
    def question(self):return self.svc.get('question',self.qid,'tok-principal')
    def open(self,lead='mc',raw=None):
        t=self.task();body=dict(request_id=str(uuid4()),question_id=self.qid,task_id=self.tid,data_scope='personal',
            task_revision=t['revision'],task_fence=t['fence_generation'],text='Which bounded result?',choices=['A','B'])
        raw=raw or json.dumps(body).encode()
        answer=self.questions.command('open','tok-'+lead,raw)
        self.assertEqual(answer.get('answer'),'recorded',answer)
        return raw,answer
    def body(self,action='answer',text='Owner chooses A',answer_id=None):
        t=self.task();q=self.question()
        body=dict(request_id=str(uuid4()),question_id=self.qid,task_id=self.tid,data_scope='personal',
            task_revision=t['revision'],task_fence=t['fence_generation'],question_revision=q['revision'],
            intent_anchor=q['intent_anchor'],prompt_digest=q['prompt_digest'])
        if action=='answer':body.update(text=text,choice=None)
        else:body['answer_id']=answer_id or q['selected_answer_id']
        return body
    def post(self,action,body,token='tok-principal',raw=None):
        return self.http.post('/v1/owner-questions/'+action,data=raw if raw is not None else json.dumps(body),
            headers={**bearer(token),'Content-Type':'application/json'})
    def answer(self,text='Owner chooses A'):
        body=self.body(text=text);r=self.post('answer',body);self.assertEqual(r.status_code,200,r.json)
        return body,r.json

    def test_open_atomic_waiting_outbox_and_exact_replay(self):
        t=self.task();raw,first=self.open();q=self.question();task=self.task()
        self.assertEqual(task['state'],'waiting');self.assertEqual(task['fence_generation'],t['fence_generation']+1)
        self.assertEqual(task['active_question_ref'],self.qid);self.assertEqual(q['parking'],'requested')
        self.assertEqual(q['answer_destination']['store'],'mc-floor')
        for key,op in (('park_operation_id','park_question'),('notice_operation_id','deliver_question')):
            ob=self.svc.get('outbox',q[key],'tok-principal')
            self.assertEqual(ob['operation'],op);self.assertEqual(ob['state'],'pending')
            self.assertEqual(contracts.errors('records','outbox',ob),[])
        second=self.questions.command('open','tok-mc',raw)
        self.assertEqual(second['receipt']['receipt_id'],first['receipt']['receipt_id'])
        self.assertEqual(self.task(),task);self.assertEqual(self.question(),q)

    def test_mc_cos_parity_canonical_destination(self):
        self.open();self.answer()
        self.tid=self.canonical('cos','cos');self.qid='Q-'+str(uuid4())
        self.open('cos');self.answer()
        self.assertEqual(self.question()['answer_destination']['store'],'cos-history')
        self.assertEqual(self.question()['answer_destination']['conversation_id'],'conversation-cos')
        self.assertEqual(self.task()['state'],'waiting')

    def test_answer_select_and_resume_request_never_clear_hold(self):
        self.open();_,first=self.answer();task=self.task()
        r=self.post('resume',self.body('resume'));self.assertEqual(r.status_code,200,r.json)
        self.assertEqual(r.json['state'],'resume_requested');self.assertEqual(self.task(),task)
        q=self.question();self.assertEqual(q['state'],'resume_requested')
        ob=self.svc.get('outbox',r.json['operation_id'],'tok-principal')
        self.assertEqual(ob['packet']['answer_id'],first['answer_id']);self.assertEqual(ob['packet']['question_revision'],q['revision'])
        with self.assertRaisesRegex(Refused,'question_bridge_unavailable'):self.questions.complete_bridge(self.qid,ob['operation_id'])
        self.assertEqual(self.task()['active_question_ref'],self.qid)

    def test_duplicate_answer_exact_receipt_and_counter(self):
        self.open();body,first=self.answer();q=self.question()
        repeat=self.post('answer',body);self.assertEqual(repeat.status_code,200)
        self.assertEqual(repeat.json['receipt']['receipt_id'],first['receipt']['receipt_id'])
        self.assertEqual(self.question(),q);self.assertEqual(q['answer_count'],1)
        self.assertEqual(self.post('answer',body,raw=json.dumps(body,indent=2)).json['error'],'command_id_reused')
        self.assertEqual(self.question(),q)

    def test_conflicting_answers_retained_and_explicit_selection(self):
        self.open();_,first=self.answer('A');_,second=self.answer('B')
        self.assertEqual(second['disposition'],'conflicting');self.assertEqual(self.question()['answer_count'],2)
        self.assertEqual(self.question()['state'],'conflicted')
        self.assertEqual(self.post('resume',self.body('resume')).status_code,422)
        selected=self.post('select-answer',self.body('select',answer_id=second['answer_id']))
        self.assertEqual(selected.status_code,200,selected.json)
        self.assertEqual(self.question()['selected_answer_id'],second['answer_id'])
        self.assertEqual(self.question()['answer_count'],2);self.assertEqual(self.task()['state'],'waiting')
        self.assertEqual(self.svc.get('question_answer',first['answer_id'],'tok-principal')['content']['text'],'A')

    def test_new_duplicate_content_retained_without_selection_change(self):
        self.open();_,first=self.answer('same');_,second=self.answer('same')
        self.assertEqual(second['disposition'],'duplicate_content');self.assertEqual(self.question()['selected_answer_id'],first['answer_id'])
        self.assertEqual(self.question()['answer_count'],2)

    def test_stale_answer_retained_after_actual_reassignment(self):
        self.open();body=self.body();task=self.task()
        self.flow.ok(fixture.syn.cmd('task.assign','task',self.tid,dict(role='holder',seat='worker-a',reason='Handover'),
                                    expected=task['revision']),'tok-principal')
        r=self.post('answer',body);self.assertEqual(r.status_code,200,r.json)
        self.assertEqual(r.json['disposition'],'stale_intent');self.assertIsNone(self.question()['selected_answer_id'])
        self.assertEqual(self.question()['answer_count'],1);self.assertEqual(self.task()['state'],'waiting')

    def test_obsolete_intent_anchor_is_persisted_not_resumed(self):
        self.open();body=self.body();body['intent_anchor']=dict(body['intent_anchor'],intent_revision=999)
        r=self.post('answer',body);self.assertEqual(r.status_code,200,r.json)
        self.assertEqual(r.json['disposition'],'stale_intent')
        self.assertEqual(self.svc.get('question_answer',r.json['answer_id'],'tok-principal')['intent_anchor']['intent_revision'],999)

    def test_generic_transition_and_terminal_reopen_cannot_bypass_hold(self):
        self.open()
        for token in ('tok-mc','tok-principal'):
            r=self.flow.transition(self.tid,'working',token=token,evidence=[fixture.syn.ref('harness','fake-pickup')])
            self.assertEqual(r['code'],'question_hold_active')
        r=self.flow.transition(self.tid,'failed',reason='Known failure',evidence=[fixture.syn.ref('harness','failure')])
        self.assertEqual(r['outcome'],'accepted',r);self.assertEqual(self.question()['state'],'closed')
        task=self.task()
        reopen=self.svc.submit(fixture.syn.cmd('task.reopen','task',self.tid,dict(reason='Retry'),expected=task['revision']),'tok-principal')
        self.assertEqual(reopen['code'],'question_hold_active')
        _,answer=self.answer('late answer');self.assertEqual(answer['disposition'],'closed_question')

    def test_owner_signature_nonce_and_agent_spoof_refused(self):
        self.open();body=self.body();raw=json.dumps(body).encode();path='/v1/owner-questions/answer'
        headers={**bearer('tok-principal'),'Content-Type':'application/json'};c=self.app.test_client()
        self.assertEqual(c.post(path,data=raw,headers=headers).status_code,401)
        self.assertEqual(self.post('answer',body,token='tok-mc').status_code,422)
        headers[OWNER_HEADER]=PA.sign(KEY,audience=OWNER_AUDIENCE,subject='owner:1',method='POST',target=path,body=raw,env='test')
        self.assertEqual(c.post(path,data=raw,headers=headers).status_code,200)
        self.assertEqual(c.post(path,data=raw,headers=headers).status_code,401)
        forged=dict(body,actor='principal');self.assertEqual(self.post('answer',forged).status_code,422)
        self.assertEqual(self.question()['answer_count'],1)

    def test_default_unavailable_and_wrong_scope_closed(self):
        self.open();body=self.body()
        app=create_app(self.svc,owner_key=KEY,owner_env='test',owner_subject='owner:1',spend=Spend())
        c=OwnerClient(app.test_client());r=c.post('/v1/owner-questions/answer',data=json.dumps(body),headers={**bearer('tok-principal'),'Content-Type':'application/json'})
        self.assertEqual(r.status_code,503)
        self.assertEqual(self.post('answer',dict(body,data_scope='shared:build')).status_code,422)
        self.assertEqual(self.question()['answer_count'],0)

    def test_stop_blocks_resume_but_answer_remains_observation(self):
        self.open()
        with self.connect() as conn:ScopedControls().command(conn,self.pin,'principal',Command(str(uuid4()),Target('task',self.tid),'stop',0,'owner','revision'))
        self.answer();r=self.post('resume',self.body('resume'))
        self.assertEqual(r.json['error'],'scoped_control_stopped');self.assertEqual(self.task()['state'],'waiting')

    def test_quarantine_allows_answer_but_not_resume_and_old_pin_refuses(self):
        self.open()
        with self.connect() as conn,conn.cursor() as cur:cur.execute('UPDATE guild.mc_installations SET active=false WHERE installation=%s',(self.pin.installation,))
        body,_=self.answer();self.assertEqual(self.post('resume',self.body('resume')).json['error'],'installation_quarantined')
        with self.connect() as conn:InstallationAuthority().rotate(conn,self.pin,EpochPin(self.pin.installation,'dev',str(uuid4())))
        self.assertEqual(self.post('answer',body).json['error'],'installation_epoch_stale')

    def test_concurrent_same_answer_does_not_drift_count(self):
        self.open();body=self.body();raw=json.dumps(body).encode()
        with ThreadPoolExecutor(2) as pool:results=list(pool.map(lambda _:self.questions.command('answer','tok-principal',raw),range(2)))
        self.assertEqual(len({r['receipt']['receipt_id'] for r in results}),1);self.assertEqual(self.question()['answer_count'],1)

    def test_concurrent_distinct_answers_are_both_retained(self):
        self.open();a=self.body(text='A');b=self.body(text='B')
        with ThreadPoolExecutor(2) as pool:results=list(pool.map(lambda body:self.questions.command('answer','tok-principal',json.dumps(body).encode()),(a,b)))
        self.assertEqual({r['disposition'] for r in results},{'accepted_current','conflicting'})
        self.assertEqual(self.question()['state'],'conflicted');self.assertEqual(self.question()['answer_count'],2)

    def test_db_failure_and_lost_commit_replay(self):
        self.open();body=self.body();original=self.questions.connect
        with patch.object(self.questions,'connect',side_effect=psycopg2.OperationalError('synthetic')):
            self.assertEqual(self.post('answer',body).status_code,503)
        self.assertEqual(self.question()['answer_count'],0)
        class Lost:
            def __init__(inner):inner.conn=original()
            def __getattr__(inner,key):return getattr(inner.conn,key)
            def __enter__(inner):inner.conn.__enter__();return inner
            def __exit__(inner,*args):
                inner.conn.__exit__(*args)
                if args[0] is None:raise psycopg2.OperationalError('synthetic lost acknowledgement')
        with patch.object(self.questions,'connect',Lost):self.assertEqual(self.post('answer',body).status_code,503)
        r=self.post('answer',body);self.assertEqual(r.status_code,200,r.json);self.assertEqual(self.question()['answer_count'],1)

    def test_crash_intent_recovers_question_and_outboxes_once(self):
        task=self.task();raw=json.dumps(dict(request_id=str(uuid4()),question_id=self.qid,task_id=self.tid,data_scope='personal',
            task_revision=task['revision'],task_fence=task['fence_generation'],text='Synthetic?',choices=[])).encode()
        original=self.svc.journal._append
        def crash(row):
            out=original(row)
            if row['t']=='intent' and row['kind']=='task.question_open':raise Crash()
            return out
        with patch.object(self.svc.journal,'_append',crash),self.assertRaises(Crash):self.questions.command('open','tok-mc',raw)
        self.svc.journal._reset_view();result=self.questions.command('open','tok-mc',raw)
        self.assertTrue(result['receipt']['replayed']);self.assertEqual(self.task()['fence_generation'],task['fence_generation']+1)
        self.assertEqual(self.question()['answer_count'],0)
        self.assertEqual(len([p for p in (self.svc.journal.root/'outbox').glob('OB-q*.json')]),2)

    def test_strict_records_and_journal_schema(self):
        self.open();self.answer()
        for kind,key in (('question',self.qid),('question_answer',self.question()['selected_answer_id'])):
            rec=self.svc.get(kind,key,'tok-principal');self.assertEqual(contracts.errors('records',kind,rec),[])
            self.assertTrue(contracts.errors('records',kind,dict(rec,unexpected=True)))
        for row in self.svc.journal.entries():self.assertEqual(contracts.errors('evidence','journal_entry',row),[])

    def test_actor_binding_expiry_after_journal_wait_refuses(self):
        self.open();body=self.body();raw=json.dumps(body).encode();entered=threading.Event();release=threading.Event()
        original=self.questions._task
        def waiting(*args):
            result=original(*args);entered.set();self.assertTrue(release.wait(3));return result
        with patch.object(self.questions,'_task',waiting),ThreadPoolExecutor(1) as pool:
            future=pool.submit(self.questions.command,'answer','tok-principal',raw);self.assertTrue(entered.wait(3))
            key=token_sha256('tok-principal');self.svc.bindings._by_hash[key]=replace(self.svc.bindings._by_hash[key],revoked_at='2026-01-01T00:00:00Z')
            release.set();result=future.result(3)
        self.assertEqual(result['code'],'question_forbidden')
        self.assertEqual(self.svc.journal.view(lambda:self.svc.journal.read('questions/'+self.qid+'.json'))['answer_count'],0)

    def test_untrusted_destination_source_cannot_issue_question(self):
        self.tid=self.canonical('mc','untrusted',source_token='tok-mc')
        t=self.task();raw=json.dumps(dict(request_id=str(uuid4()),question_id=self.qid,task_id=self.tid,data_scope='personal',
            task_revision=t['revision'],task_fence=t['fence_generation'],text='Where?',choices=[])).encode()
        result=self.questions.command('open','tok-mc',raw)
        self.assertEqual(result['code'],'question_destination_unavailable');self.assertIsNone(self.question())

    def test_client_signed_lost_response_replay(self):
        self.open();body=self.body();outer=self
        class Response:
            def __init__(self,r):self.status_code=r.status_code;self.r=r
            def json(self):return self.r.json
        class Session:
            trust_env=True;lose=True
            def request(self,method,url,**kw):
                r=outer.app.test_client().post('/v1/owner-questions/answer',data=kw['data'],headers=kw['headers'])
                if self.lose:self.lose=False;raise requests.ConnectionError('synthetic lost answer')
                return Response(r)
        def signer(method,path,raw):return {OWNER_HEADER:PA.sign(KEY,audience=OWNER_AUDIENCE,subject='owner:1',method=method,target=path,body=raw,env='test')}
        client=TaskClient('http://synthetic.invalid','tok-principal',session=Session(),signer=signer)
        with self.assertRaises(TaskServiceUnavailable):client.owner_question('answer',body)
        self.assertEqual(client.owner_question('answer',body)['disposition'],'accepted_current')
        self.assertEqual(self.question()['answer_count'],1)
