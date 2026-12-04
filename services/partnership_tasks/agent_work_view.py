"""Versioned scoped read projection; never task/control/effect authority.

External facts require trusted read adapters. An absent source is unknown, not
ready. Snapshot-bound cursors are scoped content tokens, not global sequences.
"""
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
import base64
import copy
from functools import lru_cache
import json
from pathlib import Path
import re

from jsonschema import Draft202012Validator
from core.canonical_json import digest
from utils.credential_scrub import scrub
from .agent_work_journal import PassiveJournal, Unavailable
from .agent_work_sources import Scope, TaskAnchor, AncestorAnchor, AdmissionAnchor, Observation
from .terminal_return import valid as valid_terminal
from .agent_work_assignments import assignments

KINDS=('quality','attempts','effects','seats','health','operations','controls','questions')
_ID=re.compile(r'[A-Za-z0-9_.:@/-]{1,128}\Z')
_TID=re.compile(r'TK-[A-Za-z0-9_-]{4,64}\Z')


class Changed(RuntimeError):pass


@lru_cache(maxsize=3)
def schema(name):
    return json.loads((Path(__file__).resolve().parents[2]/'contracts/partnership/v2'/(name+'.schema.json')).read_text())


def instant(value):
    dt=datetime.fromisoformat(value.replace('Z','+00:00'))
    if dt.utcoffset() is None:raise ValueError('time offset required')
    return dt


def clean(value):
    if isinstance(value,str):return scrub(value)[0]
    if isinstance(value,list):return [clean(v) for v in value]
    if isinstance(value,dict):return {k:clean(v) for k,v in value.items()}
    return value


def reference(value):
    if not isinstance(value,dict):return None
    return {k:value.get(k) for k in ('store','id','edition','digest')}


def unknown(reason):
    return dict(coverage_details=[],coverage='unknown',state='unknown',reason=reason,version=None,observed_at=None,expires_at=None,records=[])


class AgentWorkView:
    def __init__(self,svc,*,installation,epoch,principal,scope_guard,observer=None,clock=None):
        if not all(isinstance(x,str) and _ID.fullmatch(x) for x in (installation,epoch,principal)) or not callable(scope_guard):
            raise ValueError('trusted scope configuration required')
        self.svc=svc;self.installation=installation;self.epoch=epoch;self.principal=principal
        self.scope_guard=scope_guard;self.observer=observer
        self.clock=clock or (lambda:datetime.now(timezone.utc))
        self.journal=PassiveJournal(svc.journal.root)

    def _scope(self,token):
        binding=self.svc.bindings.resolve(token,self.svc._clock())
        if (binding is None or binding.principal!=self.principal or binding.environment!=self.svc.environment):
            raise PermissionError('scope unavailable')
        scope=Scope(self.installation,self.svc.environment,self.epoch,self.principal,tuple(sorted(binding.read_scopes)))
        try:ok=self.scope_guard(scope)
        except Exception:raise Unavailable('scope_unavailable') from None
        if ok is not True:raise Unavailable('scope_unavailable')
        return scope,binding

    @staticmethod
    def _visible(docs,scope):
        return {p:d for p,d in docs.items() if d.get('data_scope') in scope.read_scopes and d.get('environment')==scope.environment}

    @staticmethod
    def _ancestry(docs,tasks):
        """Canonical parent links only; no hidden parent ID leaves this boundary.

        A missing or cross-scope parent makes control coverage unknown. Cycles
        and depth overflow refuse the read. Ancestors are query constraints,
        never extra displayed tasks, approvals or trace events.
        """
        result={}
        for tid,task in tasks.items():
            seen={tid};chain=[];parent=task.get('parent_ref');complete=True
            while parent is not None:
                if (not isinstance(parent,str) or not _TID.fullmatch(parent)
                        or parent in seen or len(chain)>=32):
                    raise Unavailable('ancestry_invalid')
                ancestor=docs.get('tasks/'+parent+'.json')
                if (ancestor is None or ancestor['data_scope']!=task['data_scope']
                        or ancestor['environment']!=task['environment']):
                    complete=False;break
                seen.add(parent)
                chain.append(AncestorAnchor(parent,ancestor['data_scope'],ancestor['revision'],ancestor['fence_generation']))
                parent=ancestor.get('parent_ref')
            result[tid]=(tuple(chain),complete)
        return result

    def _collect(self,scope,task_id):
        docs,events=self.journal.read();docs=self._visible(docs,scope)
        tasks={d['task_id']:d for p,d in docs.items() if p.startswith('tasks/')}
        if task_id is not None:
            if task_id not in tasks:return None
            tasks={task_id:tasks[task_id]}
        # Bind the selected authorized journal view, never global head/row count.
        relevant={p:d for p,d in docs.items() if p.startswith('outbox/') and d.get('task_id') in tasks}
        if task_id is None:
            promoted={d.get('interpretation_ref') for p,d in docs.items() if p.startswith('requests/') and d.get('state')=='promoted'}
            for p,d in docs.items():
                if (p.startswith('interpretations/') and self._pending_interpretation(d,promoted)) or (p.startswith('requests/') and d.get('state') in ('recorded','active')):
                    relevant[p]=d
        for task in tasks.values():
            relevant['tasks/'+task['task_id']+'.json']=task
            request=docs.get('requests/'+task['request_ref']+'.json')
            if request:
                relevant['requests/'+task['request_ref']+'.json']=request
                for sid in {request.get('source_event_id'),(request.get('intent') or {}).get('source_event_id')}:
                    if sid and 'source_events/'+sid+'.json' in docs:relevant['source_events/'+sid+'.json']=docs['source_events/'+sid+'.json']
            # Explicitly linked interpretation history; no title/time joins.
            wanted={task.get('interpretation_ref'),(request or {}).get('interpretation_ref')}-{None}
            while True:
                prior=len(wanted)
                for p,d in docs.items():
                    if p.startswith('interpretations/') and (d.get('interpretation_id') in wanted or d.get('superseded_by') in wanted):
                        wanted.add(d['interpretation_id'])
                        if d.get('superseded_by'):wanted.add(d['superseded_by'])
                        relevant[p]=d
                        for sid in d['source_event_ids']+d.get('correction_event_ids',[])+[str((d.get('authority',{}).get('ref') or {}).get('id',''))]:
                            if 'source_events/'+sid+'.json' in docs:relevant['source_events/'+sid+'.json']=docs['source_events/'+sid+'.json']
                if len(wanted)==prior:break
        kept=[e for e in events if e.get('data_scope') in scope.read_scopes and e.get('environment')==scope.environment and any(p in relevant for p in e.get('targets',[]))]
        # Dates/seqs in unrelated scopes do not affect this token.
        ancestry=self._ancestry(docs,tasks)
        version=digest(dict(scope=asdict(scope),documents=relevant,events=[e['command_id'] for e in kept],
            ancestry={tid:dict(ancestors=[asdict(a) for a in chain],complete=complete) for tid,(chain,complete) in ancestry.items()}))
        return docs,tasks,relevant,kept,version

    @staticmethod
    def _task(t):
        return dict(task_id=t['task_id'],revision=t['revision'],fence_generation=t['fence_generation'],data_scope=t['data_scope'],
            state=t['state'],outcome=t['outcome'][:2000],done_when=t['done_when'][:2000],lead=t['lead'],holder=t['holder'],
            waiting=None if t.get('waiting') is None else str(t['waiting'].get('reason',''))[:2000],
            created_at=t['created_at'],updated_at=t['updated_at'],interpretation_id=t.get('interpretation_ref'))

    def _operations(self,docs,tasks,relevant):
        out=[];anchors=[]
        for p,ob in sorted(relevant.items()):
            if not p.startswith('outbox/'):continue
            packet=ob.get('packet');card=None;source=None
            if ob['operation']=='admit_bundle' and isinstance(packet,dict):
                # Writer committed a COMPILED card digest; raw packet may omit
                # normalized defaults. Do not reinterpret historical policy.
                if (ob.get('bundle_ref') or {}).get('digest')!=ob['bundle_digest'] or (ob.get('bundle_ref') or {}).get('id')!=packet.get('card_id'):
                    raise Unavailable('admission_integrity')
                card=packet.get('card_id')
                if not isinstance(card,str) or not _ID.fullmatch(card):raise Unavailable('admission_integrity')
                if ob['destination']!='harness':raise Unavailable('admission_integrity')
                # Must also be linked by the task's exact retained execution ref.
                if not any(r.get('id')==ob['operation_id'] and r.get('store')=='harness' and r.get('digest')==ob['bundle_digest']
                           for r in tasks[ob['task_id']]['execution_refs']):raise Unavailable('admission_integrity')
                anchors.append(AdmissionAnchor(ob['task_id'],ob['operation_id'],card,ob['bundle_digest'],ob['fence_generation'],ob['data_scope']))
            if ob['operation']=='publish_return':
                if not isinstance(packet,dict) or digest(packet)!=ob['bundle_digest']:raise Unavailable('return_integrity')
                src=docs.get('source_events/'+str(packet.get('source_event_id'))+'.json')
                task=tasks[ob['task_id']];req=docs.get('requests/'+task['request_ref']+'.json')
                if (src is None or req is None or req['source_event_id']!=packet.get('source_event_id')
                        or src['source']!=packet.get('source_ref') or src['provenance']['origin']!='platform'
                        or packet.get('principal')!=self.principal or packet.get('environment')!=self.svc.environment
                        or packet.get('task_id')!=ob['task_id'] or packet.get('data_scope')!=ob['data_scope']
                        or ob['data_scope']!=task['data_scope'] or src['data_scope']!=ob['data_scope']
                        or ob['destination']!='lead_publication' or packet.get('id')!='consult:'+ob['operation_id']
                        or packet.get('store')!=src['source']['store']
                        or src['source']['id']!=str(packet.get('conversation_id'))+':'+str(packet.get('source_turn_id'))):
                    raise Unavailable('return_integrity')
                if packet.get('kind')=='task_terminal_status':
                    if not valid_terminal(packet,ob['operation_id']):raise Unavailable('return_integrity')
                elif packet.get('kind')=='helper_return_committed':
                    from .helper_return import displayed_text
                    wake=docs.get('outbox/'+str(packet.get('wake_operation_id'))+'.json')
                    if (wake is None or wake['task_id']!=ob['task_id'] or wake['operation']!='wake_lead'
                            or ob['operation_id']!='OB-publish-'+wake['operation_id'][8:]
                            or not any(a['digest']==packet.get('result_digest') for a in task['artifact_sets'])
                            or not any(r['review_id']==packet.get('review_id') for r in task['reviews'])):
                        raise Unavailable('return_integrity')
                    if (packet.get('review_digest')!=digest(packet.get('review'))
                            or packet.get('text')!=displayed_text(packet['lead'],packet['drafted_by'],packet['review']['answer'])):
                        raise Unavailable('return_integrity')
                else:raise Unavailable('return_integrity')
                source=reference(src['source'])
            receipt=ob.get('destination_receipt')
            verified=bool(receipt and receipt.get('store')==ob['destination'] and receipt.get('id')==ob['operation_id']
                          and receipt.get('digest')==ob['bundle_digest'] and ob['state'] in ('acknowledged','read'))
            out.append(dict(operation_id=ob['operation_id'],task_id=ob['task_id'],data_scope=ob['data_scope'],operation=ob['operation'],
                destination=ob['destination'],state=ob['state'],bundle_digest=ob['bundle_digest'],fence_generation=ob['fence_generation'],
                card_id=card,packet_kind=packet.get('kind') if isinstance(packet,dict) else None,receipt=reference(receipt),
                receipt_verified=verified,source_ref=source,attempts=[dict(observation=a['observation'],recorded_at=a.get('at') or a.get('recorded_at')) for a in ob['attempts']]))
        return out,tuple(anchors)

    @staticmethod
    def _pending_interpretation(d,promoted):
        return (not d.get('superseded_by') and (d.get('disposition')=='proposed'
            or (d.get('disposition')=='adopted' and d.get('authority',{}).get('kind')=='owner_confirmation'
                and d.get('interpretation_id') not in promoted)))

    @staticmethod
    def _inbox(relevant):
        approvals=[];requests=[]
        promoted={d.get('interpretation_ref') for p,d in relevant.items() if p.startswith('requests/') and d.get('state')=='promoted'}
        for p,d in sorted(relevant.items()):
            if p.startswith('interpretations/') and AgentWorkView._pending_interpretation(d,promoted):
                proposed=d['proposed']
                terms=[dict(label=k,value=json.dumps(v,sort_keys=True)[:2000]) for k,v in proposed.items()]
                approvals.append(dict(preview_only=True,id=d['interpretation_id'],kind='interpretation',task_id=None,data_scope=d['data_scope'],revision=d['revision'],fence_generation=None,
                    digest=digest(proposed),state='finishing' if d['disposition']=='adopted' else 'pending',summary=proposed['outcome'][:2000],terms=terms))
            elif p.startswith('requests/'):
                requests.append(dict(id=d['request_id'],data_scope=d['data_scope'],revision=d['revision'],state=d['state'],
                    intent_digest=digest(d['intent']),summary=d['intent']['text'][:2000],task_id=d.get('task_ref')))
            elif p.startswith('outbox/') and d['operation']=='admit_bundle' and isinstance(d.get('packet'),dict):
                packet=d['packet'];terms=[]
                for key in ('repository','ref','step_deadline_s','attempts'):
                    terms.append(dict(label=key,value=str(packet.get(key,''))[:2000]))
                for role,worker in packet.get('workers',{}).items():
                    terms.append(dict(label='worker:'+role,value=json.dumps(worker,sort_keys=True)[:2000]))
                for step,brief in packet.get('briefs',{}).items():terms.append(dict(label='brief:'+step,value=str(brief)[:2000]))
                approvals.append(dict(preview_only=True,id=d['operation_id'],kind='admission',task_id=d['task_id'],data_scope=d['data_scope'],revision=d['revision'],fence_generation=d['fence_generation'],
                    digest=d['bundle_digest'],state=d['state'],summary=str(packet.get('class',''))+' work card',terms=terms))
        return approvals,requests

    def _observe(self,kind,scope,query,tasks,admissions,now):
        if self.observer is None:return unknown('not_configured')
        try:
            observed=self.observer.read(kind,scope,query,tasks,admissions)
            now=self.clock()  # Observation may have been stamped during the read.
            if type(observed) is not Observation or observed.scope!=scope or observed.query_digest!=query:
                return unknown('binding_mismatch')
            if not isinstance(observed.version,str) or not _ID.fullmatch(observed.version):return unknown('invalid_observation')
            at=instant(observed.observed_at);until=instant(observed.expires_at)
            if at>now or until<=at or until-at>timedelta(seconds=60):return unknown('invalid_observation')
            if until<=now:return dict(unknown('expired'),state='stale',observed_at=observed.observed_at,expires_at=observed.expires_at)
            if observed.coverage not in ('unspecified','current_delegation_rows','current_desired_controls','effect_origins','publication_evidence'):return unknown('invalid_observation')
            if (type(observed.coverage_details) is not tuple or len(observed.coverage_details)>8
                    or any(set(d)!={'origin','state','reason'} or d['origin'] not in ('host_delegation','publisher','pre_receipt','journal_quality')
                        or d['state'] not in ('observed','unknown','not_indexed') or not _ID.fullmatch(d['reason']) for d in observed.coverage_details)):
                return unknown('invalid_observation')
            if type(observed.records) is not tuple or len(observed.records)>200:return unknown('invalid_observation')
            validator=Draft202012Validator(schema('seat-health')['$defs'][kind])
            rows=[];seen=set()
            for record in observed.records:
                if list(validator.iter_errors(record)) or record['data_scope'] not in scope.read_scopes or record['id'] in seen:
                    return unknown('invalid_observation')
                seen.add(record['id']);rows.append(copy.deepcopy(record))
            return dict(coverage_details=copy.deepcopy(list(observed.coverage_details)),coverage=observed.coverage,state='observed',reason='trusted_observer',version=observed.version,observed_at=observed.observed_at,
                        expires_at=observed.expires_at,records=rows)
        except Exception:return unknown('unavailable')

    @staticmethod
    def _joins(sources,tasks,admissions,now,scope):
        amap={a.operation_id:asdict(a) for a in admissions};tmap={t.task_id:t for t in tasks}
        attempts=sources['attempts']
        for row in attempts['records']:
            if {k:row[k] for k in AdmissionAnchor.__dataclass_fields__}!=amap.get(row['operation_id']):
                sources['attempts']=unknown('join_mismatch');break
        known={r['id']:r for r in sources['attempts']['records']}
        for row in sources['effects']['records']:
            if row.get('origin')=='publisher':
                t=tmap.get(row['task_id'])
                if t is None or row['data_scope']!=t.data_scope:sources['effects']=unknown('join_mismatch');break
                continue
            a=known.get(row['attempt_id'])
            if a is None or row['task_id']!=a['task_id'] or row['admission_id']!=a['operation_id'] or row['data_scope']!=a['data_scope'] or (row['state']=='applied' and (not row['receipt_ref'] or row['receipt_ref']['id']!=row['id'])):
                sources['effects']=unknown('join_mismatch');break
        for row in sources['quality']['records']:
            if row.get('origin')=='publication':
                t=tmap.get(row['task_id'])
                if t is None or row['data_scope']!=t.data_scope:sources['quality']=unknown('join_mismatch');break
                continue
            t=tmap.get(row['task_id'])
            if (t is None or row['data_scope']!=t.data_scope or row['task_revision']>t.revision
                    or row['fence_generation']>t.fence_generation
                    or row['artifact_digest'] not in dict(t.artifact_sets).get(row['artifact_set_digest'],())):
                sources['quality']=unknown('join_mismatch');break
            if ((row['checks']=='passed' and (not row['test_refs'] or not row['test_environment_digest']))
                    or (row['verdict']=='approved' and (not row['author_ref'] or not row['reviewer_ref'] or row['author_ref']==row['reviewer_ref'] or row['blocking_findings']>0))):
                sources['quality']=unknown('invalid_evidence');break
        for row in sources['questions']['records']:
            t=tmap.get(row['task_id'])
            if t is None or row['task_revision']!=t.revision or row['fence_generation']!=t.fence_generation or row['data_scope']!=t.data_scope or row['intent_digest']!=t.intent_digest:
                sources['questions']=unknown('join_mismatch');break
        if any(not t.ancestry_complete for t in tasks):sources['controls']=unknown('ancestry_unavailable')
        subtree_scopes={(t.task_id,t.data_scope) for t in tasks}
        subtree_scopes.update((a.task_id,a.data_scope) for t in tasks for a in t.ancestors)
        for row in sources['controls']['records']:
            if row['scope_kind']=='installation' and row['scope_id']!=scope.installation:
                sources['controls']=unknown('join_mismatch');break
            if row['scope_kind']=='subtree' and (row['scope_id'],row['data_scope']) not in subtree_scopes:
                sources['controls']=unknown('join_mismatch');break
            if row['scope_kind']=='task' and (row['scope_id'] not in tmap or row['data_scope']!=tmap[row['scope_id']].data_scope):
                sources['controls']=unknown('join_mismatch');break
        for row in sources['seats']['records']:
            fresh=True
            for evidence in row['evidence'].values():
                try:
                    if evidence is None or not instant(evidence['observed_at'])<=now<instant(evidence['expires_at']):fresh=False
                except (TypeError,ValueError):fresh=False
            try:
                if not 0<=(now-instant(row['observed_at'])).total_seconds()<=10:fresh=False
            except (TypeError,ValueError):fresh=False
            if not row['configured']:state='not configured'
            elif row['paused'] is True:state='paused/blocked'
            elif not fresh:state='unknown/stale'
            elif row['connected'] is False:state='offline'
            elif row['provider']=='failed' or row['quota']=='failed':state='paused/blocked'
            elif any(row[k] is not True for k in ('enrolled','qualified','control_probe','connected')) or row['paused'] is None or row['capacity'] is None or row['enrollment_ref'] is None or row['qualification_ref'] is None:state='unknown/stale'
            elif row['capacity']==0:state='busy'
            else:state='ready'
            row['availability']=state

    @staticmethod
    def _page(items,limit,cursor,snapshot,context):
        index=0
        if cursor:
            try:
                if len(cursor)>2048:raise ValueError()
                obj=json.loads(base64.urlsafe_b64decode(cursor.encode()))
                if set(obj)!= {'snapshot','context','index'} or obj['snapshot']!=snapshot or obj['context']!=context:raise Changed('snapshot_changed')
                index=obj['index']
                if type(index) is not int or not 0<=index<=len(items):raise ValueError()
            except Changed:raise
            except Exception:raise ValueError('invalid cursor') from None
        next_index=index+limit
        nxt=None if next_index>=len(items) else base64.urlsafe_b64encode(json.dumps(dict(snapshot=snapshot,context=context,index=next_index),separators=(',',':')).encode()).decode()
        return dict(items=items[index:next_index],next_cursor=nxt)

    @staticmethod
    def _trace(relevant,events):
        records=[]
        for path,d in sorted(relevant.items()):
            kind=path.split('/')[0]
            if kind=='outbox':continue
            summary=d.get('content') or d.get('outcome') or (d.get('intent') or {}).get('text') or (d.get('proposed') or {}).get('outcome') or ''
            records.append(dict(kind=kind,id=Path(path).stem,revision=d.get('revision'),summary=str(summary)[:2000],classification='observed_record',refs=[]))
            if kind=='tasks':
                for field in ('assignments','artifact_sets','reviews','acceptances'):
                    for n,row in enumerate(d[field]):
                        refs=[reference(v) for k,v in row.items() if k.endswith('_ref') and isinstance(v,dict)]
                        refs+= [reference(v) for v in row.get('artifacts',[])]+[reference(v) for v in row.get('review_refs',[])]
                        # Explicit metadata whitelist; never runtime credentials or raw arbitrary fields.
                        keys=('role','seat','effective_from_at','effective_to_at','digest','review_id','reviewed_set_digest','verdict','status','artifact_set_digest','at','actor_seat','submitted_by','authored_by','reviewer','by','task_revision','applicable_to_current','no_verdict','from_revision','to_revision','command_id','input_digest','interpretation_ref')
                        summary=json.dumps({k:row[k] for k in keys if k in row},sort_keys=True)
                        records.append(dict(kind=field,id=f"{d['task_id']}:{field}:{n}",revision=d['revision'],summary=summary[:2000],classification='actor_report' if field in ('artifact_sets','reviews') else 'observed_record',refs=refs))
        timeline=[dict(id=e['command_id'],kind=e['kind'],actor=e['actor_seat'],origin=e['origin'],recorded_at=e['recorded_at'],
            event_at=e.get('event_at'),classification='actor_report' if e['kind'] in ('task.transition','request.answer') else 'observed_record',receipt_id=e['receipt_id']) for e in events]
        return records,timeline

    def read(self,token,*,task_id=None,limit=20,cursor=None):
        if type(limit) is not int or not 1<=limit<=100:raise ValueError('invalid limit')
        if task_id is not None and (not isinstance(task_id,str) or not _TID.fullmatch(task_id)):raise ValueError('invalid task')
        scope,binding=self._scope(token);snapshot=self._collect(scope,task_id)
        if snapshot is None:return None
        docs,tasks,relevant,events,version=snapshot
        operations,admissions=self._operations(docs,tasks,relevant)
        approvals,requests=self._inbox(relevant)
        ancestry=self._ancestry(docs,tasks)
        anchors=tuple(TaskAnchor(t['task_id'],t['revision'],t['fence_generation'],t.get('interpretation_ref'),t['data_scope'],digest((docs.get('requests/'+t['request_ref']+'.json') or {}).get('intent')),tuple((a['digest'],tuple(ref['digest'] for ref in a['artifacts'])) for a in t['artifact_sets']),*ancestry[t['task_id']],assignments(docs,t)) for t in sorted(tasks.values(),key=lambda x:x['task_id']))
        query=digest(dict(scope=asdict(scope),tasks=[asdict(t) for t in anchors],admissions=[asdict(a) for a in admissions],task_id=task_id,version=version))
        now=self.clock()
        if now.utcoffset() is None:raise Unavailable('clock_unavailable')
        sources={k:self._observe(k,scope,query,anchors,admissions,now) for k in KINDS}
        self._joins(sources,anchors,admissions,now,scope)
        if self._scope(token)!=(scope,binding):raise PermissionError('scope unavailable')
        again=self._collect(scope,task_id)
        if again is None or again[-1]!=version:raise Changed('snapshot_changed')
        # External observations can expire while other sources are read. Never refresh their timestamps.
        finished=self.clock()
        for k,v in list(sources.items()):
            if v['state']=='observed' and instant(v['expires_at'])<=finished:sources[k]=dict(unknown('expired'),state='stale')
        self._joins(sources,anchors,admissions,finished,scope)
        readiness_expiry=[instant(e['expires_at']) for row in sources['seats']['records'] if row['availability']=='ready' for e in row['evidence'].values()]
        readiness_expiry += [instant(row['observed_at'])+timedelta(seconds=10) for row in sources['seats']['records'] if row['availability']=='ready']
        ttl=min(readiness_expiry+[finished+timedelta(seconds=10)]+[instant(v['expires_at']) for v in sources.values() if v['state']=='observed'])
        snap=digest(dict(journal=version,query=query,observations={k:{f:v[f] for f in ('state','version','records','coverage','coverage_details')} for k,v in sources.items()}))
        context=None
        if cursor:
            try:context=json.loads(base64.urlsafe_b64decode(cursor.encode()))['context']
            except Exception:raise ValueError('invalid cursor') from None
            allowed={'tasks','operations','approvals','requests'} if task_id is None else {'operations','approvals','requests','records:'+task_id,'trace:'+task_id}
            if context not in allowed:raise ValueError('invalid cursor')
        def page(items,name):return self._page(items,limit,cursor if context==name else None,snap,name)
        result=dict(approvals=page(approvals,'approvals'),requests=page(requests,'requests'),schema='minimoi.agent-work.'+('trace' if task_id else 'board')+'/2',scope=asdict(scope),produced_at=finished.isoformat(),fresh_until=ttl.isoformat(),snapshot=snap,
            complete=all(v['state']=='observed' and all(d['state']=='observed' for d in v['coverage_details']) for v in sources.values()),tasks=page([self._task(t) for t in sorted(tasks.values(),key=lambda x:x['task_id'])],'tasks'),journal_operations=page(operations,'operations'),sources=sources)
        if task_id:
            records,timeline=self._trace(relevant,events)
            result['trace']=dict(task_id=task_id,records=page(records,'records:'+task_id),events=page(timeline,'trace:'+task_id))
        result=clean(result);result['scope']['read_scopes']=list(result['scope']['read_scopes'])
        validator=Draft202012Validator(schema('trace' if task_id else 'board'))
        if list(validator.iter_errors(result)):raise Unavailable('projection_invalid')
        if self._scope(token)!=(scope,binding):raise PermissionError('scope unavailable')
        if self.clock()>=ttl:raise Unavailable('projection_expired')
        return result
