"""Private canonical ACK composition; never accepts an ingress receipt or actor."""
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from copy import deepcopy
from datetime import timezone
import re

from core.canonical_json import digest
from services.partnership_tasks.journal import Refused
from services.partnership_tasks.service import _Planner, path_of
from services.partnership_tasks import contracts

KIND='task.question_ack'
_HELD=ContextVar('canonical_question_ack_writer',default=None)

def need(ok,code='question_ack_invalid'):
    if not ok:raise Refused(code)

@dataclass(frozen=True,repr=False)
class AckWriter:
    """Explicit private composition; directory class validated on use (optional dependency)."""
    directory: object
    binding_token: str
    binding_id: str
    session_id: str
    session_token: str
    seat: str
    card_revision: int
    runtime_id: str
    instance_id: str
    session_key: str

    def binding(self,questions,now,scope):
        b=questions.service.bindings.resolve(self.binding_token,now)
        need(b is not None and b.binding_id==self.binding_id and b.seat==self.seat
             and b.principal==questions.principal and b.environment==questions.pin.environment
             and b.origin=='platform' and KIND in b.operations
             and scope in b.scopes and scope in b.read_scopes,'question_ack_writer_refused')
        need(sum(v.binding_id==b.binding_id for v in questions.service.bindings._by_hash.values())==1,
             'question_ack_writer_refused')
        return b

@contextmanager
def writer_context(questions,conn,operation):
    from core.minimoi_actions.agent_directory import AgentDirectory
    writer=questions._ack_writer
    need(type(writer) is AckWriter and type(writer.directory) is AgentDirectory,'question_ack_writer_unavailable')
    need(type(operation) is str and re.fullmatch(r'OB-qresume-[0-9a-f]{40}',operation),'question_ack_invalid')
    ob=questions.service.journal.read(path_of('outbox',operation))
    need(ob is not None and ob['operation']=='resume_question','question_ack_invalid')
    scope=ob['data_scope'];directory=writer.directory
    b=writer.binding(questions,questions.service._clock(),scope)
    identity=directory.authenticate(conn,questions.pin,questions.principal,writer.session_id,writer.session_token,
        expected_seat=writer.seat,expected_revision=writer.card_revision,execute=True)
    need((identity.runtime_id,identity.instance_id,identity.session_key)==
         (writer.runtime_id,writer.instance_id,writer.session_key),'question_ack_writer_refused')
    card=directory.read_card(conn,questions.pin,questions.principal,writer.seat,writer.card_revision,read_scopes=b.read_scopes)['card']
    need(KIND in card['operations'] and 'task' in card['work_kinds'] and scope in card['scopes'],'question_ack_writer_refused')
    checked,expiry=directory.check_session(conn,questions.pin,questions.principal,writer.session_id,
        runtime_id=writer.runtime_id,instance_id=writer.instance_id,session_key=writer.session_key,
        seat_id=writer.seat,execute=True,work_kind='task')
    need(checked==identity,'question_ack_writer_refused')
    token=_HELD.set((questions,operation,conn,b,scope,expiry))
    try:
        validate_writer(questions,operation)
        yield
    finally:_HELD.reset(token)

def validate_writer(questions,operation):
    held=_HELD.get()
    need(held is not None and held[0] is questions and held[1]==operation,'question_ack_writer_not_locked')
    _,_,conn,b,scope,expiry=held
    need(not conn.closed and not conn.autocommit and conn.get_transaction_status()==2,'question_ack_writer_not_locked')
    with conn.cursor() as cur:
        cur.execute('SELECT clock_timestamp()');now=cur.fetchone()[0]
    need(expiry>now,'question_ack_writer_expired')
    need(questions._ack_writer.binding(questions,now.astimezone(timezone.utc).isoformat(),scope)==b,
         'question_ack_writer_refused')
    return b

class AckPlanner(_Planner):
    def authorize_writes(self,writes):self._exact=digest(writes)
    def verify_writes(self,writes):
        need(self.cmd['kind']==KIND and len(writes)==2 and digest(writes)==self._exact)
        need({r['schema'] for _,r in writes}=={'minimoi.partnership.task/1','minimoi.partnership.question/1'})

def complete(questions,question_id,operation):
    need(questions._ack_bridge is not None and questions._ack_writer is not None,'question_bridge_unavailable')
    from core.mc_delegation_dispatcher.question_parking import QuestionParking, operation_id
    bridge=questions._ack_bridge
    need(type(bridge) is QuestionParking and type(questions._ack_writer) is AckWriter,'question_bridge_unavailable')
    need(bridge.canonical.scope.service is questions.service and bridge.canonical.scope.pin==questions.pin
         and bridge.store.principal==questions.principal,'question_ack_composition_mismatch')
    need(type(question_id) is str and re.fullmatch(r'Q-[0-9a-f-]{36}',question_id)
         and type(operation) is str and re.fullmatch(r'OB-qresume-[0-9a-f]{40}',operation))
    cid='cmd-qack-'+digest([operation])[7:47]
    payload=dict(question_id=question_id,operation_id=operation)
    cdigest=digest(dict(kind=KIND,payload=payload,binding_id=questions._ack_writer.binding_id))
    def plan(receipt):
        b=validate_writer(questions,operation)
        need(type(receipt) is dict and set(receipt)=={'operation_id','kind','digest','context'})
        context=receipt['context']
        need(receipt['operation_id']==operation_id(operation,'prepare') and receipt['kind']=='question_resume_prepare'
             and type(context) is dict and digest(context)==receipt['digest'])
        q=questions.service.journal.read(path_of('question',question_id))
        ob=questions.service.journal.read(path_of('outbox',operation))
        need(q is not None and ob is not None and q['resume_operation_id']==operation
             and q['state']=='resume_requested' and q.get('resume_ack') is None)
        chain=questions._task(q['task_id'],q['data_scope']);task=chain[0]
        packet=ob['packet'];answer=questions.service.journal.read(path_of('question_answer',q['selected_answer_id']))
        need(questions._current(q,chain) and not task.get('pending_question_resume'))
        need(packet['question_revision']==q['revision'] and packet['answer_id']==q['selected_answer_id']
             and answer is not None and digest(answer)==packet['answer_digest']
             and digest(packet)==ob['bundle_digest'])
        expected=dict(schema='dispatcher.question_prepare/1',principal=questions.principal,
            environment=questions.pin.environment,installation=questions.pin.installation,epoch=questions.pin.epoch,
            source_operation_id=operation,source_digest=ob['bundle_digest'],question_id=question_id,task_id=task['task_id'],
            source_task_fence=q['issued_anchor']['fence'],waiting_anchor=q['waiting_anchor'],
            target_revision=task['revision']+1,target_fence=task['fence_generation']+1,
            answer_id=answer['answer_id'],answer_digest=digest(answer))
        need(all(context.get(k)==v for k,v in expected.items()))
        extra={'card_id','request_id','admission_operation','admission_digest','generation','target_generation',
               'continuation_digest','observation_ref','reservation_digest'}
        need(set(context)==set(expected)|extra)
        for key in ('card_id','request_id','admission_operation'):
            need(type(context[key]) is str and re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}',context[key]))
        for key in ('admission_digest','continuation_digest','observation_ref','reservation_digest'):
            need(type(context[key]) is str and re.fullmatch(r'(?:sha256:)?[0-9a-f]{64}',context[key]))

        need(task['revision']==q['waiting_anchor']['revision'],'question_wait_changed')
        need(type(context.get('generation')) is int and context['generation']>=1
             and context.get('target_generation')==context['generation']+1)
        continuation=dict(schema='dispatcher.question_continuation/1',operation_id=operation,question_id=question_id,
            answer_id=answer['answer_id'],answer_digest=digest(answer),intent_digest=digest(q['intent_anchor']),content=deepcopy(answer['content']))
        need(context.get('continuation_digest')==digest(continuation))
        ack=dict(schema='minimoi.question_resume_ack/1',operation_id=operation,question_id=question_id,
            task_id=task['task_id'],prepare_receipt_digest=receipt['digest'],target_revision=context['target_revision'],
            target_fence=context['target_fence'])
        cmd=dict(schema='minimoi.partnership.command/1',command_id=cid,kind=KIND,target=dict(type='task',id=task['task_id']),
            expected_revision=task['revision'],payload=payload,payload_digest=digest(payload),environment=questions.pin.environment,
            data_scope=q['data_scope'],basis_ref=None,causal_parent=None,session_id=None,event_at=None,
            runtime=dict(kind='deterministic',build='question_ack/1'))
        need(not contracts.errors('command','command',cmd))
        p=AckPlanner(questions.service,cmd,b)
        p.links.update(task_id=task['task_id'],request_id=task['request_ref'],interpretation_id=task['interpretation_ref'])
        changed=p.checked('task',p.stamp(dict(task,state='submitted',waiting=None,active_question_ref=None,
            fence_generation=context['target_fence'],pending_question_resume=dict(operation_id=operation,
            prepare_receipt_digest=receipt['digest'])),task))
        question=p.checked('question',p.stamp(dict(q,state='resumed',resume_ack=ack),q))
        writes=[(path_of('task',task['task_id']),changed),(path_of('question',question_id),question)]
        p.authorize_writes(writes)
        return p.finish(writes,changed['revision'])
    return bridge.run_ack(questions,operation,cid,cdigest,plan)


CONSUME_KIND='task.question_consume'


class ConsumePlanner(_Planner):
    """Clears exactly one resume barrier and records its readable proof.

    Authorized by the same platform resume writer as the ACK (task.question_ack):
    consumption is the second half of that resume acknowledgment.
    """
    def authorize_writes(self,writes):self._exact=digest(writes)
    def verify_writes(self,writes):
        need(self.cmd['kind']==CONSUME_KIND and len(writes)==2 and digest(writes)==self._exact)
        need({r['schema'] for _,r in writes}=={'minimoi.partnership.task/1','minimoi.partnership.question/1'})


def consume(questions,question_id,operation):
    """Canonical consumption of an activated, handed-out continuation.

    The task loses pending_question_resume (state and fence unchanged); the
    question closes with resume_consumed, which names the dispatcher's
    consumption receipt. From here the task is ordinary work again: the runner
    door can move it to working, its result can complete it, and the same item
    may ask the owner another question.
    """
    need(questions._ack_bridge is not None and questions._ack_writer is not None,'question_bridge_unavailable')
    from core.mc_delegation_dispatcher.question_parking import QuestionParking, operation_id
    bridge=questions._ack_bridge
    need(type(bridge) is QuestionParking and type(questions._ack_writer) is AckWriter,'question_bridge_unavailable')
    need(bridge.canonical.scope.service is questions.service and bridge.canonical.scope.pin==questions.pin
         and bridge.store.principal==questions.principal,'question_ack_composition_mismatch')
    need(type(question_id) is str and re.fullmatch(r'Q-[0-9a-f-]{36}',question_id)
         and type(operation) is str and re.fullmatch(r'OB-qresume-[0-9a-f]{40}',operation))
    cid='cmd-qconsume-'+digest([operation])[7:47]
    payload=dict(question_id=question_id,operation_id=operation)
    cdigest=digest(dict(kind=CONSUME_KIND,payload=payload,binding_id=questions._ack_writer.binding_id))
    def plan(receipt):
        b=validate_writer(questions,operation)
        need(type(receipt) is dict and set(receipt)=={'operation_id','kind','digest','context'})
        context=receipt['context']
        need(receipt['operation_id']==operation_id(operation,'consume') and receipt['kind']=='question_resume_consume'
             and type(context) is dict and digest(context)==receipt['digest'])
        q=questions.service.journal.read(path_of('question',question_id))
        need(q is not None and q['resume_operation_id']==operation and q['state']=='resumed'
             and type(q.get('resume_ack')) is dict and q.get('resume_consumed') is None,'question_consumption_changed')
        ack=q['resume_ack']
        chain=questions._task(q['task_id'],q['data_scope']);task=chain[0]
        need(task.get('pending_question_resume')==dict(operation_id=operation,
             prepare_receipt_digest=ack['prepare_receipt_digest'])
             and task['state'] in ('submitted','working') and task['fence_generation']==ack['target_fence']
             and not task.get('active_question_ref'),'question_consumption_changed')
        expected=dict(schema='dispatcher.question_consume/1',principal=questions.principal,
            environment=questions.pin.environment,installation=questions.pin.installation,epoch=questions.pin.epoch,
            source_operation_id=operation,question_id=question_id,task_id=task['task_id'],
            target_fence=ack['target_fence'],prepare_receipt_digest=ack['prepare_receipt_digest'],ack_digest=digest(ack))
        need(all(context.get(k)==v for k,v in expected.items()))
        extra={'source_digest','card_id','request_id','generation','activation_operation','activation_digest','claim_event_id'}
        need(set(context)==set(expected)|extra)
        need(type(context['generation']) is int and context['generation']>=2)
        for key in ('card_id','request_id','activation_operation','claim_event_id'):
            need(type(context[key]) is str and re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}',context[key]))
        for key in ('source_digest','activation_digest'):
            need(type(context[key]) is str and re.fullmatch(r'(?:sha256:)?[0-9a-f]{64}',context[key]))
        consumed=dict(schema='minimoi.question_resume_consumed/1',operation_id=operation,question_id=question_id,
            task_id=task['task_id'],consume_receipt_digest=receipt['digest'],activation_digest=context['activation_digest'],
            request_id=context['request_id'],generation=context['generation'],task_fence=context['target_fence'])
        cmd=dict(schema='minimoi.partnership.command/1',command_id=cid,kind=CONSUME_KIND,target=dict(type='task',id=task['task_id']),
            expected_revision=task['revision'],payload=payload,payload_digest=digest(payload),environment=questions.pin.environment,
            data_scope=q['data_scope'],basis_ref=None,causal_parent=None,session_id=None,event_at=None,
            runtime=dict(kind='deterministic',build='question_ack/1'))
        need(not contracts.errors('command','command',cmd))
        p=ConsumePlanner(questions.service,cmd,b)
        p.links.update(task_id=task['task_id'],request_id=task['request_ref'],interpretation_id=task['interpretation_ref'])
        changed=p.checked('task',p.stamp({k:v for k,v in task.items() if k!='pending_question_resume'},task))
        question=p.checked('question',p.stamp(dict(q,state='closed',resume_consumed=consumed),q))
        writes=[(path_of('task',task['task_id']),changed),(path_of('question',question_id),question)]
        p.authorize_writes(writes)
        return p.finish(writes,changed['revision'])
    return bridge.run_consume(questions,operation,cid,cdigest,plan)
