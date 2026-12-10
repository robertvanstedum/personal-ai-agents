"""V2 delta push target against real local bare remotes; no network or credentials."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import os
import subprocess
from uuid import uuid4

import pytest
from core.minimoi_actions.context import ActionContractError
from core.agent_publisher.contracts import Publication
from core.agent_publisher.retained import Retained, encoded
from core.agent_publisher.git_artifact import object_id
from core.agent_publisher.git_base import BaseSnapshot, RawGitObject, write_base_snapshot
from core.agent_publisher.git_delta_artifact import AtomicRefSet, GitDeltaArtifact
from core.agent_publisher.git_delta_target import GitDeltaPushTarget, FileCredential, install_base_store
from tests.agent_publisher_git.test_delta_artifact import LIMITS, tree_objects, commit

ENV = {'PATH': '/usr/bin:/bin', 'HOME': '/nonexistent', 'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null'}
BASE_FILES = {'keep.txt': ('100644', b'keep'), 'nested/run': ('100644', b'run'), 'big.bin': ('100644', b'b' * 300000)}


def git(repo, *args, data=None, check=True):
    result = subprocess.run(['/usr/bin/git', '--git-dir', str(repo), '-c', 'core.hooksPath=/dev/null', *args], input=data,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=ENV, timeout=20)
    if check:
        assert result.returncode == 0, result.stderr
    return result.stdout if result.returncode == 0 else None


def sent_objects(repo, action):
    """Objects actually transferred: the remote keeps every received pack."""
    git(repo, 'config', 'receive.unpackLimit', '1')
    packs = set((repo / 'objects' / 'pack').glob('*.idx'))
    action()
    new = set((repo / 'objects' / 'pack').glob('*.idx')) - packs
    assert len(new) == 1
    return set(git(repo, 'show-index', data=next(iter(new)).read_bytes()).decode().split()[1::3])


def objects_in(repo):
    return set(git(repo, 'cat-file', '--batch-all-objects', '--batch-check=%(objectname)').decode().split())


@pytest.fixture
def rig(tmp_path):
    tmp = tmp_path.resolve()
    remote = tmp / 'remote.git'
    git(remote, 'init', '--bare', '--template=', str(remote))
    old_tree, old = tree_objects({'history-only': ('100644', b'h' * 1000)})
    tree, objects = tree_objects(BASE_FILES)
    parent = commit(old_tree, message='history')
    head = commit(tree, parent.oid, 'base')
    for obj in (*old.values(), *objects.values(), parent, head):
        assert git(remote, 'hash-object', '-w', '-t', obj.kind, '--stdin', data=obj.data).strip().decode() == obj.oid
    git(remote, 'update-ref', 'refs/heads/main', head.oid)
    snapshots, stores, kept_root = tmp / 'snapshots', tmp / 'stores', tmp / 'kept'
    for p in (snapshots, stores, kept_root):
        p.mkdir(mode=0o700)
    staging = snapshots / 'capture'
    staging.mkdir(mode=0o700)
    ref = write_base_snapshot(root=staging, repository_id='repo', base_commit=RawGitObject('commit', head.data),
                              objects=objects.values(), limits=LIMITS)
    staging.rename(snapshots / ref.snapshot_sha256)
    base = BaseSnapshot.open_verified(root=str(snapshots / ref.snapshot_sha256), reference=ref, limits=LIMITS)
    install_base_store(stores, base)
    kept = Retained(kept_root)

    def publication(files=None, *, operation=None, **changes):
        operation = operation or str(uuid4())
        files = files or {**BASE_FILES, 'nested/run': ('100755', b'run'), 'new.txt': ('100644', b'new')}
        t, objs = tree_objects(files)
        result = commit(t, head.oid, 'result')
        new = tuple(o for o in objs.values() if base.metadata(o.oid) is None)
        repo = changes.pop('artifact_repository', 'repo')
        raw = GitDeltaArtifact.create(base=base, result_commit=result, new_objects=new,
                                      effect=AtomicRefSet(repo, operation), limits=LIMITS)
        kept.put(raw)
        fields = dict(operation_id=operation, principal_id='principal', environment='dev', installation_id='install',
                      restore_epoch='epoch', task_id='task', control_version='1', artifact_sha256=__import__('hashlib').sha256(raw).hexdigest(),
                      base_revision=head.oid, result_revision=result.oid, target='github-test', target_version='absent',
                      quality_ref=str(uuid4()), required_checks=('unit',))
        fields.update(changes)
        return Publication(**fields), raw, new

    def target(**changes):
        args = dict(target_id='github-test', repository_id='repo', remote=str(remote), base_stores=stores,
                    base_snapshots=snapshots, retained=kept, limits=LIMITS)
        args.update(changes)
        return GitDeltaPushTarget(**args)

    yield dict(remote=remote, head=head, base=base, stores=stores, snapshots=snapshots, kept=kept,
               publication=publication, target=target, old=old)
    for folder, dirs, _ in os.walk(tmp):  # readonly stores would outlive pytest cleanup
        for name in dirs:
            path = os.path.join(folder, name)
            if not os.path.islink(path):
                os.chmod(path, 0o700)


def deadline(seconds=60):
    return datetime.now(timezone.utc) + timedelta(seconds=seconds)


def refs(remote, operation):
    return (git(remote, 'rev-parse', '--verify', '-q', 'refs/heads/publisher/' + operation, check=False),
            git(remote, 'rev-parse', '--verify', '-q', 'refs/minimoi-effects/' + operation, check=False))


def test_atomic_push_sends_only_new_objects_and_readback_matches(rig):
    pub, raw, new = rig['publication']()
    remote = rig['remote']
    target = rig['target']()
    sent = sent_objects(remote, lambda: target.send(pub, raw, deadline()))
    branch, marker = refs(remote, pub.operation_id)
    assert branch.strip().decode() == pub.result_revision
    # result commit + new trees/blobs + marker commit (+ empty tree); no history, no base object resent
    EMPTY = '4b825dc642cb6eb9a060e54bf8d69288fbee4904'
    assert sent == {o.oid for o in new} | {pub.result_revision, marker.strip().decode(), EMPTY}
    marker_commit = git(remote, 'cat-file', 'commit', marker.strip().decode())
    header, doc = marker_commit.split(b'\n\n', 1)
    assert header.split(b'\n')[:2] == [b'tree ' + EMPTY.encode(), b'parent ' + pub.result_revision.encode()]
    assert doc == encoded(dict(schema='minimoi.git-effect/1', repository_id='repo', operation_id=pub.operation_id,
                               request_sha256=pub.request.arguments_sha256, result_commit=pub.result_revision,
                               branch='refs/heads/publisher/' + pub.operation_id)) + b'\n'
    git(remote, 'fsck', '--strict', '--no-reflogs')
    seen = target.readback(pub)
    assert seen.state == 'matched' and seen.request_sha256 == pub.request.arguments_sha256 and seen.evidence_ref


def test_second_send_is_refused_and_changes_nothing(rig):
    pub, raw, _ = rig['publication']()
    target = rig['target']()
    target.send(pub, raw, deadline())
    first = refs(rig['remote'], pub.operation_id)
    with pytest.raises(ActionContractError, match='git_ref_not_absent'):
        target.send(pub, raw, deadline())
    assert refs(rig['remote'], pub.operation_id) == first and target.readback(pub).state == 'matched'


@pytest.mark.parametrize('existing', ['branch', 'marker'])
def test_either_existing_ref_blocks_both(rig, existing):
    pub, raw, _ = rig['publication']()
    name = ('refs/heads/publisher/' if existing == 'branch' else 'refs/minimoi-effects/') + pub.operation_id
    git(rig['remote'], 'update-ref', name, rig['head'].oid)
    target = rig['target']()
    with pytest.raises(ActionContractError):
        target.send(pub, raw, deadline())
    branch, marker = refs(rig['remote'], pub.operation_id)
    assert (branch if existing == 'marker' else marker) is None
    assert target.readback(pub).state == 'unknown'


@pytest.mark.parametrize('existing', ['branch', 'marker'])
def test_ref_appearing_after_the_check_still_blocks_both(rig, existing, monkeypatch):
    """The absence leases inside the single atomic push are the real fence."""
    pub, raw, _ = rig['publication']()
    name = ('refs/heads/publisher/' if existing == 'branch' else 'refs/minimoi-effects/') + pub.operation_id
    target = rig['target']()
    real = target._remote_refs

    def racing(document, end):
        result = real(document, end)
        git(rig['remote'], 'update-ref', name, rig['head'].oid)
        return result
    monkeypatch.setattr(target, '_remote_refs', racing)
    with pytest.raises(ActionContractError, match='git_command_failed'):
        target.send(pub, raw, deadline())
    branch, marker = refs(rig['remote'], pub.operation_id)
    assert (branch if existing == 'marker' else marker) is None


def test_moved_or_foreign_refs_read_back_unknown(rig):
    pub, raw, _ = rig['publication']()
    target = rig['target']()
    target.send(pub, raw, deadline())
    git(rig['remote'], 'update-ref', 'refs/heads/publisher/' + pub.operation_id, rig['head'].oid)
    assert target.readback(pub).state == 'unknown'
    other, other_raw, _ = rig['publication']()
    assert target.readback(other).state == 'unknown'  # never sent: absence is unknown, not "safe to resend"


@pytest.mark.parametrize('change', ['target', 'target_version', 'result_revision', 'base_revision', 'repository'])
def test_binding_refused_before_any_remote_change(rig, change):
    target = rig['target'](repository_id='other') if change == 'repository' else rig['target']()
    if change == 'repository':
        pub, raw, _ = rig['publication']()
    else:
        value = {'target': 'other-target', 'target_version': 'a' * 40, 'result_revision': 'c' * 40,
                 'base_revision': 'd' * 40}[change]
        pub, raw, _ = rig['publication'](**{change: value})
    before = git(rig['remote'], 'for-each-ref')
    with pytest.raises(ActionContractError):
        target.send(pub, raw, deadline())
    assert git(rig['remote'], 'for-each-ref') == before


def test_changed_artifact_bytes_or_base_store_refused(rig):
    pub, raw, _ = rig['publication']()
    with pytest.raises(ActionContractError, match='artifact_mismatch'):
        rig['target']().send(pub, raw + b' ', deadline())
    store = rig['stores'] / rig['base'].reference.snapshot_sha256
    os.chmod(store, 0o755)
    with pytest.raises(ActionContractError, match='git_base_store'):
        rig['target']().send(pub, raw, deadline())
    assert refs(rig['remote'], pub.operation_id) == (None, None)


def test_uninstalled_base_snapshot_refused(rig, tmp_path):
    pub, raw, _ = rig['publication']()
    empty = (tmp_path / 'none').resolve()
    empty.mkdir()
    with pytest.raises(Exception):
        rig['target'](base_snapshots=empty).send(pub, raw, deadline())
    assert refs(rig['remote'], pub.operation_id) == (None, None)


def test_remote_and_credential_configuration(rig, tmp_path):
    for bad in ('http://github.com/o/r.git', 'https://example.com/o/r.git', 'https://github.com/o/r',
                'https://github.com/o/r.git/../x.git'):
        with pytest.raises(ActionContractError, match='git_remote'):
            rig['target'](remote=bad, credential=FileCredential(tmp_path / 'token'))
    with pytest.raises(ActionContractError, match='git_remote'):
        rig['target'](remote='https://github.com/o/r.git')  # no credential
    with pytest.raises(ActionContractError, match='git_remote'):
        rig['target'](credential=FileCredential(tmp_path / 'token'))  # local remote takes no credential
    token = tmp_path / 'token'
    token.write_text('ghp_' + 'A' * 36 + '\n')
    token.chmod(0o644)
    with pytest.raises(ActionContractError, match='git_credential'):
        FileCredential(token).header()
    token.chmod(0o600)
    header = FileCredential(token).header()
    assert header.startswith('Authorization: Basic ') and 'ghp_' not in header
    token.write_text('not a token; rm -rf /')
    with pytest.raises(ActionContractError, match='git_credential'):
        FileCredential(token).header()


def test_install_base_store_is_create_only_and_readonly(rig):
    store = rig['stores'] / rig['base'].reference.snapshot_sha256
    assert install_base_store(rig['stores'], rig['base']) == store
    assert not store.stat().st_mode & 0o222
    loose = [p for p in (store / 'objects').rglob('*') if p.is_file()]
    assert len(loose) == len(rig['base']._rows) and all(not p.stat().st_mode & 0o222 for p in loose)


def test_remote_that_moved_past_the_base_still_gets_only_new_objects(rig):
    """Base is history on the remote, not a tip: negotiation must find it."""
    remote, head = rig['remote'], rig['head']
    tree, objs = tree_objects({**BASE_FILES, 'later.txt': ('100644', b'later work')})
    later = commit(tree, head.oid, 'later on main')
    for obj in (*objs.values(), later):
        git(remote, 'hash-object', '-w', '-t', obj.kind, '--stdin', data=obj.data)
    git(remote, 'update-ref', 'refs/heads/main', later.oid)
    pub, raw, new = rig['publication']()
    sent = sent_objects(remote, lambda: rig['target']().send(pub, raw, deadline()))
    marker = refs(remote, pub.operation_id)[1].strip().decode()
    assert sent == {o.oid for o in new} | {pub.result_revision, marker, '4b825dc642cb6eb9a060e54bf8d69288fbee4904'}


def test_local_remote_hooks_never_run(rig, tmp_path):
    """The remote-side git drops GIT_CONFIG_*; hooks off must reach it anyway."""
    remote = rig['remote']
    proof = tmp_path / 'hook-ran'
    hooks = remote / 'hooks'
    hooks.mkdir(exist_ok=True)
    for name in ('pre-receive', 'update', 'post-receive', 'reference-transaction'):
        hook = hooks / name
        hook.write_text(f'#!/bin/sh\necho {name} >> {proof}\n')
        hook.chmod(0o755)
    pub, raw, _ = rig['publication']()
    target = rig['target']()
    target.send(pub, raw, deadline())
    assert target.readback(pub).state == 'matched'
    assert not proof.exists()


def test_foreign_look_alike_refs_do_not_block_send_or_readback(rig):
    pub, raw, _ = rig['publication']()
    remote, head = rig['remote'], rig['head']
    for ref in ('refs/foo/refs/minimoi-effects/' + pub.operation_id, 'refs/x/refs/heads/publisher/' + pub.operation_id):
        git(remote, 'update-ref', ref, head.oid)
    target = rig['target']()
    target.send(pub, raw, deadline())
    assert target.readback(pub).state == 'matched'


def test_many_long_paths_within_limits_do_not_hit_the_output_cap(rig):
    files = {**BASE_FILES}
    for i in range(400):
        # ~3 KB paths: rev-list with object names would print ~1.2 MB (cap 1,114,112)
        files['/'.join([c * 250 for c in 'ghijklmnopq'] + [f'{i:04d}-' + 'r' * 240])] = ('100644', f'{i}'.encode())
    pub, raw, new = rig['publication'](files)
    target = rig['target']()
    target.send(pub, raw, deadline())
    assert target.readback(pub).state == 'matched'


def test_credential_file_must_be_single_link_regular_file(rig, tmp_path):
    token = tmp_path / 'token'
    token.write_text('ghp_' + 'A' * 36)
    token.chmod(0o600)
    os.link(token, tmp_path / 'second-name')
    with pytest.raises(ActionContractError, match='git_credential'):
        FileCredential(token).header()
    os.unlink(tmp_path / 'second-name')
    assert FileCredential(token).header()
    link = tmp_path / 'link'
    real = tmp_path / 'real'
    real.write_text('ghp_' + 'B' * 36)
    real.chmod(0o600)
    os.symlink(real, link)
    with pytest.raises(ActionContractError, match='git_credential'):
        FileCredential(link)
    link.unlink()
    credential = FileCredential(link)  # swapped to a symlink after construction
    os.symlink(real, link)
    with pytest.raises(OSError):
        credential.header()


def test_remote_without_the_base_connected_rejects_both_refs_never_one(rig):
    """Git rejects a shallow update per ref outside --atomic; the marker commit
    depends on the result, so neither ref can land alone."""
    remote = rig['remote']
    git(remote, 'update-ref', '-d', 'refs/heads/main')  # base object present but unreferenced
    pub, raw, _ = rig['publication']()
    target = rig['target']()
    with pytest.raises(ActionContractError, match='git_command_failed'):
        target.send(pub, raw, deadline())
    assert refs(remote, pub.operation_id) == (None, None)
    assert target.readback(pub).state == 'unknown'
