"""Receipt/evidence observations. Required configuration is trusted, not ingress."""
from dataclasses import dataclass,asdict
from datetime import datetime,timedelta
import hashlib
import json
import re
from core.canonical_json import digest
from core.agent_publisher.contracts import Publication,Identity,validate_quality
from core.agent_publisher.retained import encoded,decode_quality,verify_quality_binding,verify_producer
from core.minimoi_actions.receipts import EffectIntent
from core.minimoi_actions.grants import _decode
from core.minimoi_actions.enrollment import Subject
from .agent_work_retained import PassiveRetained,strict
from .agent_work_sources import Observation
from .agent_work_journal import Unavailable


def need(ok,code='publication_binding'):
    if not ok:raise Unavailable(code)


@dataclass(frozen=True)
class Candidate:
    publication: Publication
    author_id: str
    reviewer_ids: tuple[str,...]
    # Optional exact canonical selectors; legacy three-argument construction
    # remains valid, but cannot claim canonical pre-receipt discovery coverage.
    test_id: str | None = None
    original_author_id: str | None = None


@dataclass(frozen=True)
class ReadPolicy:
    version: str
    required_checks: tuple[str,...]
    different_family: bool
    different_failure_domain: bool
    # role, expected qualification profile, exact runtime digest
    requirements: tuple[tuple[str,str,str],...]
    target_kind: str

    def __post_init__(self):
        need(type(self.different_family) is bool and type(self.different_failure_domain) is bool
            and self.target_kind in ('push','pull_request','other') and type(self.required_checks) is tuple
            and 0<len(self.required_checks)<=64 and len(set(self.required_checks))==len(self.required_checks)
            and type(self.requirements) is tuple and len(self.requirements)==3
            and {r[0] for r in self.requirements}=={'author','test','review'},'read_policy')


class PublicationObserver:
    def __init__(self,base,*,retained_root,candidates,policy):
        if not callable(candidates) or not callable(policy):raise ValueError('trusted candidate and policy sources required')
        self.base=base;self.pin=base.pin;self.root=retained_root;self.candidates=candidates;self.policy=policy

    def read(self,kind,scope,query_digest,tasks,admissions):
        if kind!='effects':return self._read(kind,scope,query_digest,tasks,admissions)
        try:return self._read(kind,scope,query_digest,tasks,admissions)
        except Exception:
            # A bad publisher candidate cannot silently erase independently
            # verified host effects; coverage explicitly holds that origin.
            need(len(tasks)<=100 and len(admissions)<=100,'observation_bounds')
            details=[dict(origin='publisher',state='unknown',reason='publisher_provenance_unavailable'),
                     dict(origin='pre_receipt',state='unknown',reason='candidate_discovery_unavailable')]
            try:
                rows=self._host(scope,query_digest,tasks,admissions)
                details.append(dict(origin='host_delegation',state='observed',reason='current_delegation_effects'))
            except Exception:
                rows=[];details.append(dict(origin='host_delegation',state='unknown',reason='host_provenance_unavailable'))
            with self.pin.transaction(scope) as cur:
                cur.execute('SELECT clock_timestamp()');stamp=cur.fetchone()[0]
            return Observation(scope,query_digest,digest(dict(rows=rows,coverage=details)),stamp.isoformat(),
                (stamp+timedelta(seconds=5)).isoformat(),tuple(rows),'effect_origins',tuple(details))

    def _read(self,kind,scope,query_digest,tasks,admissions):
        if kind not in ('effects','quality'):return self.base.read(kind,scope,query_digest,tasks,admissions)
        need(len(tasks)<=100 and len(admissions)<=100,'observation_bounds')
        tmap={t.task_id:t for t in tasks};selected=tuple(self.candidates(scope,tasks))
        need(len(selected)<=100 and all(type(c) is Candidate and type(c.publication) is Publication for c in selected),'candidate_bounds')
        need(len({c.publication.operation_id for c in selected})==len(selected),'candidate_ambiguous')
        for c in selected:self._scope(c.publication,scope,tmap)
        kept=PassiveRetained(self.root);details=[];rows=[];expiries=[];final_checks=[]
        with self.pin.transaction(scope) as cur:
            receipts=self._receipts(cur,scope,tmap)
            # Candidate-first: bad retained provenance never vanishes behind SQL filters.
            operations={};publications={c.publication.operation_id:c for c in selected}
            for row in receipts:
                doc=strict(kept.resolve((scope.principal,scope.environment),'operation',row['operation_id']))
                pub=self._publication(doc['publication']);self._scope(pub,scope,tmap)
                need(pub.operation_id==row['operation_id'])
                self._receipt(row,doc,pub,scope)
                operations[pub.operation_id]=(row,doc,pub)
                if pub.operation_id in publications:need(publications[pub.operation_id].publication==pub)
                elif kind=='quality':
                    evidence=decode_quality(kept.resolve(pub.scope[:2],'quality',pub.quality_ref))
                    publications[pub.operation_id]=Candidate(pub,evidence.author.session,tuple(r.reviewer.session for r in evidence.reviews))
            need(len(set(publications)|set(operations))<=100,'candidate_bounds')
            if kind=='effects':
                for op,(r,doc,pub) in operations.items():
                    target_policy=self.policy(pub,tmap[pub.task_id]);need(type(target_policy) is ReadPolicy,'target_policy')
                    rows.append(dict(origin='publisher',id=r['receipt_id'],operation_id=op,task_id=pub.task_id,
                        data_scope=tmap[pub.task_id].data_scope,state={'verified':'applied','cancelled':'canceled'}.get(r['state'],r['state']),
                        target_kind=target_policy.target_kind,publication_digest=pub.request.arguments_sha256,artifact_digest=pub.artifact_sha256,
                        quality_ref=pub.quality_ref,control_version=pub.control_version,target_ref=pub.target,
                        receipt_ref=dict(store='mc_action_receipts',id=r['receipt_id'],edition=None,digest=r['request_digest'])))
                details.append(dict(origin='publisher',state='observed',reason='receipted_publications'))
            else:
                for candidate in publications.values():
                    row,expiry,check=self._quality(cur,kept,scope,candidate,tmap[candidate.publication.task_id]);rows.append(row);final_checks.append((row,check))
                    if expiry is not None:expiries.append(expiry)
                details.append(dict(origin='publisher',state='observed',reason='exact_publication_candidates'))
                details.append(dict(origin='journal_quality',state='unknown',reason='not_authenticated_by_this_adapter'))
            # Revalidate receipts after immutable file reads without claiming a
            # cross-store transaction. Version/time bounds detect concurrent work.
            need(self._receipts(cur,scope,tmap)==receipts,'receipt_changed')
            need(tuple(self.candidates(scope,tasks))==selected,'candidate_changed')
            # All candidate/file reads and configuration callbacks are finished
            # before the final identity pass, including earlier candidates.
            policies=[self.policy(check[0].publication,check[1]) for _,check in final_checks]
            for (row,(candidate,task,policy,tracked)),latest_policy in zip(final_checks,policies):
                current=row['current_evidence_eligibility']=='qualified' and latest_policy==policy
                for who,role,previous,historical in tracked:
                    actual,eligible,expiry=self._identity(cur,scope,candidate.publication,who,role,task,policy,historical=historical)
                    need(actual==previous,'evidence_identity_changed')
                    if not historical:
                        current=current and eligible
                        if expiry is not None:expiries.append(expiry)
                row['current_evidence_eligibility']='qualified' if current else 'invalidated'
            cur.execute('SELECT clock_timestamp()');stamp=cur.fetchone()[0]
        if kind=='effects':
            try:
                host=self._host(scope,query_digest,tasks,admissions)
                rows+=host
                details.append(dict(origin='host_delegation',state='observed',reason='current_delegation_effects'))
            except Exception:details.append(dict(origin='host_delegation',state='unknown',reason='host_provenance_unavailable'))
        from .agent_work_candidates import CanonicalCandidates
        details.append(dict(origin='pre_receipt',state='observed',reason='completed_canonical_candidates_current_epoch')
                       if type(self.candidates) is CanonicalCandidates else
                       dict(origin='pre_receipt',state='not_indexed',reason='candidate_writer_not_attached'))
        need(len(rows)<=200,'observation_bounds')
        need(self.pin(scope),'scope_unavailable')
        return Observation(scope,query_digest,digest(dict(rows=rows,coverage=details,candidates=[asdict(c) for c in selected])),
            stamp.isoformat(),min([stamp+timedelta(seconds=5),*expiries]).isoformat(),tuple(rows),
            'effect_origins' if kind=='effects' else 'publication_evidence',tuple(details))

    @staticmethod
    def _publication(d):return Publication(**{**d,'required_checks':tuple(d['required_checks'])})

    @staticmethod
    def _scope(pub,scope,tasks):
        need((pub.principal_id,pub.environment,pub.installation_id,pub.restore_epoch)==
             (scope.principal,scope.environment,scope.installation,scope.epoch))
        need(pub.task_id in tasks and tasks[pub.task_id].data_scope in scope.read_scopes)

    @staticmethod
    def _receipts(cur,scope,tasks):
        cur.execute('''WITH r AS (SELECT operation_id::text,receipt_id::text,work_id,state,request_digest,intent_digest,
            capability,capability_version,grant_id,proposal_id::text,actor_id,conversation_id,turn_id,policy_version,
            role_version,expected_target_version,verified_at,updated_at
            FROM guild.mc_action_receipts WHERE principal_id=%s AND environment=%s
            AND capability='artifact.publish' AND work_id=ANY(%s) ORDER BY operation_id LIMIT 101)
            SELECT row_to_json(r),CASE WHEN octet_length(g.definition::text)<=65536 THEN g.definition END,g.definition_digest,e.installation,e.environment,e.restore_epoch::text,
                c.intent_digest,c.grant_id::text
            FROM r LEFT JOIN guild.mc_action_grants g ON g.grant_id::text=r.grant_id AND g.principal_id=%s AND g.environment=%s
            LEFT JOIN guild.mc_grant_epochs e ON e.grant_id=g.grant_id
            LEFT JOIN guild.mc_action_grant_consumptions c ON c.principal_id=%s AND c.environment=%s
                AND c.operation_id::text=r.operation_id ORDER BY r.operation_id''',
            (scope.principal,scope.environment,sorted(tasks),scope.principal,scope.environment,scope.principal,scope.environment))
        data=cur.fetchall();need(len(data)<=100,'observation_bounds')
        return [dict(r,definition=g,definition_digest=gd,installation=i,environment=e,epoch=ep,consumed_intent=ci,consumed_grant=cg)
                for r,g,gd,i,e,ep,ci,cg in data]

    @staticmethod
    def _receipt(r,doc,pub,scope):
        need(r['work_id']==pub.task_id and r['request_digest']==pub.request.arguments_sha256 and r['capability_version']==1)
        need((r['installation'],r['environment'],r['epoch'])==(scope.installation,scope.environment,scope.epoch))
        need(doc['grant_id']==r['grant_id']==r['consumed_grant'] and r['consumed_intent']==r['intent_digest'])
        intent=EffectIntent(pub.operation_id,pub.request,grant_id=doc['grant_id'],proposal_id=doc['proposal_id'],expected_target_version=doc['target_version'])
        need(intent.digest==r['intent_digest'] and doc['proposal_id']==r['proposal_id'])
        context=doc['context']
        need(context['principal_id']==scope.principal and context['environment']==scope.environment and context['work_id']==pub.task_id)
        need(all(context[k]==r[k] for k in ('actor_id','conversation_id','turn_id','policy_version','role_version')))
        need(doc['target_version']==r['expected_target_version']==pub.target_version)
        grant=_decode(r['definition'])
        need(grant.digest==r['definition_digest'] and grant.grant_id==r['grant_id'] and
             (grant.principal_id,grant.environment,grant.work_id)==(scope.principal,scope.environment,pub.task_id))
        need((grant.capability,grant.capability_version,grant.conversation_id,grant.policy_version,grant.expected_target_version)==
             (r['capability'],r['capability_version'],r['conversation_id'],r['policy_version'],pub.target_version)
             and r['actor_id'] in grant.actor_ids and r['request_digest'] in grant.argument_digests
             and grant.proposal_id==r['proposal_id'],'publisher_grant_binding')
        need((r['state']=='verified')==(r['verified_at'] is not None))

    def _identity(self,cur,scope,pub,who,role,task,policy,*,historical=False):
        need(isinstance(who,Identity) and re.fullmatch('[0-9a-f-]{36}',who.session or '') is not None,'evidence_identity')
        enrollment_role={'author':'author','test':'executor','review':'reviewer'}[role]
        cur.execute('''SELECT CASE WHEN octet_length(e.subject::text)<=16384 THEN e.subject END,e.restore_epoch::text,e.expires_at,e.revoked_at,e.observation_only,
            CASE WHEN octet_length(q.subject::text)<=16384 THEN q.subject END,q.profile,q.runtime_digest,q.expires_at,q.revoked_at,q.observation_only,
            q.installation,q.environment,q.restore_epoch::text,clock_timestamp(),e.runtime_id,e.instance_id,e.session_key
            FROM guild.mc_runtime_enrollments e LEFT JOIN guild.mc_observed_qualifications q
              ON q.qualification_ref=e.subject->>'qualification_ref'
            WHERE e.credential_id=%s AND e.installation=%s AND e.environment=%s AND e.principal=%s
              AND e.task_id=%s AND e.role=%s''',
            (who.session,scope.installation,scope.environment,scope.principal,pub.task_id,enrollment_role))
        row=cur.fetchone();need(row is not None,'evidence_identity')
        s,epoch,expiry,revoked,observation,q,profile,runtime,qexpiry,qrevoked,qobs,qi,qe,qep,now,runtime_id,instance_id,session_key=row
        Subject(**s)
        need((s['runtime_id'],s['instance_id'],s['session_key'])==(runtime_id,instance_id,session_key),'evidence_identity')
        need((s['principal'],s['task_id'],s['role'],s['actor_id'],s['family'],s['failure_domain'])==
             (scope.principal,pub.task_id,enrollment_role,who.actor,who.family,who.failure_domain),'evidence_identity')
        if historical:return s,False,None
        anchors=[a for a in task.assignments if a.scheme=='publisher-assignment/1' and a.role==role
                 and a.assignment_ref==s['assignment_ref'] and a.seat==s['actor_id']]
        requirements=[(p,r) for rr,p,r in policy.requirements if rr==role]
        need(len(requirements)==1,'qualification_policy_missing')
        current=(epoch==scope.epoch and expiry>now and revoked is None and not observation and len(anchors)==1
            and s['policy_version']==policy.version and q==s and (profile,runtime)==requirements[0]
            and qexpiry is not None and qexpiry>now and qrevoked is None and qobs is False
            and (qi,qe,qep)==(scope.installation,scope.environment,scope.epoch))
        return s,current,min(expiry,qexpiry) if current else None

    def _quality(self,cur,kept,scope,candidate,task):
        pub=candidate.publication;policy=self.policy(pub,task)
        need(type(policy) is ReadPolicy and policy.required_checks==pub.required_checks,'quality_policy')
        verify_quality_binding(kept,pub);kept.get(pub.artifact_sha256)
        # Candidate author/review identities are trusted selectors; DB rows
        # establish identity. No worker verdict identity is accepted as authority.
        def identity(cid,role):
            cur.execute('SELECT CASE WHEN octet_length(subject::text)<=16384 THEN subject END FROM guild.mc_runtime_enrollments WHERE credential_id=%s',(cid,))
            r=cur.fetchone();need(r is not None,'evidence_identity');s=r[0]
            return Identity(s['actor_id'],cid,s['family'],s['failure_domain'])
        author=identity(candidate.author_id,'author')
        original=verify_producer(kept,pub,author)
        if candidate.original_author_id is not None:
            need(original.session==candidate.original_author_id,'candidate_original_author')
        author_subject,current,expiry=self._identity(cur,scope,pub,author,'author',task,policy)
        original_subject,_,_=self._identity(cur,scope,pub,original,'author',task,policy,historical=True)
        tracked=[(author,'author',author_subject,False),(original,'author',original_subject,True)];expiries=[]
        checks=[];reviews=[]
        # Missing refs are absence only, not corruption. capture_file reports
        # unavailable uniformly, so candidate caller must not treat IO failure as
        # missing. Exact references may be explicitly absent via bounded stat.
        if self._exists(kept,pub,'tests',pub.quality_ref):checks=strict(kept.resolve(pub.scope[:2],'tests',pub.quality_ref))
        need(type(checks) is list and len(checks)<=64,'quality_bounds')
        for cid in candidate.reviewer_ids:
            if self._exists(kept,pub,'review',[pub.quality_ref,cid]):reviews.append(strict(kept.resolve(pub.scope[:2],'review',[pub.quality_ref,cid])))
        need(len(candidate.reviewer_ids)==1 and len(reviews)<=1,'review_set')
        independent=True;check_results=[];review_results=[]
        for role,items in (('test',checks),('review',reviews)):
            for r in items:
                who=Identity(**r['runner' if role=='test' else 'reviewer'])
                if role=='review':need(who.session in candidate.reviewer_ids,'review_identity')
                elif candidate.test_id is not None:need(who.session==candidate.test_id,'candidate_test_identity')
                subject,eligible,expiry=self._identity(cur,scope,pub,who,role,task,policy);current=current and eligible
                tracked.append((who,role,subject,False))
                independent=independent and all((subject['runtime_id'],subject['instance_id'],subject['session_key'])!=
                    (o['runtime_id'],o['instance_id'],o['session_key']) and who.actor!=o['actor_id'] for o in (author_subject,original_subject))
                if policy.different_failure_domain:independent=independent and all(who.failure_domain!=o['failure_domain'] for o in (author_subject,original_subject))
                if role=='review' and policy.different_family:independent=independent and all(who.family!=o['family'] for o in (author_subject,original_subject))
                need(r['artifact_sha256']==pub.artifact_sha256,'quality_artifact')
                need(kept.resolve(pub.scope[:2],'delivery',[pub.request.arguments_sha256,asdict(who),role,pub.artifact_sha256])==
                    encoded(dict(publication=pub.request.arguments_sha256,artifact=pub.artifact_sha256,identity=asdict(who))),'quality_delivery')
                if role=='test':
                    need(set(r)=={'name','artifact_sha256','environment_sha256','log_sha256','command','exit_code','status','runner'}
                        and type(r['command']) is list and bool(r['command']) and all(type(c) is str and c for c in r['command'])
                        and type(r['name']) is str and r['name'] in policy.required_checks,'check_structure')
                    kept.get(r['log_sha256']);kept.get(r['environment_sha256'])
                    need(r['status'] in ('passed','failed','timed_out','output_limit','error') and (r['exit_code'] is None or type(r['exit_code']) is int),'check_status')
                    check_results.append(dict(name=r['name'],status=r['status'],exit_code=r['exit_code'],log_digest=r['log_sha256'],environment_digest=r['environment_sha256']))
                else:
                    need(set(r)=={'artifact_sha256','reviewer','verdict','blocking_findings','report_sha256'}
                        and type(r['blocking_findings']) is list and all(type(f) is str and f for f in r['blocking_findings']),'review_structure')
                    kept.get(r['report_sha256']);need(r['verdict'] in ('approved','rejected') and type(r['blocking_findings']) is list,'review_status')
                    review_results.append(dict(credential_id=who.session,verdict=r['verdict'],blocking_findings=len(r['blocking_findings']),report_digest=r['report_sha256']))
        if self._exists(kept,pub,'quality',pub.quality_ref):
            sealed=strict(kept.resolve(pub.scope[:2],'quality',pub.quality_ref))
            need(sealed==dict(reference=pub.quality_ref,principal_id=pub.principal_id,environment=pub.environment,task_id=pub.task_id,
                artifact_sha256=pub.artifact_sha256,author=asdict(author),checks=checks,reviews=reviews),'sealed_quality_mismatch')
        need(len({c['name'] for c in check_results})==len(check_results),'duplicate_check')
        passes=(set(c['name'] for c in check_results)==set(policy.required_checks) and all(c['status']=='passed' and c['exit_code']==0 for c in check_results))
        approved=(len(review_results)==1 and review_results[0]['verdict']=='approved' and review_results[0]['blocking_findings']==0)
        current=current and pub.control_version==f'{task.revision}:{task.fence_generation}' and bool(task.artifact_sets) and 'sha256:'+pub.artifact_sha256 in task.artifact_sets[-1][1]
        for who,role,previous,historical in tracked:
            actual,eligible,expiry=self._identity(cur,scope,pub,who,role,task,policy,historical=historical)
            need(actual==previous,'evidence_identity_changed')
            if not historical:
                current=current and eligible
                if expiry is not None:expiries.append(expiry)
        need(self.policy(pub,task)==policy,'quality_policy_changed')
        row=dict(origin='publication',id=pub.quality_ref,operation_id=pub.operation_id,task_id=pub.task_id,data_scope=task.data_scope,
            publication_digest=pub.request.arguments_sha256,artifact_digest=pub.artifact_sha256,checks=check_results,reviews=review_results,
            required_checks=list(policy.required_checks),independent=independent,quality_state='passed' if passes and approved and independent else 'not_passed',
            current_evidence_eligibility='qualified' if current else 'invalidated',dispatch_authorization='unknown',
            author_ref=candidate.author_id,original_author_ref=original.session)
        return row,min(expiries) if current and expiries else None,(candidate,task,policy,tracked)

    @staticmethod
    def _exists(kept,pub,kind,reference):
        import os,stat
        key=hashlib.sha256(encoded([pub.scope[:2],kind,reference])).hexdigest()
        # Only recognize ENOENT; corrupt, permission-denied or symlink held.
        try:info=os.lstat(kept.root/'references'/key)
        except FileNotFoundError:return False
        need(stat.S_ISREG(info.st_mode),'retained_reference');return True

    def _host(self,scope,query,tasks,admissions):
        attempts=self.base.read('attempts',scope,query,tasks,admissions).records
        amap={a['id']:a for a in attempts};out=[]
        def fetch(cur):
            cur.execute("""WITH r AS (SELECT operation_id::text,receipt_id::text,turn_id,work_id,conversation_id,
                actor_id,policy_version,state,intent_digest,grant_id,request_digest,capability,capability_version,
                proposal_id::text,expected_target_version,reservation_ids,verified_at,updated_at
                FROM guild.mc_action_receipts WHERE principal_id=%s AND environment=%s AND turn_id=ANY(%s)
                ORDER BY operation_id LIMIT 201)
                SELECT row_to_json(r),c.intent_digest,c.grant_id::text,e.installation,e.environment,e.restore_epoch::text,
                    CASE WHEN octet_length(g.definition::text)<=65536 THEN g.definition END,g.definition_digest
                FROM r LEFT JOIN guild.mc_action_grant_consumptions c ON c.principal_id=%s AND c.environment=%s AND c.operation_id::text=r.operation_id
                LEFT JOIN guild.mc_grant_epochs e ON e.grant_id=c.grant_id
                LEFT JOIN guild.mc_action_grants g ON g.grant_id=c.grant_id AND g.principal_id=%s AND g.environment=%s
                ORDER BY r.operation_id""",(scope.principal,scope.environment,sorted(amap),scope.principal,scope.environment,scope.principal,scope.environment))
            rows=cur.fetchall();need(len(rows)<=200,'observation_bounds');return rows
        with self.pin.transaction(scope) as cur:
            rows=fetch(cur)
            for r,ci,cg,i,e,ep,definition,gd in rows:
                a=amap[r['turn_id']]
                need(r['actor_id']==a['actor'] and r['work_id']==r['conversation_id']==a['card_id'] and r['intent_digest']==ci and r['grant_id']==cg
                    and (i,e,ep)==(scope.installation,scope.environment,scope.epoch),'host_effect_binding')
                grant=_decode(definition)
                need(grant.digest==gd and grant.grant_id==cg and
                    (grant.principal_id,grant.environment,grant.work_id,grant.conversation_id)==
                    (scope.principal,scope.environment,a['card_id'],a['card_id']) and r['actor_id'] in grant.actor_ids
                    and (grant.policy_version,grant.capability,grant.capability_version)==
                    (r['policy_version'],r['capability'],r['capability_version']) and r['request_digest'] in grant.argument_digests,'host_grant_binding')
                expected=hashlib.sha256(json.dumps([r['capability'],r['capability_version'],r['request_digest'],r['grant_id'],
                    r['proposal_id'],r['expected_target_version'],sorted(r['reservation_ids'])],separators=(',',':')).encode()).hexdigest()
                need(expected==r['intent_digest'] and (r['state']=='verified')==(r['verified_at'] is not None),'host_receipt_binding')
                out.append(dict(origin='host_delegation',id=r['receipt_id'],operation_id=r['operation_id'],task_id=a['task_id'],admission_id=a['operation_id'],
                    attempt_id=r['turn_id'],data_scope=a['data_scope'],state={'verified':'applied','cancelled':'canceled'}.get(r['state'],r['state']),target_kind='other',
                    receipt_ref=dict(store='mc_action_receipts',id=r['receipt_id'],edition=None,digest=r['request_digest'])))
            need(fetch(cur)==rows,'host_receipt_changed')
        need(self.base.read('attempts',scope,query,tasks,admissions).records==attempts,'host_attempt_changed')
        return out
