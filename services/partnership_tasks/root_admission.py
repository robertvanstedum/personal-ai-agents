"""Trusted canonical-Journal -> dispatcher admission adapter, not a request API.

Only explicit host construction selects a TaskService and its drainer credential.
The journal lock spans PostgreSQL commit. No caller-supplied root, scope or proof.
No provider/payment qualification is implied. Trusted in-process code is not a sandbox.
"""
import json
from dataclasses import dataclass
from datetime import datetime

from core.canonical_json import digest
from services.partnership_tasks.outbox import HarnessRefused
from services.partnership_tasks.service import (TaskService, DRAINER_SEAT, OWNER_ACTION_STORE,
    path_of, interpretation_problem, lineage, ID_FIELD)


@dataclass(frozen=True)
class RootAdmission:
    principal: str
    environment: str
    task_id: str
    operation_id: str
    card_id: str
    card_digest: str
    reference: str
    _live: list

    def check(self, principal, environment, task_id, operation_id, card_id, card_digest):
        return self._live == [True] and (self.principal,self.environment,self.task_id,self.operation_id,
            self.card_id,self.card_digest)==(principal,environment,task_id,operation_id,card_id,card_digest)


def require(condition, code):
    if not condition:
        raise HarnessRefused(code)


class JournalRootAdmission:
    def __init__(self, service, token):
        if type(service) is not TaskService:
            raise ValueError('actual TaskService required')
        self.service,self._token=service,token

    def run(self, store, operation_id, bundle_digest, task_id, fence, attempt, admit):
        require(type(attempt) is int,'lineage_attempt_mismatch')
        return self._run(store,operation_id,bundle_digest,task_id,fence,attempt,admit)

    def check(self, store, operation_id, bundle_digest, task_id, fence):
        """The same lineage checks on an approved entry nobody has sent yet. Makes no proof and admits nothing."""
        self._run(store,operation_id,bundle_digest,task_id,fence,None,None)

    def _run(self, store, operation_id, bundle_digest, task_id, fence, attempt, admit):
        svc=self.service
        def guarded():
            binding=svc.bindings.resolve(self._token,svc._clock())
            require(binding is not None and binding.seat==DRAINER_SEAT and binding.origin=='platform'
                    and 'outbox.record' in binding.operations, 'lineage_drainer_not_authenticated')
            require(binding.principal==store.principal and binding.environment==svc.environment==store.environment,
                    'lineage_scope_mismatch')
            # Validate names before forming filesystem paths (not arbitrary path input).
            from services.partnership_tasks import contracts
            require(isinstance(operation_id,str) and '/' not in operation_id and '..' not in operation_id
                    and isinstance(task_id,str) and '/' not in task_id and '..' not in task_id,'lineage_id_invalid')
            ob=svc.journal.read(path_of('outbox',operation_id))
            require(ob is not None and ob['operation']=='admit_bundle' and ob['destination']=='harness'
                    and ob['task_id']==task_id and ob['bundle_digest']==bundle_digest
                    and ob['fence_generation']==fence and ob['environment']==svc.environment
                    and ob['operation_id']==operation_id and not contracts.errors('records','outbox',ob),'lineage_outbox_mismatch')
            if attempt is None:require(ob['state']=='pending','lineage_attempt_mismatch')
            else:
                require(ob['state'] in ('attempted','unknown','acknowledged')
                    and attempt==sum(a['observation']=='attempted' for a in ob['attempts']), 'lineage_attempt_mismatch')
            scope=ob['data_scope']
            require(scope in binding.scopes and scope in binding.read_scopes,'lineage_scope_mismatch')
            def read(kind,name):
                require(isinstance(name,str) and '/' not in name and '..' not in name,'lineage_id_invalid')
                rec=svc.journal.read(path_of(kind,name))
                require(rec is not None and rec.get(ID_FIELD[kind])==name
                        and rec['environment']==svc.environment and rec['data_scope']==scope,
                        'lineage_record_scope')
                require(not contracts.errors('records',kind,rec),'lineage_record_invalid')
                return rec
            task=read('task',task_id)
            require(task['parent_ref'] is None,'paid_child_task_refused')
            require(task['state'] in ('submitted','working') and task['fence_generation']==fence
                    and task['interpretation_ref']==ob['interpretation_ref'],'lineage_task_fenced')
            req=read('request',task['request_ref']);interp=read('interpretation',task['interpretation_ref'])
            source=read('source_event',req['source_event_id'])
            require(req['task_ref']==task_id and req['interpretation_ref']==task['interpretation_ref'],
                    'lineage_request_mismatch')
            require(interpretation_problem(svc.journal,binding.read_scopes,task['interpretation_ref'],lineage(req)) is None,
                    'lineage_interpretation_fenced')
            require(any(r['store']=='harness' and r['id']==operation_id and r['digest']==bundle_digest
                        for r in task['execution_refs']),'lineage_admission_missing')
            approval=ob.get('approval')
            require(approval is not None and (approval['spent_at'] is None)==(attempt is None)
                    and approval['card_digest']==bundle_digest,'lineage_approval_missing')
            event=read('source_event',approval['event_id'])
            require(event['source']['store']==OWNER_ACTION_STORE and event['provenance']['origin']=='owner_session'
                    and json.loads(event['content'])=={'action':'admit','operation_id':operation_id,
                        'card_digest':bundle_digest},'lineage_approval_mismatch')
            entries=svc.journal.entries_unlocked()
            completed={e['command_id']:e for e in entries if e.get('t')=='completed'}
            intents=[e for e in entries if e.get('t')=='intent' and e['command_id'] in completed]
            # Existing binding registry is the authority for recorded binding IDs;
            # never infer principal from the seat label or a caller's owner string.
            records=list(svc.bindings._by_hash.values())
            require(len({b.binding_id for b in records})==len(records),'lineage_binding_id_ambiguous')
            bindings={b.binding_id:b for b in records}
            def origin(intent, *, current=False):
                evidence=completed[intent['command_id']]
                b=bindings.get(evidence.get('binding_id'))
                # Retained, non-reassigned registry IDs attribute journal actors.
                # The journal records ID/seat/origin, not a separate principal
                # history: retention/no-ID-reuse is trusted host configuration.
                # Later revocation/expiry grants no present execution privilege.
                require(b is not None and b.principal==store.principal and b.environment==svc.environment
                        and b.seat==evidence.get('actor_seat') and b.origin==evidence.get('origin')
                        and evidence.get('environment')==svc.environment and evidence.get('data_scope')==scope
                        and scope in b.scopes and intent['kind'] in b.operations,'lineage_origin_not_authenticated')
                at=svc._clock() if current else intent['recorded_at']
                instant=datetime.fromisoformat(at.replace('Z','+00:00'))
                require((b.expires_at is None or datetime.fromisoformat(b.expires_at.replace('Z','+00:00'))>instant)
                        and (b.revoked_at is None or (not current and
                            datetime.fromisoformat(b.revoked_at.replace('Z','+00:00'))>instant)),
                        'lineage_origin_not_authenticated')
                return b
            history=[(i,w) for i in intents for w in i['writes'] if w['path']==path_of('task',task_id)]
            require(history and history[0][0]['kind']=='request.promote' and history[0][1]['before'] is None,
                    'lineage_root_creation_missing')
            for intent,write in history:
                t=write['record']
                require(t['task_id']==task_id and t['parent_ref'] is None and t['request_ref']==task['request_ref']
                        and t['environment']==svc.environment and t['data_scope']==scope,'lineage_root_changed')
                origin(intent)
            def creation(kind,name,expected_kind):
                found=[i for i in intents if i['kind']==expected_kind and any(w['path']==path_of(kind,name)
                    and w['before'] is None for w in i['writes'])]
                require(len(found)==1,'lineage_creation_missing')
                origin(found[0]);return found[0]
            source_i=creation('source_event',source['source_event_id'],'source_event.record')
            request_i=creation('request',req['request_id'],'request.record')
            interp_i=creation('interpretation',interp['interpretation_id'],'interpretation.record')
            admission_i=creation('outbox',operation_id,'task.request_admission')
            approval_i=creation('source_event',event['source_event_id'],'source_event.record')
            require(origin(approval_i,current=True).is_owner,'lineage_approval_not_owner')
            approve=[i for i in intents if i['kind']=='outbox.approve' and any(w['path']==path_of('outbox',operation_id)
                and (w['record'].get('approval') or {}).get('event_id')==event['source_event_id'] for w in i['writes'])]
            require(len(approve)==1 and origin(approve[0],current=True).is_owner,'lineage_approval_not_owner')
            card=ob['packet'];require(isinstance(card,dict),'card_missing')
            require(ob['bundle_ref']['store']=='harness' and ob['bundle_ref']['id']==card['card_id']
                    and ob['bundle_ref']['digest']==bundle_digest,'lineage_card_mismatch')
            if attempt is None:return None
            reference=digest({'schema':'root-card-lineage/1','principal':binding.principal,'environment':svc.environment,
                'scope':scope,'root':task_id,'root_creation':history[0][0]['hash'],'source':source_i['hash'],
                'request':request_i['hash'],'interpretation':interp_i['hash'],'admission':admission_i['hash'],
                'approval':approve[0]['hash'],'card':card['card_id'],'digest':bundle_digest})
            live=[True]
            proof=RootAdmission(binding.principal,svc.environment,task_id,operation_id,card['card_id'],
                                bundle_digest.removeprefix('sha256:'),reference,live)
            try:
                return admit(ob,proof)
            finally:
                live.clear()  # borrowed proof cannot be replayed outside the Journal guard
        return svc.journal.view(guarded)
