"""One paid receipt against the actual enrolled dispatcher allocation.

No network, route activation, new budget ledger or request-supplied authority.
The owner-approved card step must contain the canonical invocation document.
Existing dispatcher gates remain closed until independently reviewed wiring.

Lock order: Journal/installation -> item -> scoped enrollment/control -> item
grant -> route/budget -> paid grant -> receipt. A borrowed execution object is
valid only within its originating transaction; repeated checks revisit locks
already acquired before the paid grant/receipt, never discover another item.
"""
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Context, Decimal, ROUND_CEILING, localcontext
from uuid import UUID, uuid5

from core.canonical_json import canonical_bytes, digest
from core.minimoi_actions.context import ActionContext, ActionContractError
from core.minimoi_actions.grants import GrantDefinition, GrantStore
from core.minimoi_actions.receipts import EffectIntent
from core.minimoi_actions.requests import ToolRequest
from services.agent_provider_broker.profile import Profile, prepare

CAPABILITY = 'provider.anthropic.messages.once'
POLICY = 'minimoi.paid.once.v1'
SCHEMA = POLICY
KEY = 'api-call-1'
NAMESPACE = UUID('8be2b574-f71a-443f-8ba7-5ad760ce71c2')


def need(ok, code):
    if not ok:
        raise ActionContractError(code)


def ledger_usd(amount):
    """Conservative debit in the existing ledger's four decimal places."""
    with localcontext(Context(prec=50,Emin=-999999,Emax=999999)):
        return amount.quantize(Decimal('.0001'),rounding=ROUND_CEILING)


def approved_request(brief, profile):
    """Parse exact approved bytes, not an inferred prompt or a model-selected URL."""
    need(type(brief) is str and type(profile) is Profile, 'paid_approval_invalid')
    request = ToolRequest(CAPABILITY, 1, brief.encode('utf-8'))
    doc = request.arguments
    need(set(doc) == {'schema', 'profile_digest', 'request'}
         and doc['schema'] == SCHEMA and doc['profile_digest'] == profile.fingerprint
         and type(doc['request']) is dict, 'paid_approval_invalid')
    need(canonical_bytes(doc).decode('utf-8') == brief, 'paid_approval_not_canonical')
    return request


@dataclass(frozen=True, repr=False)
class DispatchPermit:
    """Return only after dispatch COMMIT succeeds. Never reconstruct for sending.

    A lost return/connection after commit permits only observation, never resend.
    A transport implementation must not persist/replay this object as send work.
    """
    operation_id: str
    profile_digest: str
    request_digest: str
    request_bytes: bytes
    maximum_usd: Decimal
    lease_until: datetime
    valid_for_ms: int = 0


class PaidGrantExecution:
    """Exact typed, transaction-local authority accepted by ReceiptStore."""
    def __init__(self, authority, cur, runner_id, request_id, generation, row, request, envelope, card_grant):
        self.authority, self.cur = authority, cur
        self.runner_id, self.request_id, self.generation = runner_id, request_id, generation
        self.row, self.request, self.envelope = row, request, envelope
        self.active = True
        from .store import effect_operation_id
        op = effect_operation_id(request_id, KEY)
        gid = str(uuid5(NAMESPACE, op))
        work = row['card_id']
        pin = authority.store._scope_adapter.pin
        epoch_binding = digest({'installation':pin.installation, 'environment':pin.environment, 'epoch':pin.epoch})
        expires = min(card_grant.expires_at, authority.profile.expires_at, row['deadline'])
        self.definition = GrantDefinition(
            gid, authority.store.principal, 'dev', work, card_grant.owner_turn_ids,
            (row['actor'],), POLICY, CAPABILITY, 1, (request.arguments_sha256,), 1,
            expires, work_id=work, proposal_id=card_grant.proposal_id,
            approved_operation_id=op, approval_expires_at=card_grant.approval_expires_at,
            expected_target_version=epoch_binding)
        self.context = ActionContext(authority.store.principal, row['actor'], 'dev', work,
            request_id, f'{request_id}/{generation}', generation, row['lease_until'],
            POLICY, 'paid-broker', 'recorded', row['route'], (gid,), work_id=work)
        self.intent = EffectIntent(op, request, grant_id=gid, proposal_id=card_grant.proposal_id,
                                   expected_target_version=epoch_binding,
                                   reservation_ids=(request_id,))

    def _current(self, conn):
        need(type(self.authority) is PaidInvocationAuthority and self.active
             and conn is self.cur.connection and not self.cur.closed,
             'paid_execution_transaction_required')
        row, request, envelope = self.authority._validate(
            self.cur, self.runner_id, self.request_id, self.generation)
        need(request == self.request and envelope == self.envelope
             and row['grant_id'] == self.row['grant_id'], 'paid_execution_changed')

    def authorize_grant(self, conn, grants, grant):
        need(grants is self.authority.store._grants and grant == self.definition,
             'paid_grant_binding_mismatch')
        self._current(conn)

    def check(self, conn, scope):
        need(scope == (self.context.principal_id, self.context.environment, self.intent.operation_id),
             'paid_execution_scope_mismatch')
        self._current(conn)
        self.authority.store._grants.recheck_paid_execution(conn, self.context, self.intent,
            current_policy_version=POLICY, authority=self)


class PaidInvocationAuthority:
    """Trusted broker composition over an actual enrolled DispatcherStore.

    No callable authorization injection. Required store qualification hook is
    absent by default, and its existing paid invocation gate remains authoritative.
    The hook must bind this exact profile to retained independent qualification;
    see the separate store-wiring proposal before implementing or opening it.
    """
    def __init__(self, store, profile):
        from .store import DispatcherStore
        from .scoped_execution import JournalDispatcherScope
        need(type(store) is DispatcherStore and type(store._scope_adapter) is JournalDispatcherScope
             and store.environment == 'dev' and type(store._grants) is GrantStore
             and type(profile) is Profile, 'paid_dispatcher_required')
        self.store, self.profile = store, profile

    def _validate(self, cur, runner_id, request_id, generation):
        from .store import PAID_FALLBACK_ROUTE, effect_operation_id
        store = self.store
        row = store._item(cur, request_id)
        need(row is not None and row['route'] == PAID_FALLBACK_ROUTE and row['card_id'],
             'paid_item_required')
        need(store._recorded(cur, 'paid-unstarted-cancelled:'+effect_operation_id(request_id, KEY)) is None,
             'paid_cancelled_before_dispatch')
        store._execution(cur, row, runner_id)
        if self.profile.gateway is not None:
            from services.agent_provider_broker.qualification import GatewayQualification
            GatewayQualification(store,self.profile).check(cur,row,runner_id)
        refusal = store._effect_refusal(cur, row, runner_id, generation, 'prepare',
                                        effect_operation_id(request_id, KEY))
        need(refusal is None, refusal or 'paid_execution_refused')
        # _effect_refusal locks the existing item grant and USD route, checks
        # root lifetime/day ceilings and the still-hard-closed invocation gate.
        res = row['reservation'] or {}
        need(res.get('unit') == 'usd' and res.get('state') is None,
             'paid_reservation_required')
        allocation = Decimal(str(res.get('reserved')))
        need(allocation.is_finite() and 0 < allocation <= Decimal('2'), 'paid_reservation_invalid')
        need(allocation == ledger_usd(allocation)
             and ledger_usd(self.profile.maximum_usd) <= allocation, 'paid_ledger_allocation_insufficient')
        request = approved_request(row['brief'], self.profile)
        cur.execute('SELECT clock_timestamp() AS now')
        now = cur.fetchone()['now']
        qualifier = getattr(store, '_paid_profile_refusal', None)
        need(callable(qualifier), 'paid_profile_qualification_missing')
        need(qualifier(cur, self.profile.fingerprint, now) is None, 'paid_profile_unqualified')
        cur.execute('SELECT clock_timestamp() AS now')
        now = cur.fetchone()['now']
        need(now < row['lease_until'] and now < row['deadline'], 'paid_execution_expired')
        envelope = prepare(self.profile, canonical_bytes(request.arguments['request']),
            allocation_usd=format(allocation, 'f'), now=now,
            qualified=lambda fingerprint, reference, at: (
                fingerprint == self.profile.fingerprint and reference == self.profile.qualification_ref
                and at == now))
        # No reservation is created here. Receipt reservation_ids references
        # this exact dispatcher request's already-committed original allocation.
        return row, request, envelope

    @contextmanager
    def _binding(self, cur, runner_id, request_id, generation):
        row, request, envelope = self._validate(cur, runner_id, request_id, generation)
        _, card, _ = self.store._grants._locked(cur, row['grant_id'], self.store.principal, 'dev')
        need(card.capability == 'delegate.card' and card.work_id == row['card_id']
             and card.proposal_id is not None, 'paid_owner_card_required')
        binding = PaidGrantExecution(self, cur, runner_id, request_id, generation, row, request, envelope, card)
        try:
            yield binding
        finally:
            binding.active = False

    def dispatch_once(self, runner_id, request_id, generation):
        """Atomic prepare/claim/dispatch; return after commit, never perform HTTP.

        Existing dispatched/unknown/terminal receipt refuses execution even if
        the item has a later generation. No alternate key or replacement ID.
        """
        need(type(request_id) is str and str(UUID(request_id)) == request_id
             and type(generation) is int and generation > 0
             and type(runner_id) is str and bool(runner_id), 'paid_invocation_identity_invalid')
        store = self.store
        with store._tx() as cur:
            with self._binding(cur, runner_id, request_id, generation) as bound:
                grants, receipts, conn = store._grants, store._receipts, cur.connection
                grants.issue_paid(conn, bound.definition, authority=bound)
                grants.prepare_paid_effect(conn, bound.context, bound.intent,
                    current_policy_version=POLICY, authority=bound)
                cur.execute('SELECT clock_timestamp() AS now')
                now = cur.fetchone()['now']
                end = min(bound.context.expires_at, bound.definition.expires_at,
                          bound.definition.approval_expires_at)
                seconds = min(30, int((end-now).total_seconds()))
                need(seconds >= 6, 'paid_dispatch_window_insufficient')
                lease = receipts.claim(conn, store.principal, 'dev', bound.intent.operation_id,
                    runner_id, mode='execute', seconds=seconds, authority=bound)
                receipts.dispatch(conn, lease, authority=bound)
                until = min(end, receipts.lease_until(conn, store.principal, 'dev', bound.intent.operation_id))
                receipt = receipts.read(conn, store.principal, 'dev', bound.intent.operation_id)
                store._event(cur, 'effect.prepared', item=request_id, generation=generation,
                    source='authority', once='paid-effect:'+bound.intent.operation_id,
                    body={'operation_id':bound.intent.operation_id, 'key':KEY, 'capability':CAPABILITY,
                          'profile_digest':self.profile.fingerprint, 'request_digest':bound.envelope.request_digest,
                          'receipt_id':str(receipt['receipt_id']), 'intent_digest':bound.intent.digest,
                          'paid_grant_digest':bound.definition.digest,
                          'card_grant_digest':self.store._grants._locked(cur, bound.row['grant_id'], store.principal, 'dev')[1].digest,
                          'epoch_binding':bound.intent.expected_target_version,
                          'runner_id':runner_id, 'generation':generation,
                          'maximum_usd':format(bound.envelope.maximum_usd, 'f'),
                          'reservation_day':bound.row['reservation']['day']})
                result = DispatchPermit(bound.intent.operation_id, self.profile.fingerprint,
                    bound.envelope.request_digest, bound.envelope.request_bytes,
                    bound.envelope.maximum_usd, until)
        # Transaction-exit enrollment checks/commit can wait too. An expired
        # committed dispatch remains ambiguous/reserved, never a send permit.
        # Failure of this separate clock read likewise returns no permit.
        with store._session() as conn, conn.cursor() as cur:
            cur.execute('SELECT clock_timestamp()')
            now=cur.fetchone()[0]
            need(now < result.lease_until, 'paid_dispatch_permit_expired')
            remaining=int((result.lease_until-now).total_seconds()*1000)
            need(remaining>0, 'paid_dispatch_permit_expired')
        return replace(result,valid_for_ms=min(remaining,30000))
