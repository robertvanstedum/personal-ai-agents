"""Installed candidate-gated evidence entry points; trusted service use only.

No worker identity assertions or publication dispatch. Participant tokens arrive
from the existing authenticated enrollment path. The concrete canonical writer
must be installed; an absent dependency prevents construction, never skips gates.
"""
import json
from core.agent_publisher.retained import EvidenceBroker,verify_producer
from .installation import need


class InstalledBroker:
    def __init__(self,installation,service,authority,checks,*,broker_token,broker_binding_id):
        from services.partnership_tasks.publication_candidates import PublicationCandidates,SCHEMA
        need(installation.config['candidate_contract']==SCHEMA,'candidate_contract')
        need(callable(getattr(authority,'_controls',None)),'current_control_authority_required')
        self._installation=installation
        self._authority=authority
        self._broker=EvidenceBroker(authority.kept,authority.resolve,checks)
        self._writer=PublicationCandidates(service,authority,broker_token=broker_token,broker_binding_id=broker_binding_id)

    def submit(self,token,pub,artifact):
        self._installation.unchanged()
        return self._broker.submit(token,pub,artifact)

    def deliver(self,token,role,pub):
        self._installation.unchanged()
        return self._broker.deliver(token,role,pub)

    def adopt(self,token,pub,*,report):
        self._installation.unchanged()
        return self._broker.adopt(token,pub,report=report)

    def candidate(self,pub,*,author_token,test_token,review_tokens):
        return CandidateSession(self,pub,author_token,test_token,review_tokens)


class CandidateSession:
    """One exact immutable selection. Never retry by changing operation identity."""
    def __init__(self,owner,pub,author_token,test_token,review_tokens):
        from services.partnership_tasks.publication_candidates import command_bytes
        need(type(review_tokens) is tuple and len(review_tokens)==1,'reviewer_selection')
        self._owner=owner;self._pub=pub
        self._author=author_token;self._test=test_token;self._reviews=review_tokens
        author=owner._authority.resolve(author_token,'author',pub)
        test=owner._authority.resolve(test_token,'test',pub)
        reviews=tuple(owner._authority.resolve(t,'review',pub) for t in review_tokens)
        original=verify_producer(owner._authority.kept,pub,author)
        self._identities=(author,test,reviews)
        self._raw=command_bytes(pub,data_scope=owner._installation.config['data_scope'],author_id=author.session,
            test_id=test.session,reviewer_ids=tuple(r.session for r in reviews),original_author_id=original.session)
        self._command=json.loads(self._raw)['command_id']
        self._receipt=None
        self._gate()

    def _gate(self):
        owner=self._owner;pub=self._pub;owner._installation.unchanged()
        result=owner._writer.record(self._raw,author_token=self._author,test_token=self._test,review_tokens=self._reviews)
        need(result.get('outcome')=='accepted' and result.get('command_id')==self._command
             and isinstance(result.get('receipt_id'),str) and result['receipt_id'],'candidate_not_committed')
        if self._receipt is not None:need(result['receipt_id']==self._receipt,'candidate_receipt_changed')
        self._receipt=result['receipt_id']
        a=owner._authority
        # Receipt replay is observation only. Current execution/control admission
        # is separate, using the actual publisher authority's borrowed guard.
        with a.transaction() as conn:
            policy=a._policy(conn,pub,'execute')
            a._controls(conn,pub)
            snapshots=(a.token_snapshot(conn,pub,a.credentials('execute'),'publisher',policy,'execute'),
                a.token_snapshot(conn,pub,self._author,'author',policy,'execute'),
                a.token_snapshot(conn,pub,self._test,'test',policy,'execute'),
                *(a.token_snapshot(conn,pub,t,'review',policy,'execute') for t in self._reviews))
            publisher=snapshots[0].identity
            current=(snapshots[1].identity,snapshots[2].identity,tuple(s.identity for s in snapshots[3:]))
            from core.minimoi_actions.scoped_control import ScopedControls,ExecutionScope
            for who in (current[0],current[1],*current[2]):
                # _controls already covers complete canonical task ancestry;
                # also honor each evidence participant's own seat Stop.
                ScopedControls().check(conn,a.pin,ExecutionScope(pub.principal_id,pub.task_id,who.actor,()))
            ids=tuple(who.session for who in (publisher,current[0],current[1],*current[2]))
            with conn.cursor() as cur:
                # All rows were authenticated and locked above. Time can still
                # advance during later checks: compare the entire selected set
                # with one final DB timestamp, after all potential lock waits.
                cur.execute('''SELECT e.credential_id::text,e.expires_at,q.expires_at
                    FROM guild.mc_runtime_enrollments e JOIN guild.mc_observed_qualifications q
                      ON q.qualification_ref=e.subject->>'qualification_ref'
                     AND q.installation=e.installation AND q.environment=e.environment
                     AND q.restore_epoch=e.restore_epoch AND q.subject=e.subject
                    WHERE e.credential_id=ANY(%s::uuid[]) AND e.installation=%s AND e.environment=%s
                      AND e.restore_epoch=%s AND e.principal=%s AND e.task_id=%s
                      AND e.revoked_at IS NULL AND q.revoked_at IS NULL''',
                    (list(ids),pub.installation_id,pub.environment,pub.restore_epoch,pub.principal_id,pub.task_id))
                rows=cur.fetchall();cur.execute('SELECT clock_timestamp()');now=cur.fetchone()[0]
                need(len(rows)==len(ids) and {row[0] for row in rows}==set(ids)
                     and all(row[1]>now and row[2]>now for row in rows)
                     and all(limit>now for s in snapshots for limit in
                         (s.enrollment.credential_expires_at,s.enrollment.parent_expires_at,
                          s.binding_expires_at,s.qualification_expires_at) if limit is not None),
                     'candidate_authority_expired')
        need(current==self._identities,'candidate_identity_changed')
        return result

    def tests(self):
        self._gate();result=self._owner._broker.tests(self._test,self._pub);self._gate();return result

    def review(self,*,verdict,blocking_findings,report):
        # With a reviewer seat installed, only its retained launch gives a verdict.
        need('review_runner' not in self._owner._installation.config,'review_launch_required')
        return self._review_launched(verdict=verdict,blocking_findings=blocking_findings,report=report)

    def _review_launched(self,*,verdict,blocking_findings,report):
        """record_review_launch only."""
        self._gate()
        result=self._owner._broker.review(self._reviews[0],self._pub,verdict=verdict,blocking_findings=blocking_findings,report=report)
        self._gate();return result

    def seal(self):
        self._gate()
        result=self._owner._broker.seal(self._pub,author_token=self._author,review_tokens=self._reviews)
        self._gate();return result
