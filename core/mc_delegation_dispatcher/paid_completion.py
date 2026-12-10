"""Broker-local observation and accounting over existing receipts/reservations.

No worker/HTTP ingress, send permission, gate activation or new budget ledger.
The trusted broker transport owns this object; raw bytes are not accepted by
DispatcherStore.result. Python object types are composition guards, not a
sandbox against code with database credentials inside this authority process.

Lock order: Journal/installation -> item -> original grant -> route -> paid grant
-> receipt -> original-day budget. Completion checks enrollment before those
locks. Observation requires historical bindings, never renewed execution rights.
"""
from datetime import date
from decimal import Decimal
import json
import hashlib
from uuid import uuid5

from core.canonical_json import canonical_bytes, digest
from core.minimoi_actions.receipts import EffectIntent
from services.agent_provider_broker.response import interpret, ResponseUnknown
from .paid_invocation import PaidInvocationAuthority, approved_request, need, ledger_usd, CAPABILITY, KEY, NAMESPACE
from .scoped_execution import mode


class PaidCompletionProof:
    """Borrowed only during the broker's same-transaction result call."""
    def __init__(self, authority, cur, row, observation):
        self.authority, self.cur, self.row, self.observation = authority, cur, row, observation
        self.active = True

    def check(self, store, cur, row, generation, runner, status, output, route, used):
        obs = self.observation
        need(type(self.authority) is PaidCompletionAuthority and self.active and cur is self.cur
             and store is self.authority.store and not cur.closed
             and row['request_id'] == self.row['request_id']
             and row['generation'] == generation == self.row['generation']
             and runner == row['runner_id'] == self.row['runner_id']
             and status == obs['task_status']
             and output == obs['output_text'] and route == row['route']
             and used == {'unit':'usd','amount':Decimal(obs['amount']),'children_stopped':True}
             and row['reservation'].get('state') == 'settled', 'paid_completion_proof_invalid')


def has_paid_receipt(store, cur, row):
    """Read only under the item lock; used before any generic result/release."""
    from .store import effect_operation_id
    cur.execute('''SELECT 1 FROM guild.mc_action_receipts
        WHERE principal_id=%s AND environment=%s AND capability=%s
        AND (operation_id=%s OR reservation_ids @> %s::jsonb) LIMIT 1''',
        (store.principal, store.environment, CAPABILITY,
         effect_operation_id(str(row['request_id']), KEY), json.dumps([str(row['request_id'])])))
    return cur.fetchone() is not None


class PaidCompletionAuthority:
    def __init__(self, store, profile):
        # Same concrete composition requirements as dispatch; this does not call
        # dispatch qualification, which can expire while an answer is in flight.
        PaidInvocationAuthority(store, profile)
        self.store, self.profile = store, profile

    @mode('observe')
    def cancel_unstarted(self, request_id):
        """Trusted broker cancellation, never a worker's zero-usage assertion.

        Item serialization excludes dispatch. No dispatched history may exist;
        absence is fenced by a permanent authority event before funds release.
        A prepared receipt is cancelled under its own lock. No execute grant is
        renewed and no send permission is created, including after Stop/expiry.
        """
        from .store import PAID_FALLBACK_ROUTE, TERMINAL, effect_operation_id, _row_subject
        store = self.store
        with store._tx() as cur:
            row = store._item(cur,request_id)
            need(row is not None and row['route'] == PAID_FALLBACK_ROUTE and row['card_id'],
                 'paid_item_required')
            op = effect_operation_id(request_id,KEY)
            key = 'paid-unstarted-cancelled:'+op
            prior = self._event(cur,request_id,key,'paid.cancelled_unstarted')
            if prior:
                return {'state':'already_cancelled','operation_id':op}
            request = approved_request(row['brief'],self.profile)
            _, card, _ = store._grants._locked(cur,row['grant_id'],store.principal,store.environment)
            need(card.capability == 'delegate.card' and card.work_id == row['card_id']
                 and _row_subject(row) in card.argument_digests, 'paid_original_card_changed')
            cur.execute('''SELECT digest FROM guild.mc_task_operations WHERE principal=%s
                AND environment=%s AND card_id=%s AND kind='admit_bundle' AND applied''',
                (store.principal,store.environment,row['card_id']))
            roots = cur.fetchall()
            need(len(roots) == 1 and roots[0]['digest'] ==
                 ((row['facts'] or {}).get('card') or {}).get('digest'), 'paid_original_root_missing')
            pin = store._scope_adapter.pin
            epoch = digest({'installation':pin.installation,'environment':pin.environment,'epoch':pin.epoch})
            store._lock_route(cur,row['route'])
            gid = str(uuid5(NAMESPACE,op))
            cur.execute('SELECT 1 FROM guild.mc_action_grants WHERE grant_id=%s AND principal_id=%s AND environment=%s',
                (gid,store.principal,store.environment))
            if cur.fetchone() is not None:
                _, paid_grant, _ = store._grants._locked(cur,gid,store.principal,store.environment)
                need(paid_grant.capability == CAPABILITY and paid_grant.expected_target_version == epoch
                     and paid_grant.argument_digests == (request.arguments_sha256,)
                     and paid_grant.approved_operation_id == op, 'paid_original_grant_changed')
            # All associated receipts, not a worker-supplied effect selector.
            cur.execute('''SELECT * FROM guild.mc_action_receipts WHERE principal_id=%s AND environment=%s
                AND (operation_id=%s OR reservation_ids @> %s::jsonb) ORDER BY operation_id FOR UPDATE''',
                (store.principal,store.environment,op,json.dumps([request_id])))
            receipts = cur.fetchall()
            need(len(receipts) <= 1, 'paid_other_exposure_present')
            receipt = receipts[0] if receipts else None
            need(self._event(cur,request_id,'paid-effect:'+op,'effect.prepared') is None,
                 'paid_already_dispatched')
            if receipt is not None:
                intent = EffectIntent(op,request,grant_id=gid,proposal_id=card.proposal_id,
                    expected_target_version=epoch,reservation_ids=(request_id,))
                need(str(receipt['operation_id']) == op and receipt['capability'] == CAPABILITY
                     and receipt['intent_digest'] == intent.digest and receipt['request_digest'] == request.arguments_sha256
                     and receipt['state'] in ('prepared','cancelled'), 'paid_exposure_not_proven_absent')
                cur.execute('''SELECT 1 FROM guild.mc_action_events WHERE principal_id=%s AND environment=%s
                    AND operation_id=%s AND event_type IN ('dispatched','unknown','verified','failed') LIMIT 1''',
                    (store.principal,store.environment,op))
                need(cur.fetchone() is None, 'paid_already_dispatched')
                store._receipts.cancel(cur.connection,store.principal,store.environment,op)
            res = dict(row['reservation'] or {})
            need(res.get('unit') == 'usd' and res.get('state') not in ('settled','usage_unknown')
                 and res.get('observed') in (None,0) and not res.get('accounted') and not res.get('spent'),
                 'paid_exposure_not_proven_absent')
            reserved = Decimal(str(res.get('reserved')))
            need(reserved.is_finite() and 0 < reserved <= Decimal('2') and ledger_usd(reserved) == reserved,
                 'paid_reservation_invalid')
            day = date.fromisoformat(res['day'])
            cur.execute('''SELECT reserved,usage_hold FROM guild.mc_delegation_reservations
                WHERE environment=%s AND route=%s AND day=%s FOR UPDATE''',
                (store.environment,row['route'],day))
            budget = cur.fetchone()
            need(budget is not None and budget['reserved'] >= reserved
                 and not any(x.get('item_id') == request_id for x in (budget['usage_hold'] or {}).get('items',[])),
                 'paid_exposure_not_proven_absent')
            store._event(cur,'paid.cancelled_unstarted',item=request_id,generation=row['generation'],once=key,
                body={'operation_id':op,'profile_digest':self.profile.fingerprint,
                      'request_digest':request.arguments_sha256,'card_grant_digest':card.digest,
                      'epoch_binding':epoch,'released':format(reserved,'f'),'day':res['day']})
            cur.execute('''UPDATE guild.mc_delegation_reservations SET reserved=reserved-%s,
                updated_at=clock_timestamp() WHERE environment=%s AND route=%s AND day=%s''',
                (reserved,store.environment,row['route'],day))
            res.pop('kept',None)
            res.update(state='settled',observed='0',exact_observed='0',never_dispatched=True)
            cur.execute('''UPDATE guild.mc_delegations SET cancel_requested=true,reservation=%s::jsonb,
                facts=COALESCE(facts,'{}'::jsonb)||jsonb_build_object('released_at',clock_timestamp())
                WHERE request_id=%s''',(json.dumps(res),request_id))
            if row['state'] not in TERMINAL:
                store._close(cur,{**row,'reservation':res,'cancel_requested':True},'cancelled',
                    {'code':'paid_cancelled_before_dispatch'},children_stopped=True)
            return {'state':'cancelled_unstarted','operation_id':op}

    def _event(self, cur, rid, key, kind):
        cur.execute('''SELECT event_id,body FROM guild.mc_delegation_events
            WHERE principal_id=%s AND environment=%s AND item_id=%s
            AND once_key=%s AND source='authority' AND kind=%s''',
            (self.store.principal, self.store.environment, rid, key, kind))
        return cur.fetchone()

    def _bound(self, cur, rid):
        from .store import PAID_FALLBACK_ROUTE, effect_operation_id
        store = self.store
        row = store._item(cur, rid)
        need(row is not None and row['route'] == PAID_FALLBACK_ROUTE and row['card_id'], 'paid_item_required')
        op = effect_operation_id(rid, KEY)
        event = self._event(cur, rid, 'paid-effect:'+op, 'effect.prepared')
        need(event is not None, 'paid_dispatch_evidence_required')
        saved = event['body']
        request = approved_request(row['brief'], self.profile)
        _, card, _ = store._grants._locked(cur, row['grant_id'], store.principal, store.environment)
        need(card.digest == saved.get('card_grant_digest') and card.capability == 'delegate.card'
             and card.work_id == row['card_id'], 'paid_original_card_changed')
        store._lock_route(cur, row['route'])
        gid = str(uuid5(NAMESPACE, op))
        _, grant, _ = store._grants._locked(cur, gid, store.principal, store.environment)
        intent = EffectIntent(op, request, grant_id=gid, proposal_id=card.proposal_id,
            expected_target_version=grant.expected_target_version, reservation_ids=(rid,))
        receipt, now = store._receipts._row(cur, (store.principal,store.environment,op))
        pin = store._scope_adapter.pin
        epoch = digest({'installation':pin.installation,'environment':pin.environment,'epoch':pin.epoch})
        res = row['reservation'] or {}
        need(saved.get('operation_id') == op and saved.get('key') == KEY
             and saved.get('capability') == CAPABILITY
             and saved.get('profile_digest') == self.profile.fingerprint
             and saved.get('request_digest') == digest(request.arguments['request'])
             and saved.get('maximum_usd') == format(self.profile.maximum_usd,'f')
             and saved.get('epoch_binding') == epoch == grant.expected_target_version
             and saved.get('paid_grant_digest') == grant.digest
             and saved.get('intent_digest') == intent.digest == receipt['intent_digest']
             and saved.get('receipt_id') == str(receipt['receipt_id'])
             and receipt['capability'] == CAPABILITY and receipt['capability_version'] == 1
             and receipt['request_digest'] == request.arguments_sha256
             and str(receipt['grant_id']) == gid and receipt['reservation_ids'] == [rid]
             and receipt['expected_target_version'] == epoch
             and str(receipt['proposal_id']) == card.proposal_id
             and grant.argument_digests == (request.arguments_sha256,)
             and res.get('unit') == 'usd' and res.get('day') == saved.get('reservation_day')
             and 0 < self.profile.maximum_usd <= Decimal(str(res.get('reserved'))) <= Decimal('2'),
             'paid_observation_binding_mismatch')
        need(receipt['state'] in ('dispatched','unknown','verified','failed'), 'paid_receipt_not_dispatched')
        cur.execute('''SELECT intent_digest FROM guild.mc_action_grant_consumptions
            WHERE grant_id=%s AND principal_id=%s AND environment=%s AND operation_id=%s''',
            (gid,store.principal,store.environment,op))
        consumed = cur.fetchone()
        need(consumed is not None and consumed['intent_digest'] == intent.digest,
             'paid_original_consumption_missing')
        return row, saved, receipt, request, now

    @staticmethod
    def _settled(row, receipt, known, settled):
        need(known is not None and settled is not None
             and settled['body']['response_digest'] == known['body']['response_digest']
             and settled['body']['amount'] == known['body']['amount']
             and row['reservation'].get('state') == 'settled'
             and row['reservation'].get('exact_observed') == known['body']['amount']
             and row['reservation'].get('observed') == settled['body']['accounted_amount']
             and receipt['state'] == 'verified'
             and receipt['evidence_refs'] == [str(known['event_id'])], 'paid_settlement_conflict')

    @mode('observe')
    def record_response(self, request_id, raw, *, transport=None):
        """Trusted broker-local bytes only. Persist first; no retries or sends."""
        with self.store._tx() as cur:
            row, saved, receipt, request, now = self._bound(cur, request_id)
            if self.profile.gateway is not None:
                from services.agent_provider_broker.gateway_transport import GatewayResponse
                wire={**request.arguments['request'],'model':self.profile.gateway.route,
                      **self.profile.gateway.wire_options}
                need(type(transport) is GatewayResponse and transport.body==raw
                     and transport.operation_id==str(receipt['operation_id'])
                     and transport.profile_digest==self.profile.fingerprint
                     and transport.request_digest==saved['request_digest']
                     and transport.config_digest==self.profile.gateway.config_digest
                     and transport.image_digest==self.profile.gateway.image_digest
                     and transport.wire_digest==hashlib.sha256(canonical_bytes(wire)).hexdigest(),
                     'paid_response_transport_required')
            try:
                observed = interpret(self.profile, raw, request_max_tokens=request.arguments['request']['max_tokens'])
            except ResponseUnknown:
                observed = None
            if observed is not None and transport is not None:
                observed['transport']=transport.evidence()
            self._retain(cur, row, receipt, observed)
        return self.reconcile(request_id)

    @mode('observe')
    def record_ambiguous(self, request_id):
        """No response is not zero cost, even when the local socket is closed."""
        with self.store._tx() as cur:
            row, _, receipt, _, _ = self._bound(cur, request_id)
            self._retain(cur, row, receipt, None)
        return self.reconcile(request_id)

    def _retain(self, cur, row, receipt, observed):
        op = str(receipt['operation_id'])
        known = observed is not None
        key = ('paid-response:' if known else 'paid-ambiguous:')+op
        kind = 'paid.response' if known else 'paid.ambiguous'
        prior = self._event(cur, str(row['request_id']), key, kind)
        if prior is not None:
            need(prior['body'] == (observed or {}), 'paid_response_conflict')
            return
        self.store._event(cur, kind, item=row['request_id'], generation=row['generation'],
                          once=key, body=observed or {})

    @mode('observe')
    def reconcile(self, request_id):
        """Consume retained evidence only; usable after Stop/lease/grant expiry."""
        store = self.store
        with store._tx() as cur:
            row, saved, receipt, request, now = self._bound(cur, request_id)
            op = str(receipt['operation_id'])
            known = self._event(cur, request_id, 'paid-response:'+op, 'paid.response')
            unknown = self._event(cur, request_id, 'paid-ambiguous:'+op, 'paid.ambiguous')
            need(known is not None or unknown is not None, 'paid_observation_required')
            settled = self._event(cur, request_id, 'paid-settled:'+op, 'paid.settled')
            if settled:
                self._settled(row,receipt,known,settled)
                return {'state':'already_settled','operation_id':op}
            # Unknown accounting is immediate even when a receipt lease is busy.
            if known is None:
                self._account(cur, row, op, None)
            if receipt['lease_until'] is not None and receipt['lease_until'] > now:
                return {'state':'pending_receipt','operation_id':op}
            need(receipt['state'] in ('dispatched','unknown'), 'paid_receipt_terminal_conflict')
            lease = store._receipts.claim(cur.connection, store.principal, store.environment,
                op, 'paid-broker-observer', mode='reconcile')
            store._receipts.finish(cur.connection, lease, 'verified' if known else 'unknown',
                evidence_refs=(str(known['event_id']),) if known else ())
            if known:
                self._account(cur, row, op, known['body'])
            return {'state':'settled' if known else 'usage_unknown','operation_id':op}

    def _account(self, cur, row, op, observed):
        store = self.store
        rid = str(row['request_id'])
        res = dict(row['reservation'])
        key = ('paid-settled:' if observed else 'paid-unknown:')+op
        kind = 'paid.settled' if observed else 'paid.usage_unknown'
        if self._event(cur, rid, key, kind):
            return
        need(res.get('state') != 'settled', 'paid_unproven_settlement')
        day = date.fromisoformat(res['day'])
        cur.execute('''SELECT * FROM guild.mc_delegation_reservations
            WHERE environment=%s AND route=%s AND day=%s FOR UPDATE''',
            (store.environment,row['route'],day))
        budget = cur.fetchone()
        need(budget is not None, 'paid_budget_missing')
        hold = dict(budget['usage_hold'] or {'since':row['now'].isoformat(),'items':[]})
        if observed is None:
            if not any(x.get('item_id') == rid and x.get('operation_id') == op for x in hold['items']):
                hold['items'].append({'item_id':rid,'operation_id':op,'generation':row['generation']})
            res.update(state='usage_unknown',observed=None)
        else:
            amount = Decimal(observed['amount'])
            reserved = Decimal(str(res['reserved']))
            # Existing ledger is NUMERIC(...,4). Never let its default rounding
            # undercount a small charge; retain exact and conservative amounts.
            accounted = ledger_usd(amount)
            need(0 <= amount <= self.profile.maximum_usd <= reserved <= Decimal('2')
                 and accounted <= reserved and budget['reserved'] >= reserved, 'paid_accounting_invalid')
            cur.execute('''UPDATE guild.mc_delegation_reservations
                SET reserved=reserved-%s,observed=observed+%s,updated_at=clock_timestamp()
                WHERE environment=%s AND route=%s AND day=%s''',
                (reserved,accounted,store.environment,row['route'],day))
            hold['items'] = [x for x in hold['items']
                if not (x.get('item_id') == rid and x.get('operation_id') == op)]
            res.pop('kept',None)
            res.update(state='settled',observed=format(accounted,'f'),exact_observed=format(amount,'f'))
        cur.execute('''UPDATE guild.mc_delegation_reservations SET usage_hold=%s::jsonb,
            updated_at=clock_timestamp() WHERE environment=%s AND route=%s AND day=%s''',
            (json.dumps(hold) if hold['items'] else None,store.environment,row['route'],day))
        store._event(cur,kind,item=rid,generation=row['generation'],once=key,
            body={'operation_id':op,**({'response_digest':observed['response_digest'],
                  'amount':observed['amount'],'accounted_amount':format(accounted,'f')} if observed else {})})
        cur.execute('UPDATE guild.mc_delegations SET reservation=%s::jsonb WHERE request_id=%s',
                    (json.dumps(res),rid))

    @mode('observe')
    def complete(self, request_id):
        """Separate current execution check: late accounting never revives work."""
        store = self.store
        with store._tx() as cur:
            row = store._item(cur, request_id)
            need(row is not None, 'paid_item_required')
            from .store import effect_operation_id
            op = effect_operation_id(request_id,KEY)
            replay = self._event(cur,request_id,'paid-completed:'+op,'paid.completed')
            if replay:
                return {'state':'already_applied','event_id':replay['body']['event_id']}
            # Before grant/route/receipt locks; actual enrollment and Stop checks.
            store._execution(cur,row,row['runner_id'])
            row, saved, receipt, _, now = self._bound(cur,request_id)
            op = str(receipt['operation_id'])
            observation = self._event(cur,request_id,'paid-response:'+op,'paid.response')
            settlement = self._event(cur,request_id,'paid-settled:'+op,'paid.settled')
            self._settled(row,receipt,observation,settlement)
            need(store._grant_refusal(cur,row) is None, 'paid_completion_grant_not_current')
            cur.execute('SELECT clock_timestamp() AS now')
            now = cur.fetchone()['now']
            need(observation and settlement and receipt['state'] == 'verified'
                 and row['generation'] == saved['generation'] and row['runner_id'] == saved['runner_id']
                 and not row['cancel_requested'] and row['lease_until'] is not None
                 and now < row['lease_until'] and now < row['deadline'] and now < self.profile.expires_at,
                 'paid_completion_not_current')
            obs = observation['body']
            proof = PaidCompletionProof(self,cur,row,obs)
            try:
                result = store._result_in(cur,request_id,row['generation'],row['runner_id'],
                    str(uuid5(NAMESPACE,'result:'+op)),now,
                    obs['task_status'],[],
                    {'code':'paid_response','operation_id':op},obs['output_text'],row['route'],
                    {'unit':'usd','amount':Decimal(obs['amount']),'children_stopped':True},_paid=proof)
                if result['state'] in ('accepted','already_applied'):
                    store._event(cur,'paid.completed',item=request_id,generation=row['generation'],
                        once='paid-completed:'+op,body={'event_id':result['event_id'],
                                                     'response_digest':obs['response_digest']})
                return result
            finally:
                proof.active = False
