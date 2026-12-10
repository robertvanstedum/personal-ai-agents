"""Real grants/receipts + installed authority with the v2 atomic delta target.

Ported from the v1 lane receipts tests: a lost reply reconciles to one receipt,
concurrent dispatch makes one effect, and an ambiguous send is never resent.
The installed composition of git_delta is proven without PG in
tests/agent_publisher_runtime/test_git_delta_installation.py; here the target
object is placed on the installed Publisher so the receipt path is the real one.
"""
from dataclasses import replace
import os
from pathlib import Path
from uuid import uuid4

import pytest
from tests.agent_publisher_runtime.test_broker import installed, approved
from tests.agent_publisher_runtime.test_installation import installation
from tests.partnership.test_agent_work_publication import pubrig, pg, DSN
from tests.partnership import synth
from tests.agent_publisher_git.test_delta_artifact import LIMITS, commit, tree_objects
from tests.agent_publisher_git.test_delta_target import git
from core.agent_publisher.git_base import BaseSnapshot, RawGitObject, write_base_snapshot
from core.agent_publisher.git_delta_artifact import AtomicRefSet, GitDeltaArtifact
from core.agent_publisher.git_delta_target import GitDeltaPushTarget, install_base_store

pytestmark = pytest.mark.skipif(not DSN, reason='guarded disposable PG required')


@pytest.fixture
def atomic(installed, tmp_path):
    r = installed
    remote = Path(r.installation.config['targets']['local-approved']['path'])
    tree, objects = tree_objects({'keep.txt': ('100644', b'keep')})
    head = commit(tree, message='base')
    for obj in (*objects.values(), head):
        git(remote, 'hash-object', '-w', '-t', obj.kind, '--stdin', data=obj.data)
    git(remote, 'update-ref', 'refs/heads/main', head.oid)  # base connected, like GitHub's main
    root = tmp_path.resolve() / 'delta'
    for n in ('', 'stores', 'snapshots', 'snapshots/capture'):
        (root / n).mkdir(mode=0o700)
    ref = write_base_snapshot(root=root / 'snapshots/capture', repository_id='repo',
                              base_commit=RawGitObject('commit', head.data), objects=objects.values(), limits=LIMITS)
    (root / 'snapshots/capture').rename(root / 'snapshots' / ref.snapshot_sha256)
    base = BaseSnapshot.open_verified(root=str(root / 'snapshots' / ref.snapshot_sha256), reference=ref, limits=LIMITS)
    install_base_store(root / 'stores', base)
    operation = str(uuid4())
    t, objs = tree_objects({'keep.txt': ('100644', b'keep'), 'result.txt': ('100644', b'synthetic delta result')})
    result = commit(t, head.oid, 'result')
    raw = GitDeltaArtifact.create(base=base, result_commit=result,
                                  new_objects=tuple(o for o in objs.values() if base.metadata(o.oid) is None),
                                  effect=AtomicRefSet('repo', operation), limits=LIMITS)
    sha = r.kept.put(raw)
    task = r.svc.get('task', r.pub.task_id, 'tok-principal')
    synth.Flow(r.svc).ok(synth.cmd('task.submit_artifacts', 'task', r.pub.task_id, dict(
        artifacts=[synth.ref('artifacts', 'delta-result', 'sha256:' + sha, edition='1')],
        fence_generation=task['fence_generation']), expected=task['revision']), 'tok-worker')
    r.pub = replace(r.pub, operation_id=operation, quality_ref=str(uuid4()), artifact_sha256=sha, base_revision=head.oid,
                    result_revision=result.oid, control_version=f"{task['revision'] + 1}:{task['fence_generation']}")
    target = GitDeltaPushTarget(target_id='local-approved', repository_id='repo', remote=str(remote),
                                base_stores=root / 'stores', base_snapshots=root / 'snapshots', retained=r.kept,
                                limits=LIMITS)
    r.runtime._publishers['local-approved'].target = target
    r.broker.submit(r.tokens['author'], r.pub, raw)
    for role in ('test', 'review'):
        r.broker.deliver(r.tokens[role], role, r.pub)
    yield r, approved(r), target, remote
    for folder, dirs, _ in os.walk(root):
        for name in dirs:
            os.chmod(os.path.join(folder, name), 0o700)


def effects(remote):
    return git(remote, 'for-each-ref', '--format=%(refname)', 'refs/minimoi-effects').decode().split()


def test_delta_lost_result_reconciles_one_existing_receipt(atomic, monkeypatch):
    r, s, target, remote = atomic
    original, calls = target.send, []

    def lost(*args):
        calls.append(1)
        original(*args)
        raise OSError('lost synthetic result')
    monkeypatch.setattr(target, 'send', lost)
    first = r.runtime.publish(s)
    second = r.runtime.publish(s)
    assert first['state'] == 'verified' and first == second and len(calls) == 1
    assert r.runtime.reconcile(r.pub.target, r.pub.operation_id) == first
    assert git(remote, 'rev-parse', 'refs/heads/publisher/' + r.pub.operation_id).strip().decode() == r.pub.result_revision


def test_concurrent_delta_dispatch_has_one_receipt_and_marker(atomic):
    from concurrent.futures import ThreadPoolExecutor
    r, s, target, remote = atomic
    with ThreadPoolExecutor(2) as pool:
        rows = list(pool.map(lambda _: r.runtime.publish(s), range(2)))
    assert {row['state'] for row in rows} <= {'dispatched', 'unknown', 'verified'}
    assert len({row['receipt_id'] for row in rows}) == 1
    assert r.runtime.reconcile(r.pub.target, r.pub.operation_id)['state'] == 'verified'
    assert effects(remote) == ['refs/minimoi-effects/' + r.pub.operation_id]


def test_ambiguous_delta_send_is_not_blindly_resent(atomic, monkeypatch):
    r, s, target, remote = atomic
    calls = []

    def uncertain(*a):
        calls.append(1)
        raise TimeoutError('synthetic pre-send uncertainty')
    monkeypatch.setattr(target, 'send', uncertain)
    first = r.runtime.publish(s)
    assert first['state'] == 'unknown'
    assert r.runtime.publish(s) == first and len(calls) == 1
    assert effects(remote) == []
