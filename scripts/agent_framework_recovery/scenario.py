"""Concrete recovery round trip using existing journal, grants, receipts and fences."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import functools
import hashlib
import json
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

from snapshot import connect, database, fingerprint, initialize, snapshot, restore, MIGRATIONS
from artifacts import installation_manifest


class SyntheticTarget:
    """Disposable non-idempotent target, outside the database backup boundary."""
    def __init__(self,path):
        self.path = Path(path)
        self.path.write_text(json.dumps({'effects': [], 'readbacks': []})+'\n')

    def state(self):
        return json.loads(self.path.read_text())

    def send(self,operation):
        state = self.state()
        state['effects'].append(operation)
        self.path.write_text(json.dumps(state)+'\n')
        raise TimeoutError('synthetic response lost after physical append')

    def readback(self,operation):
        state = self.state()
        state['readbacks'].append(operation)
        self.path.write_text(json.dumps(state)+'\n')
        return 'unknown'  # Cannot yet independently verify external completion.


def execute_effect(dsn,receipts,authority,target,worker,admit=None):
    operation = authority.intent.operation_id
    with database(dsn) as conn:
        if admit is not None:
            admit(conn)
        lease = receipts.claim(conn,'fixture-owner','dev',operation,worker,seconds=30,authority=authority)
        receipts.dispatch(conn,lease,authority=authority)
    # Intent is committed BEFORE the nontransactional effect.
    try:
        target.send(operation)
    except TimeoutError:
        with database(dsn) as conn:
            receipts.finish(conn,lease,'unknown')
    return lease


def roundtrip(repo, evidence, source_dsn, restored_dsn, fresh_dsn, binaries, environment):
    from core.minimoi_actions.installation import EpochPin, InstallationAuthority
    from core.minimoi_actions.enrollment import EnrollmentStore, Subject
    from core.canonical_json import digest
    from core.minimoi_actions.context import ActionContext, ActionContractError
    from core.minimoi_actions.grants import CapabilityRule, GrantDefinition, GrantStore, GrantExecution
    from core.minimoi_actions.receipts import ReceiptStore, EffectIntent
    from core.minimoi_actions.requests import ToolRequest
    from core.mc_delegation_dispatcher.store import DispatcherStore
    from services.agent_coordinator.store import LeaseStore, LeaseLost
    from services.partnership_tasks.journal import Journal, Plan, Write
    repo, evidence = Path(repo), Path(evidence)
    evidence.mkdir(parents=True, exist_ok=True)
    initialize(source_dsn, repo)
    initialize(fresh_dsn, repo)
    installations, enrollments = InstallationAuthority(), EnrollmentStore()
    source_pin = EpochPin('fixture-install','dev',str(uuid4()))
    successor_pin = replace(source_pin,epoch=str(uuid4()))  # independently supplied, never adopted from restored DB
    executor = Subject('fixture-owner','synthetic-task','executor','fixture-runtime','source-boot',
                       'fixture-executor','source-session','source-run','source-dispatch',1,
                       'synthetic-qualification','synthetic-assignment','policy-1','synthetic','source-host')
    with database(source_dsn) as conn:
        installations.initialize(conn,source_pin)
        installations.activate(conn,source_pin)
        old_credential = enrollments.issue(conn,source_pin,executor,
            expires_at=datetime.now(timezone.utc)+timedelta(minutes=10))
    def authenticate(conn,pin,credential,subject,mode='execute'):
        return enrollments.authenticate(conn,pin,credential.token,principal=subject.principal,
            task_id=subject.task_id,role=subject.role,assignment_ref=subject.assignment_ref,
            policy_version=subject.policy_version,mode=mode)
    now = lambda: datetime.now(timezone.utc).isoformat()
    journal = Journal(evidence/'source-journal', result_schema='synthetic.recovery/1', clock=now,
                      doc_dirs=('tasks','questions','outbox'))
    task = {'task_id':'synthetic-task','revision':1,'state':'waiting_for_answer','question_id':'synthetic-question'}
    question = {'question_id':'synthetic-question','task_id':'synthetic-task','state':'open','intent_revision':1}
    result = journal.run('task-create', digest(task), lambda: Plan([
        Write('tasks/task.json',task), Write('questions/question.json',question),
        Write('outbox/notice.json',{'id':'synthetic-notice','task_id':'synthetic-task','state':'pending'})], 1, 'fixture.created'))
    assert result['outcome'] == 'accepted'
    old_receipt = journal.receipt('task-create')
    dispatcher = DispatcherStore(functools.partial(connect,source_dsn), principal='fixture-owner', environment='dev')
    dispatcher.set_task_fence('synthetic-fence-operation', task_id='synthetic-task', fence=7, digest='fixture-fence-digest')
    stores = GrantStore({'fixture.effect': CapabilityRule(1,False,True)})
    receipts = ReceiptStore()
    operations = {}
    target = SyntheticTarget(evidence/'synthetic-target.json')
    for label in ('uncertain','prepared'):
        operation, grant_id = str(uuid4()), str(uuid4())
        request = ToolRequest('fixture.effect',1,json.dumps({'task':'synthetic-task','purpose':label}).encode())
        expires = datetime.now(timezone.utc)+timedelta(minutes=10)
        context = ActionContext('fixture-owner','fixture-executor','dev','fixture-conversation','fixture-turn',
                                'dispatch',1,expires,'policy-1','role-1','private','zero-spend',(grant_id,),'synthetic-task')
        intent = EffectIntent(operation,request,grant_id=grant_id)
        grant = GrantDefinition(grant_id,'fixture-owner','dev','fixture-conversation',('fixture-turn',),
                                ('fixture-executor',),'policy-1','fixture.effect',1,(request.arguments_sha256,),1,expires,
                                work_id='synthetic-task')
        authority = GrantExecution(stores,context,intent,'policy-1')
        with database(source_dsn) as conn:
            installations.issue_grant(conn,source_pin,stores,grant)
            stores.prepare_effect(conn,context,intent,current_policy_version='policy-1')
            if label == 'prepared':
                lease = receipts.claim(conn,'fixture-owner','dev',operation,'old-executor',seconds=30,authority=authority)
        if label == 'uncertain':
            def admit(conn):
                authenticate(conn,source_pin,old_credential,executor)
                installations.check_grant(conn,source_pin,grant_id,'fixture-owner')
            lease = execute_effect(source_dsn,receipts,authority,target,'old-executor',admit)
        operations[label] = {'operation':operation,'grant':grant_id,'authority':authority,'lease':lease}
    target_before = target.state()
    assert target_before['effects'] == [operations['uncertain']['operation']]
    old_duty = LeaseStore(functools.partial(connect,source_dsn),installation='fixture-install',environment='dev',
                          instance='old-coordinator',session=str(uuid4()),lease_ms=300000,restore_epoch=source_pin.epoch)
    old_token = old_duty.acquire('fixture-recovery')
    before = fingerprint(source_dsn)
    captured = snapshot(journal,source_dsn,evidence/'snapshot',binaries,environment)
    # Data-loss window: a real revocation/cancellation AFTER the backup, absent
    # from restored state. This is retained as evidence, never silently replayed.
    with database(source_dsn) as conn:
        stores.revoke(conn,'fixture-owner','dev',operations['prepared']['grant'])
        receipts.cancel(conn,'fixture-owner','dev',operations['prepared']['operation'])
    journal.run('task-stop-after-backup',digest({'stop':True}),lambda:Plan([
        Write('tasks/task.json',dict(task,state='stopped',revision=2))],2,'fixture.stopped'))
    restore_timing = restore(evidence/'snapshot',restored_dsn,evidence/'restored-journal',binaries,environment)
    assert fingerprint(restored_dsn) == before
    restored_journal = Journal(evidence/'restored-journal',result_schema='synthetic.recovery/1',clock=now,
                              doc_dirs=('tasks','questions','outbox'))
    assert restored_journal.verify_head(captured['journal_head'])
    assert restored_journal.receipt('task-create') == old_receipt
    assert restored_journal.receipt('task-stop-after-backup')['answer'] == 'absent'
    replay = restored_journal.run('task-create',digest(task),lambda: (_ for _ in ()).throw(AssertionError('must replay')))
    assert replay['replayed']
    restored_dispatcher = DispatcherStore(functools.partial(connect,restored_dsn),principal='fixture-owner',environment='dev')
    assert restored_dispatcher.lookup_task_operation('synthetic-fence-operation',attempt=1,kind='set_fence')['state'] == 'applied'
    # Restore is offline and all fixture writers are drained. Rotate before any
    # runtime admission. This cannot fence the independent source DB or credentials.
    with database(restored_dsn) as conn:
        installations.rotate(conn,source_pin,successor_pin)
    refused = {}
    def refusal(name,action,expected):
        try:
            with database(restored_dsn) as conn:
                action(conn)
        except (ActionContractError,LeaseLost) as exc:
            assert expected in str(exc), (name,str(exc))
            refused[name] = str(exc)
        else:
            raise AssertionError(name+' unexpectedly admitted')
    prepared, uncertain = operations['prepared'],operations['uncertain']
    refusal('old_epoch',lambda c: installations.check(c,source_pin,execute=True),'installation_epoch_stale')
    refusal('quarantined_successor',lambda c: installations.check(c,successor_pin,execute=True),'installation_quarantined')
    refusal('old_credential',lambda c: authenticate(c,source_pin,old_credential,executor),'installation_epoch_stale')
    # Token copied to successor cannot authenticate, even in observation mode.
    refusal('old_token_successor',lambda c: authenticate(c,successor_pin,old_credential,
        replace(executor,role='verifier'),mode='reconcile'),'enrollment_not_authenticated')
    restored_old_duty = LeaseStore(functools.partial(connect,restored_dsn),installation='fixture-install',environment='dev',
        instance=old_duty.instance,session=old_duty.session,lease_ms=300000,restore_epoch=source_pin.epoch)
    refusal('old_duty',lambda c: restored_old_duty.renew(old_token),'installation_epoch_stale')
    # Actual borrowed-transaction admission before the existing receipt primitive.
    def dispatch_prepared(conn,pin):
        installations.check_grant(conn,pin,prepared['grant'],'fixture-owner')
        receipts.dispatch(conn,prepared['lease'],authority=prepared['authority'])
    refusal('old_receipt_lease',lambda c: dispatch_prepared(c,source_pin),'installation_epoch_stale')
    refusal('quarantined_grant',lambda c: dispatch_prepared(c,successor_pin),'installation_quarantined')
    # Roll back temporary activation: provenance must refuse old grants even when
    # successor execution is active. Quarantine remains the committed state.
    conn = connect(restored_dsn)
    try:
        installations.activate(conn,successor_pin)
        try:
            authenticate(conn,successor_pin,old_credential,executor)
        except ActionContractError as exc:
            assert str(exc)=='enrollment_not_authenticated'
            refused['old_same_role_token_active_successor']=str(exc)
        else:
            raise AssertionError('source credential rebound to successor')
        try:
            dispatch_prepared(conn,successor_pin)
        except ActionContractError as exc:
            assert str(exc)=='grant_epoch_stale_or_unbound'
            refused['old_grant_after_activation']=str(exc)
        else:
            raise AssertionError('old grant rebound')
    finally:
        conn.rollback(); conn.close()
    # The low-level receipt primitive independently holds the original uncertainty.
    try:
        execute_effect(restored_dsn,receipts,uncertain['authority'],target,'no-resend')
    except ActionContractError as exc:
        assert str(exc)=='receipt_reconciliation_required'
    else:
        raise AssertionError('unknown original effect admitted for resend')
    verifier = replace(executor,role='verifier',instance_id='restored-boot',session_key='restored-verifier',
                       run_id='readback-run',dispatch_id='readback-dispatch',failure_domain='restored-host')
    with database(restored_dsn) as conn:
        credential = enrollments.issue(conn,successor_pin,verifier,
            expires_at=datetime.now(timezone.utc)+timedelta(minutes=10),observation_only=True)
        verified = authenticate(conn,successor_pin,credential,verifier,mode='reconcile')
        assert verified == verifier
        reconcile = receipts.claim(conn,'fixture-owner','dev',uncertain['operation'],verified.session_key,mode='reconcile')
        assert reconcile.operation_id == uncertain['operation'] and reconcile.mode == 'reconcile'
        try:
            receipts.dispatch(conn,reconcile,authority=uncertain['authority'])
        except ActionContractError as exc:
            assert str(exc)=='receipt_dispatch_refused'
        else:
            raise AssertionError('reconciler dispatched effect')
    refusal('observer_execute_quarantine',lambda c: authenticate(c,successor_pin,credential,verifier),'installation_quarantined')
    conn=connect(restored_dsn)
    try:
        installations.activate(conn,successor_pin)
        try:
            authenticate(conn,successor_pin,credential,verifier)
        except ActionContractError as exc:
            assert str(exc)=='enrollment_observation_only'
            refused['observer_execute_active']=str(exc)
        else:
            raise AssertionError('observer gained execution')
    finally:
        conn.rollback(); conn.close()
    observed = target.readback(uncertain['operation'])
    with database(restored_dsn) as conn:
        authenticate(conn,successor_pin,credential,verifier,mode='reconcile')
        receipts.finish(conn,reconcile,observed)
    assert target.state()['effects'] == target_before['effects']
    assert target.state()['readbacks'] == [uncertain['operation']]
    with database(restored_dsn) as conn:
        held = receipts.read(conn,'fixture-owner','dev',uncertain['operation'])
        assert held['state'] == 'unknown' and held['operation_id'] == uncertain['operation']
    with database(source_dsn) as conn:
        authenticate(conn,source_pin,old_credential,executor)
    old_duty.renew(old_token)  # Demonstrates why source containment is an external gate.
    bootstrap = subprocess.run([sys.executable,'-I','-B',str(repo/'scripts/agent_framework_recovery/bootstrap.py'),
        str(repo),fresh_dsn,str(evidence/'fresh-journal')],env=environment,capture_output=True,text=True,timeout=20,check=True)
    boot = json.loads(bootstrap.stdout)
    (evidence/'bootstrap.json').write_text(json.dumps(boot,indent=2)+'\n')
    sources = set(MIGRATIONS)
    for module in tuple(sys.modules.values()):
        filename = getattr(module,'__file__',None)
        if filename:
            path = Path(filename).resolve()
            if path.is_file() and path.suffix == '.py' and path.is_relative_to(repo.resolve()):
                sources.add(str(path.relative_to(repo.resolve())))
    sources = tuple(sorted(sources))
    manifest = installation_manifest(repo,binaries,sources)
    (evidence/'installation-inputs.json').write_text(json.dumps(manifest,indent=2)+'\n')
    report = {'schema':'minimoi.synthetic-recovery.roundtrip.v1',
        'checks': {'same_install_history_and_operations': 'PASS','journal_replay_and_question': 'PASS',
                   'matching_snapshot_barriers':'NOT_RUN',  # no writer competes here; test_recovery.py tries that
                   'data_loss_window_observed':'PASS',
                   'restored_epoch_quarantine':'PASS','enrolled_observation_only_verifier':'PASS','uncertain_original_effect_readback_only':'PASS',
                   'fresh_component_private_stores_empty':'PASS','python_registry_blocked_bootstrap':'PASS',
                   'restored_database_epoch_admission':'PASS','independent_source_containment':'BLOCKED','roles_keys_artifact_restore':'BLOCKED',
                   'retained_dependency_rebuild':'BLOCKED','os_network_isolation':'BLOCKED','mixed_version_upgrade_rollback':'BLOCKED'},
        'restore_authority': {'source_epoch':source_pin.epoch,'successor_epoch':successor_pin.epoch,
            'successor_active':False,'source_still_authenticates':True,'lost_window_revocation_absent_in_backup':True,
            'historical_gap_evidence':'segment03; pre-epoch experiment retained, not rerun as current PASS'},
        'quarantine_refusals':refused,'operation_ids':{label:item['operation'] for label,item in operations.items()},
        'physical_fake_effect_count_before':len(target_before['effects']),
        'physical_fake_effect_count_after':len(target.state()['effects']),
        'readback_operation_ids':target.state()['readbacks'],
        'snapshot':captured,'restore':restore_timing,'row_fingerprints':before,
        'rpo':'Synthetic post-backup revocation/cancellation window demonstrated, not production RPO.',
        'rto':'Local tiny-fixture restore duration only; excludes keys/artifacts/service recovery.',
        'overall':'BLOCKED',
        'coverage':'partial component restore proof; independent source containment/rebuild/installed boundaries remain blocked'}
    (evidence/'roundtrip.json').write_text(json.dumps(report,indent=2)+'\n')
    return report
