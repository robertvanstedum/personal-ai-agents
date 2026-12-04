"""Passive, bounded discovery from completed canonical candidate receipts only.

Never constructs TaskService/Journal/BindingStore, repairs a stream or scans
opaque retained objects. Historical record is discovery, not current permission.
"""
import hashlib
import json
from core.canonical_json import digest
from . import contracts
from .agent_work_journal import PassiveJournal,Unavailable
from .agent_work_pg import CurrentPin
from .agent_work_sources import TaskAnchor
from .publication_candidates import KIND,command_bytes,publication


def need(ok,code='candidate_journal_binding'):
    if not ok:raise Unavailable(code)


class CanonicalCandidates:
    MAX_CANDIDATES=100

    def __init__(self,root,pin):
        need(type(pin) is CurrentPin,'candidate_current_pin_required')
        self.journal=PassiveJournal(root);self.pin=pin

    def __call__(self,scope,tasks):
        from .agent_work_publication import Candidate
        try:
            need(len(tasks)<=100 and all(type(t) is TaskAnchor for t in tasks),'candidate_bounds')
            selected={t.task_id:t for t in tasks};need(len(selected)==len(tasks),'candidate_bounds')
            with self.pin.transaction(scope):pass
            docs,events=self.journal.read()
            for tid,t in selected.items():
                row=docs.get('tasks/'+tid+'.json')
                need(row is not None and (row['environment'],row['data_scope'],row['revision'],row['fence_generation'])==
                     (scope.environment,t.data_scope,t.revision,t.fence_generation) and t.data_scope in scope.read_scopes,'candidate_task_changed')
            result=[];operations=set();commands=set()
            for event in events:
                if event.get('kind')!=KIND:continue
                # The canonical outer task link selects the category BEFORE
                # inspecting payload: malformed selected candidates cannot hide.
                tid=(event.get('links') or {}).get('task_id')
                need(not contracts.errors('evidence','journal_entry',event),'candidate_schema')
                need(tid is not None and event['publication_candidate']['publication']['task_id']==tid,'candidate_task_binding')
                if tid not in selected:continue
                need(event['t']=='completed' and event['environment']==scope.environment
                     and event['data_scope']==selected[tid].data_scope and event['targets']==[]
                     and event['revisions']=={},'candidate_event_scope')
                item=event['publication_candidate'];pub=publication(item['publication'])
                need(pub.task_id==tid and pub.environment==event['environment'],'candidate_task_binding')
                raw=command_bytes(pub,data_scope=event['data_scope'],author_id=item['author_id'],test_id=item['test_id'],
                    reviewer_ids=tuple(item['reviewer_ids']),original_author_id=item['original_author_id'])
                cmd=json.loads(raw)
                need(item['request_sha256']==pub.request.arguments_sha256
                     and item['command_sha256']==hashlib.sha256(raw).hexdigest()
                     and event['command_id']==cmd['command_id'] and event['revision']==cmd['expected_revision']
                     and event['payload_digest']==digest(dict(command=cmd,seat=event['actor_seat'],binding=event['binding_id'])),
                     'candidate_digest')
                need(event['command_id'] not in commands,'candidate_duplicate');commands.add(event['command_id'])
                # Current installation generation only; other valid scopes are
                # excluded without returning their private identities or refs.
                if (pub.principal_id,pub.environment,pub.installation_id,pub.restore_epoch)!=(scope.principal,scope.environment,scope.installation,scope.epoch):continue
                need(pub.operation_id not in operations,'candidate_duplicate');operations.add(pub.operation_id)
                result.append(Candidate(pub,item['author_id'],tuple(item['reviewer_ids']),item['test_id'],item['original_author_id']))
                need(len(result)<=self.MAX_CANDIDATES,'candidate_bounds')
            with self.pin.transaction(scope):pass
            return tuple(sorted(result,key=lambda c:c.publication.operation_id))
        except Unavailable:raise
        except Exception as exc:raise Unavailable('candidate_journal_unavailable') from exc
