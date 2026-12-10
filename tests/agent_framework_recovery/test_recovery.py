"""Real synthetic PostgreSQL restore plus offline refusal tests. No live databases."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import threading
import time

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT))
sys.path.insert(0,str(ROOT/'scripts/agent_framework_recovery'))
import snapshot as S
from artifacts import file_record

SOURCE = os.environ.get('RECOVERY_SOURCE_DSN')
RESTORED = os.environ.get('RECOVERY_RESTORED_DSN')
FRESH = os.environ.get('RECOVERY_FRESH_DSN')
BIN = os.environ.get('RECOVERY_BIN')
EVIDENCE = os.environ.get('RECOVERY_EVIDENCE')
def _drill():
    """The recovery drill's launcher, loaded by path: tests/agent_publisher has a run_disposable.py of its own,
    and a full run puts that folder ahead on sys.path."""
    spec=importlib.util.spec_from_file_location('recovery_run_disposable',ROOT/'scripts/agent_framework_recovery/run_disposable.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module);return module


requires_pg = pytest.mark.skipif(not all((SOURCE,RESTORED,FRESH,BIN,EVIDENCE)),reason='requires run_disposable.py private recovery clusters')


@pytest.fixture(scope='module')
def report():
    from scenario import roundtrip
    return roundtrip(ROOT,Path(EVIDENCE)/'roundtrip',SOURCE,RESTORED,FRESH,BIN,dict(os.environ))


@requires_pg
def test_exact_row_and_journal_identity_roundtrip(report):
    assert report['checks']['same_install_history_and_operations']=='PASS'
    assert report['checks']['journal_replay_and_question']=='PASS'
    assert report['row_fingerprints']['guild.mc_action_receipts']['rows']==2
    assert report['row_fingerprints']['guild.mc_action_events']['rows']>=6
    assert report['row_fingerprints']['guild.mc_task_operations']['rows']==1


@requires_pg
def test_restored_epoch_quarantine_and_external_containment_limit(report):
    assert report['checks']['restored_database_epoch_admission']=='PASS'
    assert report['checks']['independent_source_containment']=='BLOCKED'
    authority=report['restore_authority']
    assert authority['source_epoch']!=authority['successor_epoch']
    assert not authority['successor_active']
    assert authority['source_still_authenticates']
    assert authority['lost_window_revocation_absent_in_backup']


@requires_pg
def test_epoch_and_enrollment_refuse_stale_authority(report):
    assert report['checks']['restored_epoch_quarantine']=='PASS'
    reasons=report['quarantine_refusals']
    assert reasons['old_duty']=='installation_epoch_stale'
    assert reasons['old_receipt_lease']=='installation_epoch_stale'
    assert reasons['old_grant_after_activation']=='grant_epoch_stale_or_unbound'
    assert reasons['old_token_successor']=='enrollment_not_authenticated'
    assert reasons['old_same_role_token_active_successor']=='enrollment_not_authenticated'
    assert reasons['observer_execute_active']=='enrollment_observation_only'
    assert report['checks']['enrolled_observation_only_verifier']=='PASS'


@requires_pg
def test_uncertain_original_operation_never_resends(report):
    assert report['checks']['uncertain_original_effect_readback_only']=='PASS'
    assert report['physical_fake_effect_count_before']==report['physical_fake_effect_count_after']==1
    assert len(set(report['operation_ids'].values()))==2
    assert report['readback_operation_ids']==[report['operation_ids']['uncertain']]


@requires_pg
def test_fresh_component_bootstrap_has_no_inherited_private_authority(report):
    boot=json.loads((Path(EVIDENCE)/'roundtrip/bootstrap.json').read_text())
    assert all(v==0 for v in boot['fresh_private_stores_empty'].values())
    assert boot['fresh_installation_quarantined']
    assert boot['fresh_epoch'] not in report['restore_authority'].values()
    assert boot['python_registry_access']=='DENIED'
    assert boot['os_level_network_isolation'].startswith('BLOCKED')
    assert boot['upstream_offline_rebuild'].startswith('BLOCKED')


@requires_pg
def test_installation_inputs_are_actual_but_not_claimed_retained_rebuild(report):
    artifact=json.loads((Path(EVIDENCE)/'roundtrip/installation-inputs.json').read_text())
    assert artifact['postgres_tools']['pg_dump']==file_record(Path(BIN)/'pg_dump')
    assert artifact['retained_package_files']==[]
    assert 'psycopg2._psycopg' in artifact['loaded_native_modules']
    assert 'scripts/agent_framework_recovery/scenario.py' in artifact['sources']
    assert artifact['gates']['retained_upstream_offline_rebuild']=='BLOCKED'
    assert any(d['name'].lower().startswith('psycopg2') for d in artifact['installed_distributions'])


@requires_pg
def test_additive_migrations_reapply_without_changing_restored_data(report):
    before=S.fingerprint(RESTORED)
    S.initialize(RESTORED,ROOT)
    assert S.fingerprint(RESTORED)==before
    assert report['checks']['mixed_version_upgrade_rollback']=='BLOCKED'


@requires_pg
def test_snapshot_barriers_exclude_actual_journal_and_database_writers(tmp_path):
    from core.canonical_json import digest
    from services.partnership_tasks.journal import Journal,Plan,Write
    dsn=FRESH.replace('dbname=mm_recovery_fresh','dbname=mm_recovery_barrier')
    restored=FRESH.replace('dbname=mm_recovery_fresh','dbname=mm_recovery_barrier_restore')
    S.initialize(dsn,ROOT)
    with S.database(dsn) as conn,conn.cursor() as cur:
        cur.execute("INSERT INTO guild.mc_task_fences(principal,environment,task_id,fence) VALUES('fixture','dev','task',1)")
    journal=Journal(tmp_path/'source',result_schema='fixture/1',clock=lambda:'synthetic',doc_dirs=('tasks',))
    assert journal.run('initial',digest({'n':1}),lambda:Plan([Write('tasks/task.json',{'n':1})],1,'fixture.initial'))['outcome']=='accepted'
    entered,done=threading.Event(),threading.Event()
    failures=[]
    writers=[]
    def writer():
        other=Journal(journal.root,result_schema='fixture/1',clock=lambda:'synthetic',doc_dirs=('tasks',))
        entered.set()
        try:
            assert other.run('later',digest({'n':2}),lambda:Plan([Write('tasks/task.json',{'n':2})],2,'fixture.later'))['outcome']=='accepted'
        except BaseException as exc:
            failures.append(exc)
        finally:
            done.set()
    def barrier():
        thread=threading.Thread(target=writer)
        writers.append(thread)
        thread.start()
        assert entered.wait(2)
        assert not done.wait(.1), 'actual journal flock must exclude the writer'
        # A second real PG session hits the actual SHARE lock, rather than a mocked barrier.
        with pytest.raises(Exception) as caught:
            with S.database(dsn) as conn,conn.cursor() as cur:
                cur.execute("SET LOCAL lock_timeout='100ms'")
                cur.execute("UPDATE guild.mc_task_fences SET fence=2")
        assert getattr(caught.value,'pgcode',None)=='55P03'
    try:
        captured=S.snapshot(journal,dsn,tmp_path/'backup',BIN,dict(os.environ),during_barrier=barrier)
    finally:
        for thread in writers:
            thread.join(3)
    assert done.is_set() and not failures
    assert json.loads((tmp_path/'backup/journal-store/tasks/task.json').read_text())=={'n':1}
    assert json.loads((journal.root/'tasks/task.json').read_text())=={'n':2}
    S.restore(tmp_path/'backup',restored,tmp_path/'restored',BIN,dict(os.environ))
    with S.database(restored) as conn,conn.cursor() as cur:
        cur.execute('SELECT fence FROM guild.mc_task_fences')
        assert cur.fetchone()==(1,)
    assert 'guild.mc_action_receipts' in captured['locked_tables']


@pytest.mark.parametrize('dsn',[
    'host=localhost user=recovery_fixture dbname=mm_recovery_source',
    'host=/tmp/pg user=recovery_fixture dbname=mm_recovery_source',
    'host=/private/tmp/mm-recovery-x/source-socket user=real dbname=mm_recovery_source',
    'host=/private/tmp/mm-recovery-x/source-socket user=recovery_fixture dbname=production',
    'host=/private/tmp/mm-recovery-x/source-socket hostaddr=127.0.0.1 user=recovery_fixture dbname=mm_recovery_source',
    ''
])
def test_live_or_inherited_connection_parameters_refused(dsn):
    with pytest.raises(ValueError):
        S.connect(dsn)


def test_tree_manifest_detects_tampering_extra_files_and_symlinks(tmp_path):
    root=tmp_path/'root';root.mkdir()
    (root/'record.json').write_text('synthetic')
    expected=S.tree_manifest(root)
    S.verify_tree(root,expected)
    (root/'record.json').write_text('changed')
    with pytest.raises(ValueError,match='digest'):
        S.verify_tree(root,expected)
    (root/'record.json').write_text('synthetic')
    (root/'extra').write_text('extra')
    with pytest.raises(ValueError,match='digest'):
        S.verify_tree(root,expected)
    (root/'extra').unlink()
    (root/'escape').symlink_to('/etc/passwd')
    with pytest.raises(ValueError,match='symlink'):
        S.tree_manifest(root)


def test_corrupt_dump_refused_before_database_access(tmp_path,monkeypatch):
    backup=tmp_path/'backup';backup.mkdir()
    (backup/'journal-store').mkdir()
    (backup/'database.dump').write_bytes(b'changed')
    (backup/'manifest.json').write_text(json.dumps({'schema':'minimoi.synthetic-recovery.snapshot.v1',
        'journal_files':{},'database_sha256':'0'*64}))
    monkeypatch.setattr(S,'connect',lambda _:pytest.fail('must refuse before connecting'))
    with pytest.raises(ValueError,match='database backup digest'):
        S.restore(backup,'unused',tmp_path/'restore','unused',{})


@requires_pg
def test_restore_refuses_nonempty_database_without_overwriting(report,tmp_path):
    before=S.fingerprint(RESTORED)
    with pytest.raises(ValueError,match='not empty'):
        S.restore(Path(EVIDENCE)/'roundtrip/snapshot',RESTORED,tmp_path/'journal',BIN,dict(os.environ))
    assert S.fingerprint(RESTORED)==before
    assert not (tmp_path/'journal').exists()


def test_shutdown_attempts_every_cluster_after_timeout_and_retains_uncertainty(tmp_path):
    shutdown_clusters=_drill().shutdown_clusters
    import subprocess
    from types import SimpleNamespace
    calls=[]
    def pg(*args,**kwargs):
        calls.append(args)
        if 'restore-data' in str(args[2]):
            raise subprocess.TimeoutExpired('synthetic',1)
        return SimpleNamespace(returncode=3)
    results=shutdown_clusters(tmp_path,['source','restore'],pg)
    assert results['restore']['stopped'] is False
    assert results['source']['stopped'] is True
    assert len(calls)==4


def test_shutdown_status_can_confirm_absence_after_stop_error(tmp_path):
    shutdown_clusters=_drill().shutdown_clusters
    from types import SimpleNamespace
    def pg(*args,**kwargs):
        if args[-1]=='stop':
            raise OSError('synthetic failure')
        return SimpleNamespace(returncode=3)
    assert shutdown_clusters(tmp_path,['source'],pg)['source']['stopped'] is True


def test_sigterm_enters_normal_finally_cleanup():
    interrupt=_drill().interrupt
    with pytest.raises(InterruptedError,match='fixture_interrupted'):
        interrupt()


@pytest.mark.parametrize('extra',['service=prod','port=5433','hostaddr=127.0.0.1','options=-ctest=x'])
def test_extra_libpq_routing_parameters_refused(extra):
    with pytest.raises(ValueError):
        S.connect('host=/private/tmp/mm-recovery-x/source-socket user=recovery_fixture dbname=mm_recovery_source '+extra)


def test_traversal_and_multihost_socket_refused(monkeypatch):
    monkeypatch.setattr(S.psycopg2,'connect',lambda *a,**k:pytest.fail('must refuse before libpq'))
    for host in ('/private/tmp/mm-recovery-x/../../else/source-socket',
                 '/private/tmp/mm-recovery-x/source-socket,/tmp/source-socket'):
        with pytest.raises(ValueError):
            S.connect(f'host={host} user=recovery_fixture dbname=mm_recovery_source')


@pytest.mark.skipif(not Path('/private/tmp').is_dir(),
                    reason='no /private/tmp: the drill accepts sockets only there (macOS), so no symlink can be planted')
def test_symlink_socket_refused(tmp_path,monkeypatch):
    import tempfile
    monkeypatch.setattr(S.psycopg2,'connect',lambda *a,**k:pytest.fail('must refuse before libpq'))
    with tempfile.TemporaryDirectory(prefix='mm-recovery-',dir='/private/tmp') as root:
        link=Path(root)/'source-socket'
        link.symlink_to(tmp_path,target_is_directory=True)
        with pytest.raises(ValueError):
            S.connect(f'host={link} user=recovery_fixture dbname=mm_recovery_source')


def test_inherited_libpq_routing_refused(monkeypatch):
    monkeypatch.setenv('PGHOSTADDR','127.0.0.1')
    with pytest.raises(ValueError):
        S.connect('host=/private/tmp/mm-recovery-x/source-socket user=recovery_fixture dbname=mm_recovery_source')
