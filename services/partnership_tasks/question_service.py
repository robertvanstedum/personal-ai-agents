"""Canonical questions and owner input. Never dispatches or releases a worker.

A task-service holder/lead may request input; actual execution/parking identity
and containment are resolved by the separately owned question bridge. All owner
HTTP calls require the existing signed assertion at ingress. No answer is a grant.
"""
from contextlib import contextmanager
from copy import deepcopy
import hashlib
import json
import re
from uuid import UUID

import psycopg2
from core.canonical_json import digest
from core.minimoi_actions.context import ActionContractError
from core.minimoi_actions.installation import EpochPin, InstallationAuthority
from core.minimoi_actions.scoped_control import ScopedControls, ExecutionScope, transaction
from services.partnership_tasks import contracts
from services.partnership_tasks.journal import Refused
from services.partnership_tasks.service import TaskService, _Planner, path_of, SCHEMAS, TERMINAL_TASK

KINDS = frozenset('task.question_' + x for x in ('open', 'answer', 'select', 'resume', 'ack', 'consume'))
MAX_BYTES = 32768


def need(ok, code='question_invalid'):
    if not ok: raise Refused(code)


def uuid(value):
    try: return type(value) is str and str(UUID(value)) == value
    except (ValueError, AttributeError, TypeError): return False


def strict(raw):
    def pairs(items):
        out = {}
        for key,value in items:
            need(key not in out); out[key] = value
        return out
    need(type(raw) is bytes and 0 < len(raw) <= MAX_BYTES)
    try: return json.loads(raw, object_pairs_hook=pairs, parse_constant=lambda _:need(False))
    except (ValueError, UnicodeError, RecursionError): raise Refused('question_invalid') from None


def anchor(journal, task):
    req = journal.read(path_of('request', task['request_ref']))
    interpretation = journal.read(path_of('interpretation', task['interpretation_ref']))
    need(req is not None and interpretation is not None
         and req['environment'] == task['environment'] == interpretation['environment']
         and req['data_scope'] == task['data_scope'] == interpretation['data_scope'], 'question_scope')
    return dict(request_id=req['request_id'], intent_revision=req['intent']['revision'],
                request_fence=req['fence_generation'], interpretation_id=task['interpretation_ref'],
                interpretation_digest=digest(interpretation))


def assignment_digest(chain):
    return digest([dict(task_id=t['task_id'], parent_ref=t['parent_ref'], assignments=t['assignments']) for t in chain])


def pending_resume(journal, task):
    """Canonical default-deny barrier, including ancestors; no activation exception.

    Dispatcher owns the separately typed exact-continuation exception. Generic
    task-service commands can never infer it from submitted state or an ACK.
    """
    need(type(task) is dict,'question_ancestry_invalid')
    scope=(task.get('environment'),task.get('data_scope'))
    expected=task.get('task_id');seen=set();blocked=False
    while True:
        # Task records have no principal field. Their closed schema rejects an
        # invented principal/principal_id; callers retain actual binding scope.
        need(type(task) is dict and not contracts.errors('records','task',task),
             'question_ancestry_invalid')
        tid=task['task_id']
        need(tid==expected and tid not in seen and len(seen)<65
             and (task['environment'],task['data_scope'])==scope,'question_ancestry_invalid')
        seen.add(tid)
        blocked=blocked or task.get('pending_question_resume') is not None
        parent=task['parent_ref']
        if parent is None:return blocked
        need(type(parent) is str and re.fullmatch('[A-Za-z0-9_-]+',parent),
             'question_ancestry_invalid')
        expected=parent
        task=journal.read(path_of('task',parent))


def protect(planner, writes):
    """Every task writer shares this guard, including generic reopen/transition.

    Terminal facts remain recordable; unresolved question pointer is retained so
    a fail/cancel + generic reopen sequence cannot bypass owner input.
    """
    from services.partnership_tasks.question_ack import AckPlanner, ConsumePlanner
    if type(planner) in (AckPlanner, ConsumePlanner):
        planner.verify_writes(writes)
        return writes
    out = []; extra = []
    for path, rec in writes:
        if rec.get('schema') == SCHEMAS['task']:
            previous = planner.svc.journal.read(path)
            if ((previous and pending_resume(planner.svc.journal,previous))
                    or (not previous and pending_resume(planner.svc.journal,rec))):
                need(previous is not None,'question_resume_pending')
                need(rec.get('pending_question_resume')==previous.get('pending_question_resume'),'question_resume_pending')
                factual=planner.cmd['kind'] in ('task.submit_artifacts','task.record_review')
                terminal=rec['state'] in TERMINAL_TASK and rec['state']!='completed'
                need(factual or terminal,'question_resume_pending')
                if factual:
                    for key in ('state','parent_ref','assignments','lead','holder','interpretation_ref','request_ref',
                                'fence_generation','execution_refs','active_question_ref'):
                        need(rec.get(key)==previous.get(key),'question_resume_pending')
            qid = previous.get('active_question_ref') if previous else None
            if qid:
                need(rec.get('active_question_ref') == qid, 'question_hold_active')
                need(rec['state'] not in ('submitted', 'working', 'completed'), 'question_hold_active')
                if rec['state'] in TERMINAL_TASK:
                    q = planner.svc.journal.read(path_of('question', qid))
                    need(q is not None and q['task_id'] == rec['task_id'], 'question_hold_invalid')
                    if q['state'] != 'closed':
                        closed = planner.stamp(dict(q, state='closed'), q)
                        extra.append((path_of('question', qid), planner.checked('question', closed)))
        if rec.get('schema')==SCHEMAS['outbox'] and rec.get('operation')=='admit_bundle':
            previous=planner.svc.journal.read(path)
            creates_authority=(previous is None or planner.cmd['kind']=='outbox.approve'
                               or (planner.cmd['kind']=='outbox.observe' and planner.p.get('observation')=='attempted'))
            if creates_authority:
                task=planner.svc.journal.read(path_of('task',rec['task_id']))
                need(task is not None and not pending_resume(planner.svc.journal,task),'question_resume_pending')
        out.append((path,rec))
    return out + extra


class QuestionService:
    def __init__(self, service, connect, *, pin, principal, owner_seat, ack_bridge=None, ack_writer=None):
        need(type(service) is TaskService and type(pin) is EpochPin and callable(connect))
        need(service.environment == pin.environment and type(principal) is str and bool(principal))
        need(type(owner_seat) is str and bool(owner_seat))
        self.service, self.connect, self.pin = service, connect, pin
        self.principal, self.owner_seat = principal, owner_seat
        self._ack_bridge,self._ack_writer=ack_bridge,ack_writer

    def _binding(self, token, scope, owner):
        b = self.service.bindings.resolve(token, self.service._clock())
        need(b is not None and (b.principal,b.environment) == (self.principal,self.pin.environment)
             and scope in b.scopes and scope in b.read_scopes, 'question_forbidden')
        need(sum(v.binding_id == b.binding_id for v in self.service.bindings._by_hash.values()) == 1, 'question_forbidden')
        if owner: need(b.is_owner and b.seat == self.owner_seat, 'question_forbidden')
        else: need(b.origin in ('agent','platform') and 'task.question_open' in b.operations, 'question_forbidden')
        return b

    def _task(self, tid, scope):
        chain = []; seen = set()
        while tid:
            need(type(tid) is str and re.fullmatch('[A-Za-z0-9_-]+',tid) and tid not in seen and len(seen)<65, 'question_scope')
            t = self.service.journal.read(path_of('task',tid))
            need(t is not None and t['environment'] == self.pin.environment and t['data_scope'] == scope, 'question_scope')
            seen.add(tid); chain.append(t); tid=t['parent_ref']
        need(bool(chain), 'question_scope')
        return chain

    @staticmethod
    def _seat(task, role):
        rows=[a for a in task['assignments'] if a['role']==role and a['to_revision'] is None]
        need(len(rows)==1 and rows[0]['seat']==task[role], 'question_assignment_changed')
        return rows[0]['seat']

    def _current(self, q, chain):
        t=chain[0]
        return (t.get('active_question_ref')==q['question_id'] and t['state']=='waiting'
                and t['fence_generation']==q['waiting_anchor']['fence']
                and anchor(self.service.journal,t)==q['intent_anchor']
                and assignment_digest(chain)==q['assignment_digest'])

    def _controls(self, conn, chain):
        t=chain[0]; lead=chain[1] if len(chain)>1 else t
        need(all((x.get('waiting') or {}).get('reason')!='lead_unavailable' for x in chain), 'question_task_held')
        for seat in {self._seat(t,'holder'),self._seat(lead,'lead')}:
            ScopedControls().check(conn,self.pin,ExecutionScope(self.principal,t['task_id'],seat,tuple(x['task_id'] for x in chain[1:])))

    def _destination(self, p, task):
        req=p.load('request',task['request_ref']); source=p.load('source_event',req['source_event_id'])
        ref=source['source']; parts=ref['id'].split(':')
        need(task['data_scope']=='personal' and source['provenance']['origin']=='platform'
             and ref['store'] in ('mc-floor','cos-history') and len(parts)==2 and all(parts), 'question_destination_unavailable')
        return dict(store=ref['store'],conversation_id=parts[0],source_turn_id=parts[1],
                    source_event_id=source['source_event_id'],source_ref=deepcopy(ref))

    def _outbox(self,p,q,action,request_id=None,answer=None):
        prefix={'park':'OB-qpark-','resume':'OB-qresume-','notice':'OB-qnotice-'}[action]
        op=prefix+digest([q['question_id'],action,request_id])[7:47]
        packet=dict(schema='minimoi.question_bridge/1',action=action,question_id=q['question_id'],task_id=q['task_id'],
            principal=self.principal,environment=self.pin.environment,data_scope=q['data_scope'],installation=self.pin.installation,
            restore_epoch=self.pin.epoch,prompt_digest=q['prompt_digest'],intent_anchor=q['intent_anchor'],
            waiting_anchor=q['waiting_anchor'],answer_id=None if answer is None else answer['answer_id'],
            answer_digest=None if answer is None else digest(answer),question_revision=q['revision'],resume_request_id=request_id)
        if action=='notice': packet.update(destination=q['answer_destination'],text=q['text'],choices=q['choices'])
        dg=digest(packet)
        row=dict(schema=SCHEMAS['outbox'],operation_id=op,task_id=q['task_id'],
            destination='owner_question_delivery' if action=='notice' else 'question_bridge',
            operation={'park':'park_question','resume':'resume_question','notice':'deliver_question'}[action],
            bundle_digest=dg,bundle_ref=dict(store='task_service',id=q['question_id'],edition=str(q['revision']),digest=dg),
            fence_generation=q['waiting_anchor']['fence'],interpretation_ref=q['intent_anchor']['interpretation_id'],
            state='pending',attempts=[],destination_receipt=None,reason='owner_input',packet=packet)
        need(self.service.journal.read(path_of('outbox',op)) is None,'question_operation_conflict')
        return p.checked('outbox',p.stamp(row,None))

    def ack_writer(self, conn, operation):
        from services.partnership_tasks.question_ack import writer_context
        return writer_context(self,conn,operation)

    def validate_ack_writer(self, operation):
        from services.partnership_tasks.question_ack import validate_writer
        return validate_writer(self,operation)

    def complete_bridge(self, question_id, operation_id):
        from services.partnership_tasks.question_ack import complete
        return complete(self,question_id,operation_id)

    def complete_consumption(self, question_id, operation_id):
        """After the activated continuation was handed out: clear its resume barrier."""
        from services.partnership_tasks.question_ack import consume
        return consume(self,question_id,operation_id)

    def command(self, action, token, raw):
        need(action in ('open','answer','select','resume'))
        body=strict(raw)
        need(not contracts.errors('command','owner_question.'+action,body))
        b=self._binding(token,body['data_scope'],action!='open')
        cid='cmd-question-'+body['request_id']
        cmd=dict(schema='minimoi.partnership.command/1',command_id=cid,kind='task.question_'+action,
            target=dict(type='task',id=body['task_id']),expected_revision=body['task_revision'],
            payload=dict(body,request_sha256=hashlib.sha256(raw).hexdigest()),environment=self.pin.environment,
            data_scope=body['data_scope'],basis_ref=None,causal_parent=None,session_id=None,
            runtime=dict(kind='human' if action!='open' else 'deterministic',build='question_service/1'),event_at=None)
        cmd['payload_digest']=digest(cmd['payload'])
        need(not contracts.errors('command','command',cmd))
        cdigest=digest(dict(command=cmd,seat=b.seat,binding=b.binding_id))
        answer_disposition=[None]
        @contextmanager
        def admission(seen):
            need(self._binding(token,body['data_scope'],action!='open')==b,'question_forbidden')
            chain=self._task(body['task_id'],body['data_scope'])
            # Replay also requires current visible scope, valid original binding and current pin.
            conn=self.connect()
            try:
                need(not conn.autocommit and conn.get_transaction_status()==0,'question_transaction_required')
                with conn:
                    transaction(conn); InstallationAuthority().check(conn,self.pin,execute=seen is None and action in ('open','resume'))
                    need(self._binding(token,body['data_scope'],action!='open')==b,'question_forbidden')
                    if seen is None and action in ('open','resume'): self._controls(conn,chain)
                    if seen is not None and action=='answer':
                        saved=self.service.journal.read(path_of('question_answer','QA-'+body['request_id']))
                        need(saved is not None and saved['question_id']==body['question_id'] and saved['principal_id']==self.principal,'question_scope')
                        answer_disposition[0]=saved['disposition']
                    def final(plan):
                        need(self._binding(token,body['data_scope'],action!='open')==b,'question_forbidden')
                    yield final
            finally: conn.close()
        def plan():
            p=_Planner(self.service,cmd,b); chain=self._task(body['task_id'],body['data_scope']); task=chain[0]
            p.links.update(task_id=task['task_id'],request_id=task['request_ref'],interpretation_id=task['interpretation_ref'])
            qid=body['question_id']; q=self.service.journal.read(path_of('question',qid))
            if action=='open':
                need(q is None,'question_id_taken');p.expect(task)
                need(not task.get('active_question_ref') and task['state'] in ('submitted','working'),'question_hold_active')
                lead=chain[1] if len(chain)>1 else task
                need(b.seat in {self._seat(task,'holder'),self._seat(lead,'lead')},'question_forbidden')
                need(body['task_fence']==task['fence_generation'],'question_task_changed')
                destination=self._destination(p,task)
                changed=p.stamp(dict(task,state='waiting',waiting=dict(reason='input',who_can_unblock=self.owner_seat),
                    reason='Owner input requested',active_question_ref=qid,fence_generation=task['fence_generation']+1),task)
                intent=anchor(self.service.journal,task)
                prompt_digest=digest(dict(text=body['text'],choices=body['choices'],intent_anchor=intent,destination=destination))
                q=dict(schema=SCHEMAS['question'],question_id=qid,task_id=task['task_id'],principal_id=self.principal,
                    text=body['text'],choices=body['choices'],prompt_digest=prompt_digest,intent_anchor=intent,
                    issued_anchor=dict(revision=task['revision'],fence=task['fence_generation']),
                    waiting_anchor=dict(revision=changed['revision'],fence=changed['fence_generation']),
                    assignment_digest=assignment_digest(chain),permitted_responder=dict(principal=self.principal,seat=self.owner_seat,origin='owner_session'),
                    answer_destination=destination,state='open',parking='requested',selected_answer_id=None,latest_answer_id=None,
                    answer_count=0,park_operation_id=None,resume_operation_id=None,notice_operation_id=None)
                q=p.stamp(q,None)
                park=self._outbox(p,q,'park');notice=self._outbox(p,q,'notice')
                q.update(park_operation_id=park['operation_id'],notice_operation_id=notice['operation_id'])
                writes=[(path_of('task',task['task_id']),p.checked('task',changed)),(path_of('question',qid),p.checked('question',q)),
                        (path_of('outbox',park['operation_id']),park),(path_of('outbox',notice['operation_id']),notice)]
                writes+=p.fence_outbox(task['task_id'],'owner_question')
                return p.finish(writes,changed['revision'])
            need(q is not None and q['task_id']==task['task_id'] and q['principal_id']==self.principal
                 and q['environment']==self.pin.environment and q['data_scope']==body['data_scope'],'question_scope')
            need(q['permitted_responder']==dict(principal=b.principal,seat=b.seat,origin=b.origin),'question_forbidden')
            current=self._current(q,chain)
            if action=='answer':
                aid='QA-'+body['request_id'];need(self.service.journal.read(path_of('question_answer',aid)) is None,'question_answer_conflict')
                selected=self.service.journal.read(path_of('question_answer',q['selected_answer_id'])) if q['selected_answer_id'] else None
                need(body['choice'] is None or body['choice'] in q['choices'],'question_choice_invalid')
                content=dict(text=body['text'],choice=body['choice'])
                ack=q.get('resume_ack')
                acknowledged=bool(ack and task.get('pending_question_resume')==dict(
                    operation_id=ack['operation_id'],prepare_receipt_digest=ack['prepare_receipt_digest'])
                    and task['state'] in ('submitted','working') and task['fence_generation']==ack['target_fence']
                    and anchor(self.service.journal,task)==q['intent_anchor'] and assignment_digest(chain)==q['assignment_digest'])
                answer_current=current or acknowledged
                answer_fences={q['waiting_anchor']['fence']}
                if acknowledged:answer_fences.add(task['fence_generation'])
                if q['state'] in ('closed','superseded') or (q['state']=='resumed' and not acknowledged): disposition='closed_question' 
                elif (not answer_current or body['intent_anchor']!=q['intent_anchor'] or body['prompt_digest']!=q['prompt_digest']
                      or body['task_fence'] not in answer_fences): disposition='stale_intent'
                elif selected is not None and selected['content']==content: disposition='duplicate_content'
                elif selected is not None or q['state']=='resume_requested': disposition='conflicting'
                else: disposition='accepted_current'
                answer_disposition[0]=disposition
                answer=p.stamp(dict(schema=SCHEMAS['question_answer'],answer_id=aid,question_id=qid,task_id=task['task_id'],
                    principal_id=self.principal,content=content,disposition=disposition,intent_anchor=body['intent_anchor'],
                    prompt_digest=body['prompt_digest'],observed_task_revision=body['task_revision'],observed_task_fence=body['task_fence'],
                    observed_question_revision=body['question_revision'],request_sha256=cmd['payload']['request_sha256']),None)
                updates=dict(latest_answer_id=aid,answer_count=q['answer_count']+1)
                if disposition=='accepted_current': updates.update(state='answered',selected_answer_id=aid)
                if disposition=='conflicting': updates.update(state='conflicted')
                changed=p.stamp(dict(q,**updates),q)
                return p.finish([(path_of('question',qid),p.checked('question',changed)),
                                 (path_of('question_answer',aid),p.checked('question_answer',answer))],changed['revision'])
            need(current and task['revision']==body['task_revision'] and task['fence_generation']==body['task_fence']
                 and q['revision']==body['question_revision'] and body['intent_anchor']==q['intent_anchor']
                 and body['prompt_digest']==q['prompt_digest'],'question_changed')
            answer=self.service.journal.read(path_of('question_answer',body['answer_id']))
            need(answer is not None and answer['question_id']==qid and answer['principal_id']==self.principal
                 and answer['disposition'] in ('accepted_current','conflicting','duplicate_content')
                 and answer['intent_anchor']==q['intent_anchor'] and answer['prompt_digest']==q['prompt_digest'],'question_answer_invalid')
            if action=='select':
                need(q['state'] in ('answered','conflicted'),'question_not_selectable')
                changed=p.stamp(dict(q,state='answered',selected_answer_id=answer['answer_id']),q)
                return p.finish([(path_of('question',qid),p.checked('question',changed))],changed['revision'])
            need(q['state']=='answered' and q['selected_answer_id']==answer['answer_id'],'question_not_resumable')
            changed=p.stamp(dict(q,state='resume_requested'),q)
            op=self._outbox(p,changed,'resume',body['request_id'],answer)
            changed['resume_operation_id']=op['operation_id']
            return p.finish([(path_of('question',qid),p.checked('question',changed)),(path_of('outbox',op['operation_id']),op)],changed['revision'])
        try: result=self.service.journal.run(cid,cdigest,plan,admission_context=admission)
        except ActionContractError as exc: result=self.service.journal._result(cid,'refused',code=str(exc))
        except psycopg2.Error: result=self.service.journal._result(cid,'failed',code='store_unavailable')
        if result['outcome']!='accepted': return result
        answer=dict(answer='recorded',question_id=body['question_id'],receipt=result)
        if action=='answer':
            aid='QA-'+body['request_id']
            answer.update(answer_id=aid,disposition=answer_disposition[0])
        elif action=='resume':
            answer.update(state='resume_requested',operation_id='OB-qresume-'+digest([body['question_id'],'resume',body['request_id']])[7:47])
        elif action=='select': answer['selected_answer_id']=body['answer_id']
        return answer
