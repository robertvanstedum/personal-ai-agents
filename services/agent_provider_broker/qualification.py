"""Concrete existing enrollment + observed qualification binding for the broker.

No recording endpoint, new ledger, self-certification or activation. The trusted
observer imports evidence using the EXISTING QualificationStore. This check
belongs before route/grant/receipt locks, after the dispatcher holds its Journal
and current installation/item/worker enrollment locks.
"""
import hashlib
from pathlib import Path

from core.canonical_json import canonical_bytes
from core.minimoi_actions.context import ActionContractError
from core.minimoi_actions.qualification import QualificationStore
from core.mc_delegation_dispatcher.scoped_execution import WorkerCredential, assignment_ref
from .profile import Profile, GatewayBinding

QUALIFIED_PROFILE = 'paid.gateway.standard-text.v2'


def runtime_digest(profile):
    # canonical_json.digest uses the tagged representation; the existing
    # qualification schema deliberately stores the 64 hexadecimal digits.
    return profile.fingerprint.removeprefix('sha256:')


def measured_transport_digest():
    """Exact local source bundle; deployment must also make this bundle immutable.

    This is drift detection, not self-issued observed qualification. The observer
    must separately verify the running image and retain its measured evidence.
    """
    root=Path(__file__).resolve().parents[2]
    paths=[f'services/agent_provider_broker/{name}.py' for name in
           ('profile','response','gateway_transport','broker','qualification')]
    paths += ['core/mc_delegation_dispatcher/paid_invocation.py',
              'core/mc_delegation_dispatcher/paid_completion.py']
    records={}
    try:
        for name in paths:
            with (root/name).open('rb') as source:data=source.read(1024*1024+1)
            need(len(data)<=1024*1024)
            records[name]=hashlib.sha256(data).hexdigest()
    except OSError:
        raise ActionContractError('paid_gateway_runtime_unavailable') from None
    return hashlib.sha256(canonical_bytes(records)).hexdigest()


def need(ok):
    if not ok:raise ActionContractError('paid_gateway_qualification_unavailable')


class GatewayQualification:
    def __init__(self,store,profile):
        from core.mc_delegation_dispatcher.store import DispatcherStore
        need(type(store) is DispatcherStore and type(profile) is Profile
             and type(profile.gateway) is GatewayBinding and store._scope_adapter is not None)
        self.store,self.profile=store,profile

    def check(self,cur,row,runner_id):
        store,p=self.store,self.profile
        need(p.gateway.transport_digest==measured_transport_digest())
        adapter=store._scope_adapter
        cur.execute('''SELECT task_id FROM guild.mc_task_operations
            WHERE principal=%s AND environment=%s AND card_id=%s AND applied AND kind='admit_bundle' ''',
            (store.principal,store.environment,row['card_id']))
        maps=cur.fetchall();need(len(maps)==1)
        task,_=adapter.task(maps[0]['task_id'])
        selected=adapter.resolve_worker(cur.connection,task,runner_id)
        need(type(selected) is WorkerCredential and selected.runner_id==runner_id)
        expected=dict(principal=store.principal,task_id=task['task_id'],role='executor',
            assignment_ref=assignment_ref(task,selected.assignment_role,selected.seat),
            policy_version=selected.policy_version)
        def authenticate():
            subject=adapter.enrollments.authenticate(cur.connection,adapter.pin,selected.token,**expected)
            need((subject.actor_id,subject.runtime_id,subject.instance_id)==
                 (selected.seat,selected.runtime_id,selected.instance_id)
                 and subject.qualification_ref==p.qualification_ref)
            return subject
        subject=authenticate()
        QualificationStore().check(cur.connection,adapter.pin,subject,
            profile=QUALIFIED_PROFILE,runtime_digest=runtime_digest(p))
        cur.execute('''SELECT evidence_sha256,expires_at FROM guild.mc_observed_qualifications
            WHERE qualification_ref=%s AND installation=%s AND environment=%s AND restore_epoch=%s''',
            (subject.qualification_ref,adapter.pin.installation,adapter.pin.environment,adapter.pin.epoch))
        evidence=cur.fetchone()
        need(evidence is not None and evidence['evidence_sha256']==p.evidence_sha256
             and evidence['expires_at']>=p.expires_at and authenticate()==subject)
        cur.execute('SELECT clock_timestamp() AS now')
        need(cur.fetchone()['now']<p.expires_at)
        return subject
