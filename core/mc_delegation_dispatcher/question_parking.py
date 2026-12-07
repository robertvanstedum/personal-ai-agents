"""Owner-question holds in the existing dispatcher authority.

Canonical records are read under the existing outer Journal guard. This module
never edits Journal, manufactures a completion ACK, or creates task/effect IDs.
Missing pending-authority/continuation integration refuses execution.
"""
from __future__ import annotations        # the Mac runs this file with Python 3.9

from copy import deepcopy
from dataclasses import dataclass
from decimal import Decimal, ROUND_CEILING
import json
import re

from core.canonical_json import digest

# 'consumed': the resumed step was handed out and the canonical resume barrier
# was cleared by its consumption receipt (SQL 007). The item is ordinary work
# again; the fact stays as provenance until a later round archives it.
PHASES = frozenset(('parking', 'parked', 'resume_pending', 'resume_ready', 'consumed', 'closed'))
HELD = frozenset(('parking', 'parked', 'resume_pending'))


def need(ok, code):
    if not ok:
        from .store import AuthorityRefused
        raise AuthorityRefused(code)


def fact(row):
    value = (row.get('facts') or {}).get('owner_question')
    if value is not None:
        need(type(value) is dict and value.get('schema') == 'dispatcher.owner_question/1'
             and value.get('phase') in PHASES, 'question_hold_invalid')
    return value


def held(row):
    q = fact(row)
    return bool(q and q['phase'] in HELD)


def live(row):
    """The item's question still governs its execution: any phase but consumed."""
    q = fact(row)
    return q if q is not None and q['phase'] != 'consumed' else None


def operation_id(source, phase):
    need(phase in ('prepare', 'activate', 'consume'), 'question_phase_invalid')
    return 'Q-' + phase + '-' + digest([source, phase])[7:47]


# The task fence a card currently runs under: its admission fence, raised by each
# consumed owner-question round on that card (the round's task fence after the
# canonical ACK). Only this card's own consumption receipts count; a correction
# or a fence from any other cause still makes the card stale.
EFFECTIVE_FENCE_SQL = """GREATEST({o}.fence, COALESCE((SELECT max(c.fence) FROM guild.mc_task_operations c
    WHERE c.principal={o}.principal AND c.environment={o}.environment AND c.card_id={o}.card_id
      AND c.kind='question_resume_consume' AND c.applied), {o}.fence))"""


def effective_card_fence(cur, principal, environment, card_id, admission_fence):
    cur.execute("""SELECT max(fence) AS fence FROM guild.mc_task_operations WHERE principal=%s AND environment=%s
        AND card_id=%s AND kind='question_resume_consume' AND applied""", (principal, environment, card_id))
    row = cur.fetchone()
    consumed = row['fence'] if isinstance(row, dict) else row[0]
    return admission_fence if consumed is None else max(admission_fence, consumed)


def reservation_identity(res):
    return digest({k:v for k,v in res.items() if k not in ('day','origin_day','held')})


@dataclass(frozen=True)
class CanonicalBinding:
    operation_id: str
    source_digest: str
    question: dict
    task: dict
    packet: dict
    answer: dict | None
    ack: dict | None

    @property
    def continuation(self):
        need(self.answer is not None, 'question_answer_missing')
        return dict(schema='dispatcher.question_continuation/1', operation_id=self.operation_id,
                    question_id=self.question['question_id'], answer_id=self.answer['answer_id'],
                    answer_digest=digest(self.answer), intent_digest=digest(self.question['intent_anchor']),
                    content=deepcopy(self.answer['content']))


class CanonicalQuestions:
    def __init__(self, scope):
        from .scoped_execution import JournalDispatcherScope
        need(type(scope) is JournalDispatcherScope, 'question_scope_required')
        self.scope = scope

    def load(self, operation, *, acknowledged=False, factual=False):
        from services.partnership_tasks.question_service import anchor, assignment_digest
        scope = self.scope
        need(scope._held.get(), 'dispatcher_journal_not_held')
        need(type(operation) is str and re.fullmatch(r'OB-q(?:park|resume)-[0-9a-f]{40}', operation),
             'question_operation_invalid')
        journal = scope.service.journal
        ob = journal.read('outbox/' + operation + '.json')
        need(ob is not None and ob['destination'] == 'question_bridge', 'question_operation_missing')
        packet = ob.get('packet')
        need(type(packet) is dict and packet.get('schema') == 'minimoi.question_bridge/1'
             and digest(packet) == ob['bundle_digest'], 'question_packet_changed')
        need((packet['principal'], packet['environment'], packet['data_scope'], packet['installation'], packet['restore_epoch'])
             == (scope.principal, scope.pin.environment, scope.data_scope, scope.pin.installation, scope.pin.epoch),
             'question_scope_mismatch')
        q = journal.read('questions/' + packet['question_id'] + '.json')
        need(q is not None and q['task_id'] == packet['task_id'] and q['principal_id'] == scope.principal,
             'question_changed')
        need(q['intent_anchor'] == packet['intent_anchor'] and q['waiting_anchor'] == packet['waiting_anchor']
             and q['prompt_digest'] == packet['prompt_digest'], 'question_changed')
        chain = []; seen = set(); tid = q['task_id']
        while tid:
            need(type(tid) is str and re.fullmatch('[A-Za-z0-9_-]+', tid) and tid not in seen and len(chain) < 65,
                 'question_ancestry_invalid')
            t = journal.read('tasks/' + tid + '.json')
            need(t is not None and (t['environment'], t['data_scope']) == (scope.pin.environment, scope.data_scope),
                 'question_task_scope')
            chain.append(t); seen.add(tid); tid = t.get('parent_ref')
        task = chain[0]
        need(not factual or packet['action']=='park','question_factual_scope')
        if not factual:
            need(anchor(journal, task) == q['intent_anchor'] and assignment_digest(chain) == q['assignment_digest'],
                 'question_assignment_or_intent_changed')
        ack = None; answer = None
        if acknowledged:
            ack = q.get('resume_ack')
            need(packet['action'] == 'resume' and type(ack) is dict and q['state'] == 'resumed'
                 and ack.get('schema') == 'minimoi.question_resume_ack/1'
                 and ack.get('operation_id') == operation and ack.get('question_id') == q['question_id']
                 and ack.get('task_id') == task['task_id']
                 and task.get('pending_question_resume') == dict(operation_id=operation, prepare_receipt_digest=ack.get('prepare_receipt_digest'))
                 and task['fence_generation'] == ack.get('target_fence') == q['waiting_anchor']['fence'] + 1
                 and task['revision'] >= ack.get('target_revision', -1)
                 and ack.get('target_revision') == q['waiting_anchor']['revision'] + 1
                 and task['state'] in ('submitted', 'working'), 'question_ack_missing')
        elif not factual:
            need(task.get('active_question_ref') == q['question_id'] and task['state'] == 'waiting'
                 and (task['revision'] == q['waiting_anchor']['revision'] or (packet['action']=='park' and task['revision']>=q['waiting_anchor']['revision']))
                 and task['fence_generation'] == q['waiting_anchor']['fence'], 'question_wait_changed')
        if packet['action'] == 'resume':
            need(q['resume_operation_id'] == operation and q['selected_answer_id'] == packet['answer_id']
                 and (acknowledged or (q['state'] == 'resume_requested' and q['revision'] == packet['question_revision'])),
                 'question_resume_changed')
            need(all(t['state'] in ('submitted', 'working') for t in chain[1:])
                 and all((t.get('waiting') or {}).get('reason') != 'lead_unavailable' for t in chain),
                 'question_ancestor_held')
            answer = journal.read('question_answers/' + packet['answer_id'] + '.json')
            need(answer is not None and digest(answer) == packet['answer_digest']
                 and answer['question_id'] == q['question_id'] and answer['intent_anchor'] == q['intent_anchor'],
                 'question_answer_changed')
        else:
            need(packet['action'] == 'park' and q['park_operation_id'] == operation, 'question_operation_changed')
        return CanonicalBinding(operation, ob['bundle_digest'], q, task, packet, answer, ack)


class QuestionParking:
    """Explicit trusted composition. No automatic creation from worker arguments."""
    def __init__(self, store, observer):
        from services.agent_executor_operator.question_parking import ParkingObserver
        need(type(observer) is ParkingObserver, 'question_observer_required')
        self.store, self.observer = store, observer
        self.canonical = CanonicalQuestions(store._scope_adapter)

    def _operation(self, cur, oid, kind, binding):
        row, _ = self.store._claim_operation(cur, oid, kind)
        need(row['kind'] == kind and (not row['applied'] or row['context']['source_digest'] == binding.source_digest),
             'question_operation_conflict')
        return row

    def _item(self, cur, binding, *, physical_request=None):
        s = self.store
        cur.execute("""SELECT * FROM guild.mc_task_operations WHERE principal=%s AND environment=%s
            AND task_id=%s AND kind='admit_bundle' AND applied ORDER BY recorded_at""",
            (s.principal, s.environment, binding.task['task_id']))
        mappings = []
        for r in cur.fetchall():
            r = dict(r)
            r['effective_fence'] = effective_card_fence(cur, s.principal, s.environment, r['card_id'], r['fence'])
            if r['effective_fence'] == binding.question['issued_anchor']['fence']:
                mappings.append(r)
        need(len(mappings) == 1, 'question_item_unmapped')
        mapping = mappings[0]
        cur.execute("""SELECT *,clock_timestamp() AS now FROM guild.mc_delegations
            WHERE principal_id=%s AND environment=%s AND card_id=%s
            AND (state IN ('claimed','running','lapsed','paused','queued') OR %s IS NOT NULL)
            AND (%s IS NULL OR request_id=%s::uuid) FOR UPDATE""",
            (s.principal, s.environment, mapping['card_id'],physical_request,physical_request,physical_request))
        rows = cur.fetchall()
        need(len(rows) == 1 and rows[0]['runner_id'] is not None, 'question_item_unmapped')
        return rows[0], mapping

    def _write_operation(self, cur, oid, kind, binding, row, context):
        dg = digest(context)
        cur.execute("""UPDATE guild.mc_task_operations SET task_id=%s,digest=%s,fence=%s,card_id=%s,
            context=%s::jsonb,applied=true WHERE principal=%s AND environment=%s AND operation_id=%s
            AND kind=%s AND NOT applied""", (binding.task['task_id'], dg, binding.task['fence_generation'],
            row['card_id'], json.dumps(context), self.store.principal, self.store.environment, oid, kind))
        need(cur.rowcount == 1, 'question_operation_changed')
        return dict(operation_id=oid, kind=kind, digest=dg, context=context)

    def _context(self, binding, row, mapping):
        s = self.store
        return dict(principal=s.principal, environment=s.environment, installation=self.canonical.scope.pin.installation,
            epoch=self.canonical.scope.pin.epoch, source_operation_id=binding.operation_id, source_digest=binding.source_digest,
            question_id=binding.question['question_id'], task_id=binding.task['task_id'], card_id=row['card_id'],
            request_id=str(row['request_id']), admission_operation=mapping['operation_id'], admission_digest=mapping['digest'],
            source_task_fence=mapping['effective_fence'], waiting_anchor=binding.question['waiting_anchor'])

    @staticmethod
    def _hold_facts(row, q):
        """SQL fragment and args that set this item's question hold. A consumed
        earlier round moves, unchanged, to the append-only round history."""
        prior = fact(row)
        if prior is not None and prior['phase'] == 'consumed' and prior['question_id'] != q['question_id']:
            rounds = list((row.get('facts') or {}).get('owner_question_rounds') or []) + [prior]
            return ("COALESCE(facts,'{}'::jsonb)||jsonb_build_object('owner_question',%s::jsonb,"
                    "'owner_question_rounds',%s::jsonb)", (json.dumps(q), json.dumps(rounds)))
        return "COALESCE(facts,'{}'::jsonb)||jsonb_build_object('owner_question',%s::jsonb)", (json.dumps(q),)

    @staticmethod
    def _receipt(row):
        return dict(operation_id=row['operation_id'], kind=row['kind'], digest=row['digest'], context=row['context'])

    def begin(self,operation):
        """Durable no-lease hold before physical containment IO; no slot release."""
        s=self.store
        with s._tx() as cur:
            b=self.canonical.load(operation)
            need(b.packet['action']=='park','question_operation_invalid')
            op=self._operation(cur,operation,'question_park',b)
            if op['applied']:return self._receipt(op)
            row,mapping=self._item(cur,b);q=fact(row)
            if q is not None and q['phase']!='consumed':
                need(q['park_operation_id']==operation,'question_hold_conflict')
                return dict(state=q['phase'],operation_id=operation)
            q=dict(schema='dispatcher.owner_question/1',phase='parking',question_id=b.question['question_id'],
                task_id=b.task['task_id'],park_operation_id=operation,source_task_fence=mapping['effective_fence'],
                waiting_task_fence=b.task['fence_generation'],item_generation=row['generation'],
                observation_ref=None,blockers=['question_containment_pending'])
            sql,args=self._hold_facts(row,q)
            cur.execute("""UPDATE guild.mc_delegations SET state='paused',lease_until=NULL,lapsed_since=NULL,
                grace_deadline=NULL,lapse_cause=NULL,facts="""+sql+" WHERE request_id=%s",(*args,row['request_id']))
            return dict(state='parking',operation_id=operation)

    def park(self, operation, observation):
        # File/physical reads happen before taking Journal or PG locks.
        proof = self.observer.validate(observation)
        s = self.store
        need((proof.principal,proof.environment)==(s.principal,s.environment),'question_observation_scope_mismatch')
        with s._tx() as cur:
            b = self.canonical.load(operation,factual=True)
            need(b.packet['action'] == 'park', 'question_operation_invalid')
            op = self._operation(cur, operation, 'question_park', b)
            if op['applied']:
                need(op['context']['observation_ref'] == proof.reference, 'question_observation_conflict')
                return self._receipt(op)
            row, mapping = self._item(cur, b,physical_request=proof.request_id)
            need(str(row['request_id']) == proof.request_id and row['generation'] == proof.generation,
                 'question_observation_item_mismatch')
            prior=fact(row)
            need((prior is None or prior['phase']=='consumed'
                  or (prior['phase']=='parking' and prior['park_operation_id']==operation))
                 and row['result_event_id'] is None, 'question_hold_conflict')
            context = self._context(b, row, mapping)
            context.update(schema='dispatcher.question_park/1', generation=row['generation'],
                           observation_ref=proof.reference, launch_id=proof.launch_id,
                           checkpoint=deepcopy(row['checkpoint']), minutes=proof.minutes)
            res = deepcopy(row['reservation']); blockers = []
            s._lock_route(cur, row['route'])
            if res.get('unit') == 'minutes' and proof.minutes is not None:
                # Match existing NUMERIC(14,4) route ledger, conservatively round
                # observed minutes up; otherwise PG and JSON remainders diverge.
                amount = Decimal(proof.minutes).quantize(Decimal('0.0001'),rounding=ROUND_CEILING)
                remaining = Decimal(str(res['reserved'])) - amount
                need(amount >= 0 and remaining >= 0, 'question_usage_over_cap')
                cur.execute("""UPDATE guild.mc_delegation_reservations SET reserved=reserved-%s,observed=observed+%s,
                    updated_at=clock_timestamp() WHERE environment=%s AND route=%s AND day=%s AND reserved >= %s""",
                    (amount, amount, s.environment, row['route'], res['day'], amount))
                need(cur.rowcount == 1, 'question_reservation_missing')
                res.update(reserved=float(remaining), spent=float(Decimal(str(res.get('spent', 0)))+amount), accounted=True,
                           question_usage_ref=digest(context))
            else:
                blockers.append('question_usage_unsettled')
                # Paid amounts remain exclusively broker owned; no minute-to-USD conversion.
                if res.get('unit') == 'minutes':
                    # Closes the route as any unknown usage does (store._settle), until resolve_usage_hold.
                    where = (s.environment, row['route'], res['day'])
                    cur.execute("""SELECT usage_hold FROM guild.mc_delegation_reservations
                        WHERE environment=%s AND route=%s AND day=%s FOR UPDATE""", where)
                    kept = cur.fetchone()
                    need(kept is not None, 'question_reservation_missing')
                    hold = dict(kept['usage_hold'] or {'since': row['now'].isoformat(), 'items': []})
                    hold['items'] = [*hold['items'], {'item_id': str(row['request_id']), 'generation': row['generation'],
                                                      'event_id': operation}]
                    cur.execute("""UPDATE guild.mc_delegation_reservations SET usage_hold=%s::jsonb,
                        updated_at=clock_timestamp() WHERE environment=%s AND route=%s AND day=%s""", (json.dumps(hold), *where))
                    res.pop('accounted', None)                 # an earlier round's usage was known; this one's is not
                    res.update(state='usage_unknown', observed=None)
            q = dict(schema='dispatcher.owner_question/1', phase='parked', question_id=b.question['question_id'],
                task_id=b.task['task_id'], park_operation_id=operation, source_task_fence=mapping['effective_fence'],
                waiting_task_fence=b.question['waiting_anchor']['fence'], item_generation=row['generation'],
                observation_ref=proof.reference, blockers=blockers)
            context['blockers'] = blockers
            from .store import TERMINAL
            terminal=row['state'] in TERMINAL
            if terminal:
                res=s._release(cur,dict(row,reservation=res),True)
            context['terminal_readback']=terminal
            sql, args = self._hold_facts(row, q)
            cur.execute("""UPDATE guild.mc_delegations SET state=%s,lease_until=NULL,lapsed_since=NULL,
                grace_deadline=NULL,lapse_cause=NULL,reservation=%s::jsonb,facts=""" + sql + " WHERE request_id=%s",
                (row['state'] if terminal else 'paused', json.dumps(res), *args, row['request_id']))
            receipt = self._write_operation(cur, operation, 'question_park', b, row, context)
            s._event(cur, 'item.question_parked', item=row['request_id'], generation=row['generation'],
                     once=operation, body=receipt)
            return receipt

    def _authority(self, cur, row, binding, *, acknowledged):
        scope = self.canonical.scope
        check = getattr(scope, 'check_question_item', None)
        need(callable(check), 'question_pending_authority_unavailable')
        # Concrete scope owns pinned enrollment/qualification and final after-wait checks.
        check(cur, self.store, row, binding, row['runner_id'])
        need(not row['cancel_requested'] and row['deadline'] > row['now'], 'question_stopped_or_expired')
        need(not self.store._grant_refusal(cur, row), 'question_grant_unavailable')
        need(not self.store._open_receipts(cur, row['request_id']), 'question_effect_unsettled')
        need(not self.store._budget_refusal(cur, row), 'question_budget_unavailable')
        need(row['checkpoint'] is not None, 'question_checkpoint_missing')
        q = fact(row)
        need(q is not None and not q['blockers'], 'question_usage_unsettled')
        self._roll_day(cur,row)
        cur.execute("SELECT clock_timestamp() AS now")
        need(row['deadline'] > cur.fetchone()['now'], 'question_deadline_passed')

    @staticmethod
    def _chicago_day(cur):
        cur.execute("SELECT (clock_timestamp() AT TIME ZONE 'America/Chicago')::date AS day")
        return str(cur.fetchone()['day'])

    def _roll_day(self,cur,row):
        """Move a parked item's remaining minutes to the day it actually runs.

        The day is read again after the route lock: a wait for that lock can
        cross midnight, and the transfer must land on the day current under the
        lock. Called at prepare, at activation and at the continuation pickup.
        """
        s=self.store;res=deepcopy(row['reservation'])
        if res['day']==self._chicago_day(cur):return
        need(res['unit']=='minutes','question_paid_day_transfer_unavailable')
        route=s.authority.routes[row['route']];amount=Decimal(str(res['reserved']))
        s._lock_route(cur,row['route'])
        today=self._chicago_day(cur)
        if res['day']==today:return
        cur.execute("""INSERT INTO guild.mc_delegation_reservations(environment,route,day,unit)
            VALUES(%s,%s,%s,%s) ON CONFLICT DO NOTHING""",(s.environment,row['route'],today,res['unit']))
        cur.execute("""SELECT * FROM guild.mc_delegation_reservations WHERE environment=%s AND route=%s
            AND day IN (%s,%s) ORDER BY day FOR UPDATE""",(s.environment,row['route'],res['day'],today))
        days={str(r['day']):r for r in cur.fetchall()}
        need(len(days)==2 and all(r['unit']==res['unit'] and r['usage_hold'] is None for r in days.values()),
             'question_day_transfer_unavailable')
        old,new=days[res['day']],days[today]
        need(old['reserved']>=amount and new['reserved']+new['observed']+amount<=route.per_day,
             'question_day_cap')
        cur.execute("""UPDATE guild.mc_delegation_reservations SET reserved=reserved-%s,updated_at=clock_timestamp()
            WHERE environment=%s AND route=%s AND day=%s""",(amount,s.environment,row['route'],res['day']))
        cur.execute("""UPDATE guild.mc_delegation_reservations SET reserved=reserved+%s,cap=%s,updated_at=clock_timestamp()
            WHERE environment=%s AND route=%s AND day=%s""",(amount,route.per_day,s.environment,row['route'],today))
        prior=res['day'];res.setdefault('origin_day',prior);res['day']=today
        cur.execute('UPDATE guild.mc_delegations SET reservation=%s::jsonb WHERE request_id=%s',
                    (json.dumps(res),row['request_id']))
        row['reservation']=res
        s._event(cur,'reservation.question_day_transfer',item=row['request_id'],generation=row['generation'],
            once='question-day-'+digest([str(row['request_id']),row['generation'],prior,today])[7:],
            body=dict(from_day=prior,to_day=today,remaining=str(amount),spent=res.get('spent',0)))

    def prepare(self, operation):
        s = self.store
        with s._tx() as cur:
            b = self.canonical.load(operation)
            need(b.packet['action'] == 'resume', 'question_operation_invalid')
            oid = operation_id(operation, 'prepare')
            op = self._operation(cur, oid, 'question_resume_prepare', b)
            row, mapping = self._item(cur, b); q = fact(row)
            need(q and q['question_id'] == b.question['question_id'] and q['phase'] in ('parked','resume_pending'),
                 'question_not_parked')
            self._authority(cur, row, b, acknowledged=False)
            if op['applied']: return self._receipt(op)
            context = self._context(b, row, mapping)
            context.update(schema='dispatcher.question_prepare/1', generation=row['generation'], target_generation=row['generation']+1,
                target_revision=b.question['waiting_anchor']['revision']+1, target_fence=b.question['waiting_anchor']['fence']+1,
                answer_id=b.answer['answer_id'], answer_digest=digest(b.answer), continuation_digest=digest(b.continuation),
                observation_ref=q['observation_ref'], reservation_digest=reservation_identity(row['reservation']))
            receipt = self._write_operation(cur, oid, 'question_resume_prepare', b, row, context)
            q.update(phase='resume_pending', resume_operation_id=operation, prepare_receipt_digest=receipt['digest'])
            cur.execute("UPDATE guild.mc_delegations SET facts=jsonb_set(facts,'{owner_question}',%s::jsonb) WHERE request_id=%s",
                        (json.dumps(q), row['request_id']))
            return receipt

    def run_ack(self, question_service, operation, command_id, payload_digest, planner):
        """Concrete lock-retaining readback composed around canonical Journal.run.

        Only the actual QuestionService supplies its canonical planner. The planner
        receives the locked receipt; no ingress may supply receipt/proof fields.
        This method never constructs or writes canonical task/question records.
        """
        from contextlib import contextmanager
        from services.partnership_tasks.question_service import QuestionService
        from services.partnership_tasks.auth import Binding
        scope=self.canonical.scope;s=self.store;receipt=[None]
        need(type(question_service) is QuestionService and question_service.service is scope.service
             and question_service.pin==scope.pin and question_service.principal==s.principal,
             'question_ack_composition_mismatch')
        need(callable(planner),'question_ack_planner_missing')
        need(callable(getattr(question_service,'validate_ack_writer',None)),'question_ack_writer_unavailable')
        def writer(expected=None):
            # Named concrete service validator only, not a caller callback. It
            # consumes the configured binding/current held authority snapshots;
            # it must perform no new PG locks, Journal acquisition or external IO.
            current=question_service.validate_ack_writer(operation)
            need(type(current) is Binding and current.origin=='platform'
                 and (current.principal,current.environment)==(s.principal,s.environment)
                 and scope.data_scope in current.scopes and scope.data_scope in current.read_scopes
                 and 'task.question_ack' in current.operations,'question_ack_writer_invalid')
            need(expected is None or current==expected,'question_ack_writer_changed')
            return current
        @contextmanager
        def admission(seen):
            # This context is invoked exclusively by this actual Journal.run,
            # after its writer guard and refresh. Never acquire Journal from PG.
            token=scope._held.set(True)
            try:
                # Lock order: installation gate (inside _tx), then the canonical
                # writer's directory seat/session/card authority, then the
                # prepared operation and item rows. The writer context holds the
                # authenticated snapshot until Journal's durable intent.
                with s._tx() as cur, question_service.ack_writer(cur.connection,operation):
                    selected_writer=writer()
                    b=self.canonical.load(operation,acknowledged=seen is not None)
                    oid=operation_id(operation,'prepare')
                    cur.execute("""SELECT * FROM guild.mc_task_operations WHERE principal=%s AND environment=%s
                        AND operation_id=%s AND kind='question_resume_prepare' AND applied FOR UPDATE""",
                        (s.principal,s.environment,oid))
                    prepared=cur.fetchone()
                    need(prepared is not None and digest(prepared['context'])==prepared['digest']
                         and prepared['context']['source_digest']==b.source_digest,'question_prepare_missing')
                    row,mapping=self._item(cur,b);q=fact(row)
                    need(q and q.get('prepare_receipt_digest')==prepared['digest']
                         and q.get('resume_operation_id')==operation,'question_prepare_changed')
                    if seen is None:
                        need(q['phase']=='resume_pending' and row['generation']==prepared['context']['generation'],
                             'question_prepare_changed')
                        self._authority(cur,row,b,acknowledged=False)
                        need(reservation_identity(row['reservation'])==prepared['context']['reservation_digest'],
                             'question_reservation_changed')
                    else:
                        need(b.ack['prepare_receipt_digest']==prepared['digest'],'question_ack_changed')
                    receipt[0]=self._receipt(prepared)
                    def final(plan):
                        # Journal calls this immediately before its durable intent.
                        scope.flush_transaction_checks(cur.connection)
                        writer(selected_writer)
                    if seen is not None:
                        scope.flush_transaction_checks(cur.connection)
                        writer(selected_writer)
                    yield final
            except ValueError as exc:
                from services.partnership_tasks.journal import Refused
                raise Refused(str(exc)) from None
            finally:scope._held.reset(token)
        return scope.service.journal.run(command_id,payload_digest,lambda:planner(deepcopy(receipt[0])),
                                         admission_context=admission)

    def _consume_context(self, cur, activation, row):
        """The consumption receipt context, derived only from immutable records:
        the applied activation receipt and the claim event of the target
        generation. A replay recomputes exactly the same digest."""
        s = self.store; ctx = activation['context']; q = fact(row)
        need(digest(ctx) == activation['digest'] and ctx['request_id'] == str(row['request_id'])
             and q is not None and q.get('activation_digest') == activation['digest']
             and q.get('resume_operation_id') == ctx['source_operation_id']
             and row['generation'] == ctx['target_generation'] == q.get('target_generation'),
             'question_consumption_changed')
        cur.execute("""SELECT event_id FROM guild.mc_delegation_events WHERE principal_id=%s AND environment=%s
            AND kind='item.claimed' AND item_id=%s AND generation=%s ORDER BY seq LIMIT 1""",
            (s.principal, s.environment, str(row['request_id']), row['generation']))
        claimed = cur.fetchone()
        need(claimed is not None, 'question_continuation_not_claimed')
        return dict(schema='dispatcher.question_consume/1', principal=s.principal, environment=s.environment,
            installation=ctx['installation'], epoch=ctx['epoch'], source_operation_id=ctx['source_operation_id'],
            source_digest=ctx['source_digest'], question_id=ctx['question_id'], task_id=ctx['task_id'],
            card_id=ctx['card_id'], request_id=ctx['request_id'], generation=ctx['target_generation'],
            target_fence=ctx['target_fence'], activation_operation=activation['operation_id'],
            activation_digest=activation['digest'], prepare_receipt_digest=ctx['prepare_receipt_digest'],
            ack_digest=ctx['ack_digest'], claim_event_id=str(claimed['event_id']))

    def run_consume(self, question_service, operation, command_id, payload_digest, planner):
        """Clear one canonical resume barrier after its exact continuation was handed out.

        Same composition and lock order as run_ack. The dispatcher half (the
        question_resume_consume receipt and the item's 'consumed' phase) is
        written in this PG transaction, which commits only after Journal's
        durable write; a crash between the two is completed by the replay of
        the same command, which recomputes the identical receipt from immutable
        records and checks it against the canonical proof. Never grants a lease.
        """
        from contextlib import contextmanager
        from services.partnership_tasks.question_service import QuestionService
        from services.partnership_tasks.auth import Binding
        scope=self.canonical.scope;s=self.store;receipt=[None]
        need(type(question_service) is QuestionService and question_service.service is scope.service
             and question_service.pin==scope.pin and question_service.principal==s.principal,
             'question_ack_composition_mismatch')
        need(callable(planner),'question_consume_planner_missing')
        need(callable(getattr(question_service,'validate_ack_writer',None)),'question_ack_writer_unavailable')
        def writer(expected=None):
            current=question_service.validate_ack_writer(operation)
            need(type(current) is Binding and current.origin=='platform'
                 and (current.principal,current.environment)==(s.principal,s.environment)
                 and scope.data_scope in current.scopes and scope.data_scope in current.read_scopes
                 and 'task.question_ack' in current.operations,'question_ack_writer_invalid')
            need(expected is None or current==expected,'question_ack_writer_changed')
            return current
        def locked_activation(cur):
            cur.execute("""SELECT * FROM guild.mc_task_operations WHERE principal=%s AND environment=%s
                AND operation_id=%s AND kind='question_resume_activate' AND applied FOR UPDATE""",
                (s.principal,s.environment,operation_id(operation,'activate')))
            act=cur.fetchone()
            need(act is not None and digest(act['context'])==act['digest'],'question_activation_missing')
            cur.execute("""SELECT *,clock_timestamp() AS now FROM guild.mc_delegations WHERE principal_id=%s
                AND environment=%s AND request_id=%s::uuid FOR UPDATE""",
                (s.principal,s.environment,act['context']['request_id']))
            row=cur.fetchone()
            need(row is not None and row['card_id']==act['context']['card_id'],'question_item_unmapped')
            return act,row
        def settle(cur,act,row,context):
            oid=operation_id(operation,'consume')
            op,_=s._claim_operation(cur,oid,'question_resume_consume')
            need(op['kind']=='question_resume_consume','question_operation_conflict')
            if op['applied']:
                need(op['digest']==digest(context) and fact(row)['phase']=='consumed'
                     and fact(row).get('consume_digest')==op['digest'],'question_consumption_conflict')
                return self._receipt(op)
            need(fact(row)['phase']=='resume_ready','question_consumption_changed')
            dg=digest(context)
            cur.execute("""UPDATE guild.mc_task_operations SET task_id=%s,digest=%s,fence=%s,card_id=%s,
                context=%s::jsonb,applied=true WHERE principal=%s AND environment=%s AND operation_id=%s
                AND kind='question_resume_consume' AND NOT applied""",(context['task_id'],dg,context['target_fence'],
                context['card_id'],json.dumps(context),s.principal,s.environment,oid))
            need(cur.rowcount==1,'question_operation_changed')
            q=dict(fact(row),phase='consumed',consume_digest=dg)
            cur.execute("UPDATE guild.mc_delegations SET facts=jsonb_set(facts,'{owner_question}',%s::jsonb) WHERE request_id=%s",
                        (json.dumps(q),row['request_id']))
            out=dict(operation_id=oid,kind='question_resume_consume',digest=dg,context=context)
            s._event(cur,'item.question_consumed',item=row['request_id'],generation=row['generation'],
                     once=oid,body=out)
            return out
        @contextmanager
        def admission(seen):
            token=scope._held.set(True)
            try:
                # Lock order as run_ack: installation gate, the canonical writer's
                # directory authority, then the activation operation and the item.
                with s._tx() as cur, question_service.ack_writer(cur.connection,operation):
                    selected_writer=writer()
                    if seen is None:
                        b=self.canonical.load(operation,acknowledged=True)
                        act,row=locked_activation(cur)
                        need(act['context']['source_digest']==b.source_digest
                             and act['context']['ack_digest']==digest(b.ack)
                             and act['context']['target_fence']==b.task['fence_generation'],
                             'question_activation_missing')
                        receipt[0]=settle(cur,act,row,self._consume_context(cur,act,row))
                    else:
                        # Replay: Journal already holds the canonical consumption.
                        # Finish (or confirm) the dispatcher half; never re-plan.
                        packet=(scope.service.journal.read('outbox/'+operation+'.json') or {}).get('packet') or {}
                        canonical=scope.service.journal.read('questions/'+str(packet.get('question_id'))+'.json') or {}
                        proof=canonical.get('resume_consumed') or {}
                        act,row=locked_activation(cur)
                        need(proof.get('operation_id')==operation and proof.get('activation_digest')==act['digest'],
                             'question_consumption_missing')
                        q=fact(row)
                        if q is not None and q['question_id']==proof.get('question_id') and q['phase']=='resume_ready':
                            context=self._consume_context(cur,act,row)
                            need(digest(context)==proof.get('consume_receipt_digest'),'question_consumption_conflict')
                            settle(cur,act,row,context)
                        else:
                            # Already settled (this round may since be archived by a later one).
                            cur.execute("""SELECT digest FROM guild.mc_task_operations WHERE principal=%s
                                AND environment=%s AND operation_id=%s AND kind='question_resume_consume' AND applied""",
                                (s.principal,s.environment,operation_id(operation,'consume')))
                            op=cur.fetchone()
                            need(op is not None and op['digest']==proof.get('consume_receipt_digest'),
                                 'question_consumption_missing')
                    def final(plan):
                        writer(selected_writer)
                    if seen is not None:
                        writer(selected_writer)
                    yield final
            except ValueError as exc:
                from services.partnership_tasks.journal import Refused
                raise Refused(str(exc)) from None
            finally:scope._held.reset(token)
        return scope.service.journal.run(command_id,payload_digest,lambda:planner(deepcopy(receipt[0])),
                                         admission_context=admission)

    def activate(self, operation):
        s = self.store
        with s._tx() as cur:
            b = self.canonical.load(operation, acknowledged=True)
            oid = operation_id(operation, 'activate')
            op = self._operation(cur, oid, 'question_resume_activate', b)
            prep = self._operation(cur, operation_id(operation, 'prepare'), 'question_resume_prepare', b)
            need(prep['applied'] and prep['digest'] == b.ack['prepare_receipt_digest'], 'question_prepare_missing')
            row, mapping = self._item(cur, b); q = fact(row)
            need(q and q.get('resume_operation_id') == operation and q.get('prepare_receipt_digest') == prep['digest'],
                 'question_resume_changed')
            if op['applied']:
                need(q['phase'] == 'resume_ready', 'question_resume_changed')
                return self._receipt(op)
            need(q['phase'] == 'resume_pending' and row['generation'] == prep['context']['generation'], 'question_resume_changed')
            self._authority(cur, row, b, acknowledged=True)
            need(reservation_identity(row['reservation']) == prep['context']['reservation_digest'], 'question_reservation_changed')
            context = dict(prep['context'], schema='dispatcher.question_activate/1', prepare_receipt_digest=prep['digest'],
                           ack_digest=digest(b.ack))
            receipt = self._write_operation(cur, oid, 'question_resume_activate', b, row, context)
            q.update(phase='resume_ready', activation_digest=receipt['digest'], target_task_fence=context['target_fence'],
                     target_generation=context['target_generation'])
            cur.execute("""UPDATE guild.mc_delegations SET state='queued',generation=%s,lease_until=NULL,
                facts=jsonb_set(facts,'{owner_question}',%s::jsonb) WHERE request_id=%s""",
                (context['target_generation'], json.dumps(q), row['request_id']))
            return receipt


def suppress_stale_card(store,cur,mapping):
    """Only an exact canonical question fence shields its immutable original card."""
    scope=store._scope_adapter
    if scope is None:return False
    task=scope.service.journal.read('tasks/'+mapping['task_id']+'.json')
    if task is None:return False
    qid=task.get('active_question_ref')
    operation=None;acknowledged=False
    if qid:
        q=scope.service.journal.read('questions/'+qid+'.json')
        if q:operation=q['park_operation_id']
    elif task.get('pending_question_resume'):
        operation=task['pending_question_resume']['operation_id'];acknowledged=True
    if operation is None:return False
    try:b=CanonicalQuestions(scope).load(operation,acknowledged=acknowledged)
    except ValueError:return False
    allowed_fences={b.task['fence_generation']}
    if acknowledged:allowed_fences.add(b.question['waiting_anchor']['fence'])
    if (mapping['fence']!=b.question['issued_anchor']['fence']
            or mapping['current_fence'] not in allowed_fences):return False
    # mapping['fence'] is the card's effective fence (stale_task_cards).
    cur.execute("""SELECT o.operation_id FROM guild.mc_task_operations o WHERE o.principal=%s AND o.environment=%s
        AND o.task_id=%s AND o.kind='admit_bundle' AND o.applied AND """+EFFECTIVE_FENCE_SQL.format(o='o')+"=%s",
        (store.principal,store.environment,mapping['task_id'],mapping['fence']))
    originals=cur.fetchall()
    return len(originals)==1 and originals[0]['operation_id']==mapping['operation_id']
