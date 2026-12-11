"""Recover one approved local job start using the existing grant and receipt authority.

No scheduler, grant renewal, remote resend, or second effect ledger. The prepared
receipt plus immutable proposal is the durable start intent. A dispatched intent
is read-back-only, including when the original caller died before enqueue.
Adapters must be bounded local enqueue/readback functions, never remote sends.
"""
from __future__ import annotations

from contextlib import contextmanager

import hashlib
import json
from uuid import UUID

from core.mc_delegation_dispatcher import reach
from core.minimoi_actions.context import ActionContractError
from core.minimoi_actions.receipts import EffectIntent, _cursor
from . import effects

KINDS = {'delegate_research': 'delegate.start_research', 'delegate_build': 'delegate.start_build'}


def identity(p):
    """Full approval identity kept in the local job; content never grants authority."""
    fields = {k: str(p[k]) for k in ('principal_id', 'environment', 'conversation_id',
                                    'proposal_id', 'operation_id', 'owner_turn_id', 'kind')}
    fields['payload'] = p['payload']
    return hashlib.sha256(json.dumps(fields, sort_keys=True, separators=(',', ':'),
                                    ensure_ascii=False).encode()).hexdigest()


def job_id(p):
    # Existing job wire format; operation is unique and scope is bound by identity().
    return 'j-' + hashlib.sha256(('mc-approved-job\0' + str(p['operation_id'])).encode()).hexdigest()[:16]


def request(p):
    """Bind immutable operation kind, payload and start scope in the existing receipt."""
    return effects.request(KINDS[p['kind']], {'payload': p['payload'], 'start_identity': identity(p)})


@contextmanager
def _transaction(handler, fence, *, force_execute=False):
    def qualified(conn):
        admission = getattr(handler, 'admission', None)
        if admission is None:
            return
        if fence is None:
            raise ActionContractError('qualified_recovery_requires_fence')
        admission.check_handler(handler)
        with conn.cursor() as cur:
            cur.execute('''SELECT state FROM guild.mc_action_receipts
                WHERE principal_id=%s AND environment=%s AND operation_id=%s''',
                        (handler.principal,handler.environment,admission.target.operation_id))
            row = cur.fetchone()
        mode = 'execute' if force_execute or not row or row[0] == 'prepared' else 'reconcile'
        admission.check(conn, conversation=admission.target.conversation, mode=mode)
    if fence is None:
        with handler._tx() as conn:
            qualified(conn)
            # Registration serializes with the original portal path. Once this
            # scope is coordinated, HTTP confirmation may prepare but never enqueue.
            with conn.cursor() as cur:
                from services.agent_coordinator.job_start_bridge import scope_lock
                scope_lock(cur, handler.principal, handler.environment)
                cur.execute("SELECT to_regclass('agent_coordinator.job_start_scopes')")
                if cur.fetchone()[0] is not None:
                    cur.execute("SELECT 1 FROM agent_coordinator.job_start_scopes WHERE environment=%s AND principal=%s",
                                (handler.environment, handler.principal))
                    if cur.fetchone():
                        raise ActionContractError('coordinator_recovery_required')
            yield conn
    else:
        # Includes shared-host local takeover exclusion and DB generation lock.
        with fence.transaction(handler) as conn:
            qualified(conn)
            yield conn


def recover_once(handler, proposal_id, *, fence=None):
    """Trusted caller, scoped by handler principal/environment; returns a proposal reply.

    lookup_job(p) -> ('started', exact_job_id) | ('absent'|'conflict'|'unknown', None).
    Only a prepared receipt may enqueue. Dispatched/unknown always read back.
    Enqueue adapters MUST call p["_start_admit"]() inside their creation lock,
    after any design reads or waits, immediately before the durable local write.
    Missing readback wiring fails closed. Caller supplies current policy and the
    same enabled adapters as confirmation. No caller-provided payload is used.
    """
    from .proposals import _reply
    admission = getattr(handler, 'admission', None)
    if admission is not None and str(proposal_id) != admission.target.proposal_id:
        raise ActionContractError('qualified_proposal_mismatch')
    if handler.lookup_job is None:
        return _reply('Job recovery is not configured here.', 'refused', code='recovery_off')
    with _transaction(handler, fence) as conn, _cursor(conn) as cur:
        cur.execute('''SELECT * FROM guild.mc_tool_proposals WHERE proposal_id=%s
            AND principal_id=%s AND environment=%s FOR UPDATE''',
                    (proposal_id, handler.principal, handler.environment))
        p = cur.fetchone()
        if p and p.get('qualified_admission') is not None and admission is None:
            return _reply('This start requires its qualified admission route; nothing was done.',
                          'refused', code='qualified_admission_required')
        if admission is not None:
            admission.check_proposal(p)
        if p is None or p['state'] != 'confirmed' or p['kind'] not in KINDS:
            return _reply('No approved job start was found.', 'refused')
        req = request(p)
        grant_id = str(UUID(hashlib.sha256(('mc-tool-grant\0' + str(p['proposal_id'])).encode()).hexdigest()[:32]))
        intent = EffectIntent(str(p['operation_id']), req, grant_id=grant_id, proposal_id=str(p['proposal_id']))
        context = handler._context(p['conversation_id'], p['confirm_turn_id'], p['execution_deadline'],
                                   grant_id, p['policy_version'])
        cur.execute('''SELECT * FROM guild.mc_action_receipts WHERE principal_id=%s AND environment=%s
            AND operation_id=%s''', (handler.principal, handler.environment, intent.operation_id))
        receipt = cur.fetchone()
        if receipt is not None and admission is None:
            # Approved before this module existed: its receipt binds the payload alone and its job has another id. It was
            # dispatched with its approval, so there is nothing to resume: the same yes is told its outcome, as it was then.
            earlier = EffectIntent(intent.operation_id, effects.request(KINDS[p['kind']], p['payload']),
                                   grant_id=grant_id, proposal_id=intent.proposal_id)
            if receipt['intent_digest'] == earlier.digest and receipt['state'] != 'prepared':
                return _reply('That was already handled; nothing new was done (its outcome is '
                              f"{receipt['state']}).", receipt['state'], repeated=True)
        if (receipt is None or receipt['intent_digest'] != intent.digest
                or receipt['conversation_id'] != p['conversation_id']
                or receipt['turn_id'] != p['confirm_turn_id'] or receipt['policy_version'] != p['policy_version']):
            return _reply('The saved job approval does not match its start intent.', 'refused', code='intent_conflict')
        state = receipt['state']
        if state in ('verified', 'failed', 'cancelled'):
            return _reply(f'This job start is already {state}; nothing new was done.', state, repeated=True)
        if state in ('dispatched', 'unknown'):
            # The typed reconciler may verify past work after expiry/revocation, but never starts work.
            if admission is not None:
                effects.RECEIPTS._row(cur, (handler.principal,handler.environment,intent.operation_id))
                admission.check(conn, conversation=p['conversation_id'], mode='reconcile')
            lease = effects.reconcile_effect(conn, principal=handler.principal, environment=handler.environment,
                                             operation_id=intent.operation_id, worker='job-start-readback')
            if lease is None:
                return _reply('Job start is awaiting readback; nothing new was sent.', state)
            try:
                outcome, found_id = handler.lookup_job(dict(p))
            except Exception:
                outcome, found_id = 'unknown', None
            if admission is not None:
                admission.check(conn, conversation=p['conversation_id'], mode='reconcile')
            if outcome == 'started' and found_id == job_id(p):
                evidence = effects.record_evidence(conn, context, intent.operation_id, p['kind'],
                                                   {'state': 'started', 'job_id': found_id, 'recovered': True})
                effects.RECEIPTS.finish(conn, lease, 'verified', evidence_refs=(evidence,))
                return _reply('The approved job was found and its start is verified.', 'verified', job_id=found_id)
            effects.RECEIPTS.finish(conn, lease, 'unknown')
            return _reply('The job start remains uncertain. Nothing was retried.', 'unknown', code=outcome)
        adapter = handler.start_build if p['kind'] == 'delegate_build' else handler.start_research
        if adapter is None:
            return _reply('That job route is not switched on here.', 'refused', code='kind_off')
        def refuse_prepared(code):
            # Persist the refusal using the same effect authority. Never leave an
            # expired approval looking like an eligible prepared start forever.
            effects.record_evidence(conn, context, intent.operation_id, p['kind'],
                                    {'state': 'refused', 'reason': code, 'job_id': job_id(p)})
            effects.RECEIPTS.cancel(conn, handler.principal, handler.environment, intent.operation_id)
            return _reply('The saved approval cannot start this job. Nothing was started.', 'refused', code=code)
        current_policy = handler._policy_now()
        if current_policy is None:
            return _reply('The approval policy is unavailable. The start remains held.', 'refused', code='policy_unavailable')
        if current_policy != p['policy_version']:
            return refuse_prepared('policy_changed')
        cur.execute('SAVEPOINT job_start_dispatch')
        try:
            if admission is not None:
                effects.GRANTS.recheck_execution(conn,context,intent,current_policy_version=current_policy)
                effects.RECEIPTS._row(cur,(handler.principal,handler.environment,intent.operation_id))
                admission.check(conn,conversation=p['conversation_id'],mode='execute')
            effect = effects.dispatch_exact(conn, context, intent, worker='job-start-enqueue')
        except ActionContractError as exc:
            cur.execute('ROLLBACK TO SAVEPOINT job_start_dispatch')
            if str(exc) in ('grant_expired', 'grant_revoked', 'grant_policy_changed'):
                return refuse_prepared(str(exc))
            return _reply('The job approval is no longer executable. Nothing was started.', 'refused', code=str(exc))
        proposal = dict(p)
    # Committed dispatch before touching the file store. A crash here is ambiguous,
    # not permission to retry. Recheck and lock authority at the local enqueue boundary.
    with _transaction(handler, fence, force_execute=True) as conn:
        def admit():
            if fence is not None:
                fence.check(conn)
            # Called again inside the adapter's local job creation lock, after design
            # reads and lock waits. Holding grant/receipt locks serializes revocation
            # and Stop with this admission point; no remote dispatch occurs here.
            effects.GRANTS.recheck_execution(conn, context, intent, current_policy_version=handler._policy_now())
            with _cursor(conn) as cur:
                _scope, row = effects.RECEIPTS._leased(cur, effect.lease)
                if row['cancel_requested'] or row['state'] != 'dispatched':
                    raise ActionContractError('job_start_cancelled')
            if admission is not None:
                admission.check(conn, conversation=proposal['conversation_id'], mode='execute')
                # Qualification may wait: original approval/receipt/duty clocks
                # must still be current at the final mutation linearization.
                if fence is not None:
                    fence.check(conn)
                effects.GRANTS.recheck_execution(conn,context,intent,current_policy_version=handler._policy_now())
                with _cursor(conn) as cur:
                    _scope, row = effects.RECEIPTS._leased(cur,effect.lease)
                    if row['cancel_requested'] or row['state'] != 'dispatched':
                        raise ActionContractError('job_start_cancelled')
        try:
            admit()
        except ActionContractError as exc:
            return _reply('The job approval is no longer executable. Nothing was started.', 'refused', code=str(exc))
        proposal["_start_admit"] = admit
        try:
            state, found_id = adapter(proposal)
        except Exception:
            state, found_id = 'unknown', None
        if state == 'started' and found_id != job_id(proposal):
            state = 'unknown'
        if state == 'unknown':
            effect.unknown(conn)
            return _reply('The job start is uncertain and will require readback. Nothing will be blindly retried.', 'unknown')
        result = effect.finish(conn, proposal['kind'], {'state': state, 'job_id': found_id}, verified=state == 'started')
        queued = ''
        if state == 'started':          # the way every yes in the portal goes: say here too that nothing can take it
            queued = handler._queued_not_running(
                proposal, reach.BUILD_MINUTES if proposal['kind'] == 'delegate_build' else reach.RESEARCH_MINUTES)
        return _reply((queued or 'The approved job is queued; its result will return here.') if state == 'started'
                      else 'Nothing was started; the job adapter refused the approved request.',
                      result['state'], job_id=found_id, code=state, receipt_id=str(result['receipt_id']))
