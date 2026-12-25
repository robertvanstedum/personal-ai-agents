"""Exact enrolled dispatcher authority; never authenticates a replacement token."""
from dataclasses import dataclass
from datetime import datetime,timedelta,timezone
from decimal import Decimal
import json
import sqlite3
import time

from core.mc_delegation_dispatcher.store import DispatcherStore,_row_subject
from core.mc_delegation_runner import commands
from core.mc_delegation_runner.container_backend import Backend,LaunchIntent,Permit,OperatorUnavailable,REVIEW_CAPABILITY,REVIEW_PROFILE,never_started,timestamp
from services.agent_coordinator.executor_admission import ExecutorAdmissions
from core.minimoi_actions.agent_directory import AgentDirectory
from services.agent_executor_operator.profile import Profile
from services.agent_executor_operator.store import Store
from .closure import RuntimeClosure
from .configuration import need,RuntimeRefused,OPERATION,TRANSPORT

@dataclass(frozen=True,repr=False)
class LaunchCheck:
    request_id:str
    generation:int
    task_id:str
    card_id:str
    fence:int
    host_id:str
    runner_id:str
    profile_digest:str
    db_lease_until:datetime
    db_checked_at:datetime
    valid_until:datetime
    verified_at:datetime

class LaunchAuthority:
    def __init__(self,*,store,admissions,profile,ownership,closure,clock,host_id,output_limit_bytes,clock_bound_s):
        need(type(store) is DispatcherStore and type(admissions) is ExecutorAdmissions and store._v2)
        need(type(admissions.directory) is AgentDirectory,'runtime_directory_required')
        need(store._scope_adapter is admissions.scope and store.principal==admissions.principal
             and store.environment==admissions.pin.environment,'runtime_scope_mismatch')
        need(type(profile) is Profile and type(ownership) is Store and type(closure) is RuntimeClosure)
        need(closure.profile==profile and closure.host_id==host_id and host_id in admissions.hosts)
        need(profile.principal==store.principal and profile.environment==store.environment)
        need(callable(getattr(admissions,'checked_snapshot',None)),'checked_executor_authority_missing')
        need(type(output_limit_bytes) is int and 0<output_limit_bytes<=2*1024*1024)
        need(type(clock_bound_s) in (int,float) and 0<=clock_bound_s<=1)
        self.store,self.admissions,self.profile,self.ownership,self.closure=store,admissions,profile,ownership,closure
        self.clock,self.host_id,self.runner_id=clock,host_id,host_id+':runner'
        self.output_limit_bytes,self.clock_bound_s=output_limit_bytes,clock_bound_s

    def binds(self,backend,host):
        from services.agent_executor_operator.core import Operator
        return (type(backend) is Backend and type(backend.operator) is Operator
            and backend.operator.store is self.ownership and backend.operator.clock is self.clock
            and backend.profile_digest==self.profile.digest and backend.profile_id==self.profile.profile_id and backend.operator_id==self.closure.operator_id
            and backend.operator.qualification==self.qualified and tuple(backend.operator.profiles)==(self.profile,)
            and (host.host_id,host.runner_id,host.principal,host.environment)==
                (self.host_id,self.runner_id,self.profile.principal,self.profile.environment))

    def _prior_usage(self,row,intent):
        # Existing physical allocations supply containment evidence, not a new
        # task registry. Missing/uncertain prior usage never becomes zero.
        conn=sqlite3.connect(self.ownership.path.as_uri()+'?mode=ro',uri=True,timeout=1)   # inside check's two seconds
        try:records=conn.execute('SELECT body FROM allocations LIMIT 257').fetchall()
        finally:conn.close()
        need(len(records)<=256);earlier=Decimal(0);seen=set()
        attempts=(row['reservation'] or {}).get('attempts',[])
        need(type(attempts) is list and len(attempts)<=256)
        accounted={a['generation'] for a in attempts if type(a) is dict and type(a.get('generation')) is int}
        for raw, in records:
            record=json.loads(raw);old=record['intent']
            if old['request_id']!=intent.request_id:continue
            generation=old['generation'];need(generation<=intent.generation,'future_launch_record')
            if generation==intent.generation:
                need(old==vars(intent),'original_launch_identity_changed');continue
            need(generation not in seen,'ambiguous_prior_generation');seen.add(generation)
            result=record['terminal'];need(type(result) is dict and result.get('state')=='terminated','prior_usage_unknown')
            if never_started(result['containers']):continue
            need(result.get('operator_boot_id')==record['boot'] and type(result.get('started_ns')) is int
                 and type(result.get('ended_ns')) is int and result['ended_ns']>=result['started_ns'],'prior_usage_unknown')
            if generation not in accounted:
                elapsed=result['ended_ns']-result['started_ns'];earlier+=Decimal((elapsed+999)//1000)/Decimal(60_000_000)
        # Later generations require accounted or physically retained earlier
        # execution evidence; absent history cannot authorize replacement work.
        if intent.generation>1:need(bool(seen|accounted),'prior_usage_unknown')
        return earlier

    def _item(self,cur,intent):
        row=self.store._item(cur,intent.request_id)
        need(row is not None,'runtime_request_missing')
        need(self.store._owner_refusal(row,intent.generation,self.runner_id) is None and not row['cancel_requested'])
        self.store._execution(cur,row,self.runner_id)
        need((row['route'],row['actor'],row['scope'])==('claude-code.subscription','claude-code','research'))
        need(self.store._host_id(cur,self.runner_id)==self.host_id,'runtime_host_mismatch')
        need(self.store._grant_refusal(cur,row) is None and self.store._budget_refusal(cur,row) is None)
        grant_row,grant,_=self.store._grants._locked(cur,str(row['grant_id']),self.store.principal,self.store.environment)
        need(grant.capability in (OPERATION,'delegate.card'),'runtime_grant_capability_mismatch')
        if grant.capability=='delegate.card':
            need(bool(row.get('card_id')) and bool((row.get('facts') or {}).get('card')) and row.get('step') is not None)
            need(self.store._card_refusal(cur,row) is None,'runtime_card_step_mismatch')
        need(_row_subject(row) in grant.argument_digests,'runtime_grant_subject_mismatch')
        # The reviewer seat runs publication-review card steps and nothing else;
        # no other seat runs them.
        review=self.profile.profile_id==REVIEW_PROFILE
        need((REVIEW_CAPABILITY in (row['required_capabilities'] or []))==review,'runtime_review_seat_mismatch')
        if review:need(grant.capability=='delegate.card' and row['step']=='review','runtime_review_card_required')
        reservation=row['reservation'] or {}
        need(reservation.get('unit')=='minutes' and reservation.get('state') is None and not reservation.get('held'))
        cap=Decimal(str(reservation.get('reserved')))-self._prior_usage(row,intent)
        need(cap.is_finite() and Decimal(0)<cap<=Decimal(30) and intent.cap_ms<=int(cap*60000),'runtime_minutes_mismatch')
        need((intent.principal,intent.environment,intent.repository_id,intent.commit,intent.brief,
              timestamp(intent.deadline),intent.output_limit_bytes)==
             (row['principal_id'],row['environment'],row['repository'],row['ref'],commands.PREAMBLE+row['brief'],
              row['deadline'],self.output_limit_bytes),'runtime_intent_mismatch')
        cur.execute("SELECT task_id,fence FROM guild.mc_task_operations WHERE principal=%s AND environment=%s "
                    "AND card_id=%s AND kind='admit_bundle' AND applied",
                    (self.store.principal,self.store.environment,row['card_id']))
        mappings=cur.fetchall();need(len(mappings)==1,'runtime_task_mapping_ambiguous')
        mapping=mappings[0];task,_=self.admissions.scope.task(mapping['task_id'])
        from core.mc_delegation_dispatcher.question_parking import effective_card_fence
        need(task['fence_generation']==effective_card_fence(cur,self.store.principal,self.store.environment,
                                                             row['card_id'],mapping['fence']))
        return row,task,mapping,grant.expires_at

    def check(self,intent,*,renew):
        need(type(intent) is LaunchIntent and self.profile.matches(intent) and type(renew) is bool)
        began=time.monotonic();local_before=self.clock.now();self.closure.verify();self.closure.edition(intent)
        if renew:need(self.store.renew(intent.request_id,intent.generation,protocol=2,runner_id=self.runner_id) is True,'runtime_renew_refused')
        result=None
        with self.store._tx() as cur:
            need(self.admissions.directory.require_unified(cur.connection,self.admissions.pin),'runtime_unified_cutover_required')
            row,task,mapping,grant_expiry=self._item(cur,intent)
            # Concrete composite is owned by enrollment/admissions; this module
            # never reimplements credential or parent-session authentication.
            checked=self.admissions.checked_snapshot(cur.connection,task,self.runner_id,work_kind='task',operation=OPERATION)
            parent=checked.parent;card=checked.card_resolution
            need(parent.host_reference==self.host_id and parent.seat_id==checked.subject.actor_id
                 and not parent.observation_only and card['seat_id']==parent.seat_id
                 and card['card_revision']==parent.card_revision and card['profile_ref']==self.profile.profile_id
                 and card['transport_ref']==TRANSPORT,'runtime_directory_mismatch')
            self.closure.requirement(checked.requirement)
            with self.store._execution_checks(cur):
                self.store._execution(cur,row,self.runner_id)
                need(self.store._grant_refusal(cur,row) is None and self.store._budget_refusal(cur,row) is None)
            cur.execute('SELECT clock_timestamp() AS now');db_now=cur.fetchone()['now']
            row={**row,'now':db_now};need(self.store._owner_refusal(row,intent.generation,self.runner_id) is None)
            until=min(row['lease_until'],row['deadline'],checked.expires_at,grant_expiry)-timedelta(seconds=self.clock_bound_s)
            need(db_now<until and checked.checked_at<=db_now)
            result=(str(row['request_id']),row['generation'],task['task_id'],row['card_id'],mapping['fence'],
                    self.host_id,self.runner_id,self.profile.digest,row['lease_until'],db_now,until)
        now=self.clock.now();elapsed=time.monotonic()-began
        need(0<=elapsed<=2 and local_before<=now and
             local_before-timedelta(seconds=self.clock_bound_s)<=result[9]<=now+timedelta(seconds=self.clock_bound_s),
             'runtime_authority_clock_or_expiry')
        # The full read/commit round trip is an additional conservative bound;
        # never extend DB expiry by replacing its checked-at time locally.
        result=(*result[:10],result[10]-timedelta(seconds=elapsed))
        need(now<result[10],'runtime_authority_clock_or_expiry')
        return LaunchCheck(*result,now)

    def permit(self,intent):
        try:
            checked=self.check(intent,renew=True)
            return Permit(intent.request_id,intent.generation,checked.valid_until.astimezone(timezone.utc).isoformat(),  # the database may not run in UTC
                          checked.verified_at.astimezone(timezone.utc).isoformat())
        except Exception:raise OperatorUnavailable('enrolled_launch_authority_unavailable') from None

    def qualified(self,profile,intent):
        try:
            need(type(profile) is Profile and profile==self.profile)
            self.check(intent,renew=False);return True
        except Exception:return False
