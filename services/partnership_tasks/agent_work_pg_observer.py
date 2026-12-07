"""Bounded current delegation/control observations; never dispatch authority."""
from dataclasses import asdict
from datetime import timedelta
import json
from datetime import datetime
from core.minimoi_actions.grants import _decode
from core.canonical_json import digest
from core.mc_delegation_dispatcher.snapshot import OWNED,TERMINAL
from .agent_work_journal import Unavailable
from .agent_work_sources import Observation


class PostgresObserver:
    def __init__(self,pin,*,installation_visibility):
        if not callable(installation_visibility):raise ValueError('trusted installation visibility required')
        self.pin=pin;self.installation_visibility=installation_visibility

    def read(self,kind,scope,query_digest,tasks,admissions):
        if kind not in ('attempts','controls'):raise Unavailable('source_not_supported')
        if len(tasks)>200 or len(admissions)>200:raise Unavailable('observation_bounds')
        if any(t.data_scope not in scope.read_scopes for t in tasks):raise Unavailable('scope_unavailable')
        with self.pin.transaction(scope) as cur:
            if kind=='attempts':rows,stamp=self._attempts(cur,scope,tasks,admissions)
            else:rows,stamp=self._controls(cur,scope,tasks)
            # DB timestamp reflects this read; never refresh historical gate evidence.
            coverage='current_delegation_rows' if kind=='attempts' else 'current_desired_controls'
            version=digest(dict(scope=asdict(scope),query=query_digest,coverage=coverage,rows=rows))
            observed=Observation(scope,query_digest,version,stamp.isoformat(),
                (stamp+timedelta(seconds=5)).isoformat(),tuple(rows),coverage)
        return observed

    @staticmethod
    def _attempts(cur,scope,tasks,admissions):
        tmap={t.task_id:t for t in tasks}
        if (len({a.operation_id for a in admissions})!=len(admissions)
                or len({a.card_id for a in admissions})!=len(admissions)):
            raise Unavailable('admission_ambiguous')
        for a in admissions:
            if a.task_id not in tmap or a.data_scope!=tmap[a.task_id].data_scope:raise Unavailable('scope_unavailable')
        # LEFT joins retain mismatched candidates for whole-category refusal.
        cur.execute('''WITH anchors AS (
            SELECT * FROM jsonb_to_recordset(%s::jsonb) AS a(operation_id text,task_id text,
                card_id text,bundle_digest text,fence_generation bigint,data_scope text)
        ), candidates AS (
            SELECT a.operation_id,a.task_id,a.card_id,a.bundle_digest,a.fence_generation,a.data_scope,
                o.kind,o.applied,o.task_id AS actual_task,o.digest,o.card_id AS actual_card,o.fence,
                d.request_id::text,d.generation,d.actor,d.state,d.cancel_requested,
                COALESCE(d.lease_until<=clock_timestamp(),true) AS lease_over,d.started_at,d.heartbeat_at,d.progress_at,
                g.grant_id::text,e.installation,e.environment,e.restore_epoch::text,
                CASE WHEN octet_length(g.definition::text)<=65536 THEN g.definition END AS definition,
                g.definition_digest,g.expires_at,g.max_operations
            FROM anchors a
            LEFT JOIN guild.mc_task_operations o ON o.principal=%s AND o.environment=%s AND o.operation_id=a.operation_id
            LEFT JOIN guild.mc_delegations d ON d.principal_id=%s AND d.environment=%s AND d.card_id=a.card_id
            LEFT JOIN guild.mc_action_grants g ON g.grant_id=d.grant_id AND g.principal_id=d.principal_id AND g.environment=d.environment
            LEFT JOIN guild.mc_grant_epochs e ON e.grant_id=g.grant_id
            ORDER BY a.operation_id,d.request_id LIMIT 201
        ) SELECT clock_timestamp(),row_to_json(candidates) FROM candidates
        UNION ALL SELECT clock_timestamp(),NULL WHERE NOT EXISTS(SELECT 1 FROM candidates)''',
            (json.dumps([asdict(a) for a in admissions]),scope.principal,scope.environment,scope.principal,scope.environment))
        records=cur.fetchall()
        stamp=records[0][0]
        records=[r for _,r in records if r is not None]
        if len(records)>200:raise Unavailable('observation_bounds')
        out=[]
        for r in records:
            if r['kind'] is None:
                if r['request_id'] is not None:raise Unavailable('admission_unbound')
                continue
            if r['kind']!='admit_bundle':raise Unavailable('admission_unbound')
            if not r['applied']:
                if any(r[actual] is not None and r[actual]!=r[expected] for actual,expected in
                       (('actual_task','task_id'),('digest','bundle_digest'),('actual_card','card_id'),('fence','fence_generation'))):
                    raise Unavailable('admission_unbound')
                if r['request_id'] is not None:raise Unavailable('admission_unbound')
                continue
            if (r['kind']!='admit_bundle' or r['actual_task']!=r['task_id'] or r['digest']!=r['bundle_digest']
                    or r['actual_card']!=r['card_id'] or r['fence']!=r['fence_generation'] or r['request_id'] is None
                    or r['grant_id'] is None or (r['installation'],r['environment'],r['restore_epoch'])!=(scope.installation,scope.environment,scope.epoch)):
                raise Unavailable('admission_unbound')
            try:grant=_decode(r['definition'])
            except Exception:raise Unavailable('grant_binding_invalid') from None
            if (grant.digest!=r['definition_digest'] or grant.grant_id!=r['grant_id']
                    or (grant.principal_id,grant.environment,grant.work_id)!=(scope.principal,scope.environment,r['card_id'])
                    or grant.expires_at!=datetime.fromisoformat(r['expires_at']) or grant.max_operations!=r['max_operations']):
                raise Unavailable('grant_binding_invalid')
            row={k:r[k] for k in ('operation_id','task_id','card_id','bundle_digest','fence_generation','data_scope')}
            # As the dispatcher's own board shows it: work whose lease is over is not running, whatever its row still says.
            state='lapsed' if r['state'] in OWNED and r['lease_over'] else r['state']
            row.update(id=r['request_id'],generation=r['generation'],actor=r['actor'],state=state,
                reason='stop_requested' if r['cancel_requested'] and state not in TERMINAL else state,
                generation_semantics='current_delegation_lease_generation',accepted_semantics='durable_admission',
                observed_start=r['started_at'],heartbeat_at=r['heartbeat_at'],progress_at=r['progress_at'],accepted=True,
                receipt_ref=dict(store='mc_task_operations',id=r['operation_id'],edition=None,digest=r['bundle_digest']))
            out.append(row)
        return out,stamp

    def _controls(self,cur,scope,tasks):
        if any(not t.ancestry_complete for t in tasks):raise Unavailable('ancestry_unavailable')
        visibility=self.installation_visibility(scope)
        if not isinstance(visibility,str) or visibility not in scope.read_scopes:raise Unavailable('installation_visibility_unavailable')
        targets={(t.task_id,t.data_scope) for t in tasks}
        subtree=targets|{(a.task_id,a.data_scope) for t in tasks for a in t.ancestors}
        if len(subtree)>200:raise Unavailable('observation_bounds')
        # No raw receipt payload leaves PG; exact matching fields only. Foreign
        # installation issuers are not queried; desired state remains visible.
        cur.execute('''WITH candidates AS (
            SELECT c.scope_kind,c.scope_id,c.version,c.desired,c.updated_at,c.request_id::text,
                r.restore_epoch::text,
                CASE WHEN r.request_id IS NULL THEN NULL ELSE
                  r.receipt->>'request_id'=c.request_id::text AND
                  r.receipt->'scope'->>'kind'=c.scope_kind AND r.receipt->'scope'->>'id'=c.scope_id AND
                  r.receipt->>'version'=c.version::text AND r.receipt->>'desired'=c.desired AND
                  r.receipt->>'restore_epoch'=r.restore_epoch::text END AS receipt_matches
            FROM guild.mc_scoped_controls c
            LEFT JOIN guild.mc_scoped_control_requests r ON r.installation=c.installation AND r.environment=c.environment
                AND r.request_id=c.request_id AND r.principal_id=%s
            WHERE c.installation=%s AND c.environment=%s AND (
                (c.principal_id='*' AND c.scope_kind='installation' AND c.scope_id=%s) OR
                (c.principal_id=%s AND (c.scope_kind='seat' OR
                  (c.scope_kind='task' AND c.scope_id=ANY(%s)) OR
                  (c.scope_kind='subtree' AND c.scope_id=ANY(%s)))))
            ORDER BY c.scope_kind,c.scope_id LIMIT 201
        ) SELECT clock_timestamp(),row_to_json(candidates) FROM candidates
        UNION ALL SELECT clock_timestamp(),NULL WHERE NOT EXISTS(SELECT 1 FROM candidates)''',
            (scope.principal,scope.installation,scope.environment,scope.installation,scope.principal,
             sorted(t for t,_ in targets),sorted(t for t,_ in subtree)))
        records=cur.fetchall();stamp=records[0][0];records=[r for _,r in records if r is not None]
        if len(records)>200:raise Unavailable('observation_bounds')
        out=[]
        for r in records:
            if r['scope_kind']=='seat':raise Unavailable('seat_assignment_unavailable')
            if r['restore_epoch'] is not None and r['receipt_matches'] is not True:raise Unavailable('control_receipt_mismatch')
            datascopes={s for t,s in (targets if r['scope_kind']=='task' else subtree) if t==r['scope_id']}
            if r['scope_kind']=='installation':data_scope=visibility
            elif len(datascopes)==1:data_scope=next(iter(datascopes))
            else:raise Unavailable('control_scope_ambiguous')
            ref=None if r['restore_epoch'] is None else dict(store='mc_scoped_control_requests',id=r['request_id'],edition=str(r['version']),digest=None)
            row=dict(id=digest([scope.installation,scope.environment,r['scope_kind'],r['scope_id']]),data_scope=data_scope,
                scope_kind=r['scope_kind'],scope_id=r['scope_id'],revision=r['version'],desired=r['desired'],
                command_restore_epoch=r['restore_epoch'],recorded=dict(state='confirmed',observed_at=r['updated_at'],receipt_ref=ref))
            row.update({k:dict(state='unknown',observed_at=None,receipt_ref=None) for k in
                ('effects_blocked','worker_notified','process_stop_observed','effects_reconciled')})
            out.append(row)
        return out,stamp
