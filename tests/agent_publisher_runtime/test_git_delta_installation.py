"""Installed git_delta target: approved config validation and composition, no PG.

The composed target is the one Runtime hands to Publisher; this proves the
installation path builds it from approved config alone and that it publishes
and reads back against a disposable local bare remote.
"""
from dataclasses import replace
import hashlib
import os
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from core.agent_publisher.contracts import Publication
from core.agent_publisher.git_base import BaseSnapshot, RawGitObject, write_base_snapshot
from core.agent_publisher.git_delta_artifact import AtomicRefSet, GitDeltaArtifact
from core.agent_publisher.git_delta_target import GitDeltaPushTarget, install_base_store
from core.agent_publisher.retained import Retained
from core.mc_tools.policy import compile_policy
from services.agent_publisher_runtime.composition import compose_local_targets
from services.agent_publisher_runtime.installation import InstallationUnavailable, PublisherInstallation, canonical
from tests.agent_publisher_git.test_delta_artifact import LIMITS, commit, tree_objects
from tests.agent_publisher_git.test_delta_target import deadline, git
from tests.mc_tools.test_policy import EXAMPLE, authority

LIMIT_FIELDS = dict(zip(('max_new_objects', 'max_new_raw_bytes', 'max_object_bytes', 'max_result_entries',
                         'max_result_path_bytes', 'max_result_depth', 'max_tree_walks', 'max_manifest_bytes',
                         'max_base_bytes', 'max_base_objects'), (getattr(LIMITS, f) for f in LIMITS.__dataclass_fields__)))
EPOCH = str(uuid4())


def write(p, value):
    p.write_bytes(canonical(value))
    p.chmod(0o600)
    return str(p)


@pytest.fixture
def setup(tmp_path):
    root = tmp_path.resolve() / 'operator'
    root.mkdir(mode=0o700)
    for n in ('identity', 'tasks', 'kept', 'kept/objects', 'kept/references', 'disposable', 'stores', 'snapshots'):
        (root / n).mkdir(mode=0o700)
    remote = root / 'disposable' / 'remote.git'
    git(remote, 'init', '--bare', '--template=', str(remote))
    tree, objects = tree_objects({'keep.txt': ('100644', b'keep')})
    head = commit(tree, message='base')
    for obj in (*objects.values(), head):
        git(remote, 'hash-object', '-w', '-t', obj.kind, '--stdin', data=obj.data)
    git(remote, 'update-ref', 'refs/heads/main', head.oid)
    capture = root / 'snapshots' / 'capture'
    capture.mkdir(mode=0o700)
    ref = write_base_snapshot(root=capture, repository_id='repo', base_commit=RawGitObject('commit', head.data),
                              objects=objects.values(), limits=LIMITS)
    capture.rename(root / 'snapshots' / ref.snapshot_sha256)
    base = BaseSnapshot.open_verified(root=str(root / 'snapshots' / ref.snapshot_sha256), reference=ref, limits=LIMITS)
    install_base_store(root / 'stores', base)
    policy = compile_policy(canonical(EXAMPLE), canonical(authority(EXAMPLE)))
    target = dict(kind='git_delta', version='absent', repository_id='repo', remote=str(remote),
                  base_stores=str(root / 'stores'), base_snapshots=str(root / 'snapshots'), limits=dict(LIMIT_FIELDS))
    config = dict(schema='minimoi.publisher-installation/1', mode='local_disposable', installation='install',
                  environment='dev', restore_epoch=EPOCH, principal='principal', task_id='task', data_scope='personal',
                  identity_root=str(root / 'identity'), task_root=str(root / 'tasks'), retained_root=str(root / 'kept'),
                  disposable_root=str(root / 'disposable'), mc_policy_file=write(root / 'mc.json', EXAMPLE),
                  mc_authority_file=write(root / 'mc-approval.json', authority(EXAMPLE)), activation_version=policy.version,
                  publisher_policy=dict(required_checks=['unit'], different_review_family=True, different_failure_domain=True),
                  role_requirements={role: dict(profile='profile', runtime_digest='e' * 64)
                                     for role in ('author', 'test', 'review', 'publisher', 'verifier')},
                  credentials=dict(publisher='publisher.token', verifier='verifier.token', broker='broker.token'),
                  broker_binding_id='bind-runtime-broker', checks=dict(unit=['/usr/bin/true']), timeout_s=5,
                  targets={'github-test': target}, worker_id='publisher-service',
                  candidate_contract='minimoi.publication_candidate/1')

    for name in ('check-workspaces', 'registry', 'ownership'):
        (root / name).mkdir(mode=0o700)
    check = dict(kind='container', engine_socket='/run/docker.sock', engine_version='1.47', image='sha256:' + 'e' * 64,
                 workspace_root=str(root / 'check-workspaces'), base_snapshots=str(root / 'snapshots'),
                 repository_id='repo', limits=dict(LIMIT_FIELDS), timeout_s=600, memory_bytes=1024 ** 3)
    review = dict(registry_root=str(root / 'registry'), ownership_directory=str(root / 'ownership'),
                  base_snapshots=str(root / 'snapshots'), profile_digest='sha256:' + 'a' * 64,
                  author_worker_ref='author', repository_id='repo', limits=dict(LIMIT_FIELDS), minutes=15,
                  cost_cap_usd=1, step_deadline_s=3600)
    runners = dict(check_runner=check, review_runner=review)

    def load(change=None, **more):
        doc = canonical_copy(dict(config, **more))
        if change:
            change(doc['targets']['github-test'])
        cp = write(root / 'publisher.json', doc)
        approval = dict(schema='minimoi.publisher-installation-approval/1', installation='install', environment='dev',
                        restore_epoch=EPOCH, principal='principal', config_sha256=hashlib.sha256(canonical(doc)).hexdigest(),
                        approved_by='synthetic-owner', approved_at='2026-12-05T00:00:00Z', ref='synthetic-reviewed-config')
        return PublisherInstallation.load(cp, write(root / 'publisher-approval.json', approval))

    yield SimpleNamespace(root=root, remote=remote, head=head, base=base, load=load, runners=runners)
    for folder, dirs, _ in os.walk(root):
        for name in dirs:
            if not os.path.islink(os.path.join(folder, name)):
                os.chmod(os.path.join(folder, name), 0o700)


def canonical_copy(value):
    import json
    return json.loads(canonical(value))


def test_installed_config_composes_the_delta_target_that_publishes_and_reads_back(setup):
    installation = setup.load()
    kept = Retained(installation.config['retained_root'])
    _, targets = compose_local_targets(installation, SimpleNamespace(kept=kept), connect=None)
    target = targets['github-test']
    assert type(target) is GitDeltaPushTarget and target.credential is None and target.local
    operation = str(uuid4())
    t, objs = tree_objects({'keep.txt': ('100644', b'keep'), 'new.txt': ('100644', b'new')})
    result = commit(t, setup.head.oid, 'result')
    new = tuple(o for o in objs.values() if setup.base.metadata(o.oid) is None)
    raw = GitDeltaArtifact.create(base=setup.base, result_commit=result, new_objects=new,
                                  effect=AtomicRefSet('repo', operation), limits=LIMITS)
    pub = Publication(operation_id=operation, principal_id='principal', environment='dev', installation_id='install',
                      restore_epoch=EPOCH, task_id='task', control_version='1', artifact_sha256=kept.put(raw),
                      base_revision=setup.head.oid, result_revision=result.oid, target='github-test',
                      target_version='absent', quality_ref=str(uuid4()), required_checks=('unit',))
    target.send(pub, raw, deadline())
    assert target.readback(pub).state == 'matched'
    assert git(setup.remote, 'rev-parse', 'refs/heads/publisher/' + operation).strip().decode() == result.oid


def test_https_remote_takes_a_named_identity_file_only(setup):
    url = 'https://github.com/example/disposable-e2e.git'
    with pytest.raises(InstallationUnavailable):
        setup.load(lambda t: t.update(remote=url), **setup.runners)
    for bad in ('/abs/token', '../token', 'a/b'):
        with pytest.raises(InstallationUnavailable):
            setup.load(lambda t, bad=bad: t.update(remote=url, credential=bad), **setup.runners)
    for bad in ('https://github.com/example/repo', 'https://evil.example/o/r.git', 'https://github.com/o/r.git/x'):
        with pytest.raises(InstallationUnavailable):
            setup.load(lambda t, bad=bad: t.update(remote=bad, credential='github.token'), **setup.runners)
    installation = setup.load(lambda t: t.update(remote=url, credential='github.token'), **setup.runners)
    _, targets = compose_local_targets(installation, SimpleNamespace(kept=Retained(installation.config['retained_root'])), None)
    target = targets['github-test']
    assert not target.local and target.remote == url
    assert target.credential.path == setup.root / 'identity' / 'github.token'
    assert 'token' not in repr(installation.config['targets']['github-test']['remote'])


def test_a_target_on_github_needs_the_closed_checks_and_the_reviewer_seat(setup):
    def github(t):
        t.update(remote='https://github.com/example/disposable-e2e.git', credential='github.token')
    for missing in (('check_runner',), ('review_runner',), ('check_runner', 'review_runner')):
        with pytest.raises(InstallationUnavailable, match='remote_target_runners'):
            setup.load(github, **{k: v for k, v in setup.runners.items() if k not in missing})
    assert setup.load(github, **setup.runners) and setup.load()  # a disposable remote on this machine needs neither


def test_local_remote_must_be_disposable_and_uncredentialed(setup):
    with pytest.raises(InstallationUnavailable):
        setup.load(lambda t: t.update(credential='github.token'))
    outside = setup.root / 'stores'
    with pytest.raises(InstallationUnavailable):
        setup.load(lambda t: t.update(remote=str(outside)))
    with pytest.raises(InstallationUnavailable):
        setup.load(lambda t: t.update(remote=str(setup.root / 'disposable')))


def test_limits_and_versions_are_bounded(setup):
    with pytest.raises(InstallationUnavailable):
        setup.load(lambda t: t['limits'].update(max_new_objects=10 ** 9))
    with pytest.raises(InstallationUnavailable):
        setup.load(lambda t: t['limits'].pop('max_base_objects'))
    with pytest.raises(InstallationUnavailable):
        setup.load(lambda t: t.update(version='a' * 40))
    with pytest.raises(InstallationUnavailable):
        setup.load(lambda t: t.update(base_stores=str(setup.root / 'missing')))


def test_group_writable_base_store_root_is_refused(setup):
    (setup.root / 'stores').chmod(0o770)
    with pytest.raises(InstallationUnavailable):
        setup.load()


def test_git_credential_may_not_reuse_a_partner_identity_file(setup):
    url = 'https://github.com/example/disposable-e2e.git'
    for name in ('publisher.token', 'verifier.token', 'broker.token'):
        with pytest.raises(InstallationUnavailable):
            setup.load(lambda t, name=name: t.update(remote=url, credential=name), **setup.runners)


def test_github_draft_composes_on_the_https_delta_target_only(setup):
    from core.agent_publisher.github_draft import GitHubDraftTarget
    url = 'https://github.com/example/disposable-e2e.git'

    def with_draft(remote=url, credential='github.token', **draft):
        def change(t):
            t.update(remote=remote, **({'credential': credential} if credential else {}))
        installation = setup.load(change, **setup.runners)
        return installation, dict(kind='github_draft', version='absent', prerequisite_target_id='github-test',
                                  base_branch='main', author_login='publisher-bot', **draft)

    import json
    installation, draft = with_draft()
    doc = json.loads((setup.root / 'publisher.json').read_bytes())
    doc['targets']['draft'] = draft
    loaded = reload(setup, doc)
    _, targets = compose_local_targets(loaded, SimpleNamespace(kept=Retained(doc['retained_root'])), None)
    t = targets['draft']
    assert type(t) is GitHubDraftTarget and (t.owner, t.repo, t.base_branch) == ('example', 'disposable-e2e', 'main')
    assert t.git is targets['github-test'] and t.api.credential.path == setup.root / 'identity' / 'github.token'
    for bad in (dict(base_branch='a..b'), dict(base_branch='x.lock'), dict(base_branch='refs/heads/main'),
                dict(prerequisite_target_id='missing'), dict(author_login='bad login')):
        with pytest.raises(InstallationUnavailable):
            reload(setup, dict(doc, targets=dict(doc['targets'], draft=dict(draft, **bad))))
    local = json.loads((setup.root / 'publisher.json').read_bytes())
    local['targets']['github-test'] = dict(local['targets']['github-test'], remote=str(setup.remote))
    local['targets']['github-test'].pop('credential')
    with pytest.raises(InstallationUnavailable):  # a local qualification remote has no GitHub API
        reload(setup, dict(local, targets=dict(local['targets'], draft=draft)))


def reload(setup, doc):
    cp = write(setup.root / 'publisher.json', doc)
    approval = dict(schema='minimoi.publisher-installation-approval/1', installation='install', environment='dev',
                    restore_epoch=EPOCH, principal='principal', config_sha256=hashlib.sha256(canonical(doc)).hexdigest(),
                    approved_by='synthetic-owner', approved_at='2026-12-05T00:00:00Z', ref='synthetic-reviewed-config')
    return PublisherInstallation.load(cp, write(setup.root / 'publisher-approval.json', approval))


def test_container_check_runner_composes_from_approved_config(setup):
    import json
    from services.agent_publisher_runtime.isolated_checks import ContainerChecks
    from core.agent_publisher.local_checks import LocalChecks
    doc = json.loads((setup.load() and (setup.root / 'publisher.json')).read_bytes())
    checks, _ = compose_local_targets(reload(setup, doc), SimpleNamespace(kept=Retained(doc['retained_root'])), None)
    assert type(checks) is LocalChecks
    runner = setup.runners['check_runner']
    checks, _ = compose_local_targets(reload(setup, dict(doc, check_runner=runner)),
                                      SimpleNamespace(kept=Retained(doc['retained_root'])), None)
    assert type(checks) is ContainerChecks and checks.timeout_s == 600 and checks.image == runner['image']
    assert checks.commands == {'unit': ('/usr/bin/true',)}
    for bad in (dict(image='minimoi/tools:latest'), dict(timeout_s=901), dict(engine_version='2'),
                dict(workspace_root=str(setup.root / 'missing')), dict(limits=dict(LIMIT_FIELDS, max_new_objects=10 ** 9)),
                dict(extra=True), dict(workspace_root=str(setup.root / 'snapshots')),
                dict(workspace_root=str(setup.root / 'disposable'))):
        with pytest.raises(InstallationUnavailable):
            reload(setup, dict(doc, check_runner=dict(runner, **bad)))


def test_review_runner_comes_from_approved_config_only(setup):
    import json
    doc = json.loads((setup.load() and (setup.root / 'publisher.json')).read_bytes())
    runner = setup.runners['review_runner']
    assert reload(setup, dict(doc, review_runner=runner)).config['review_runner'] == runner
    for bad in (dict(registry_root=str(setup.root / 'missing')), dict(ownership_directory=doc['task_root']),
                dict(registry_root=doc['retained_root']), dict(base_snapshots=str(setup.root)),
                dict(profile_digest='latest'), dict(limits=dict(LIMIT_FIELDS, max_new_objects=10 ** 9)),
                dict(minutes=31), dict(cost_cap_usd=3), dict(step_deadline_s=1), dict(extra=True)):
        with pytest.raises(InstallationUnavailable):
            reload(setup, dict(doc, review_runner=dict(runner, **bad)))
