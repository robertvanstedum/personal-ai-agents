"""Container checks: exact result tree, fixed container shape, cleanup, no Docker.

The engine and loop images are fakes recording calls; the tree materializer
writes real files. The live container run is a staging qualification.
"""
from dataclasses import replace
import json
import os
from pathlib import Path
import struct
from types import SimpleNamespace

import pytest
from core.minimoi_actions.context import ActionContractError
from services.agent_executor_linux.docker_api import Reply, _ENDPOINTS
from services.agent_publisher_runtime.isolated_checks import ContainerChecks, demux, materialize, result_tree
from tests.agent_publisher_git.test_delta_artifact import LIMITS
from tests.agent_publisher_git.test_delta_target import BASE_FILES, rig  # noqa: F401  (fixture)

IMAGE = 'sha256:' + 'e' * 64
CID = 'f' * 64


def frames(*chunks):
    return b''.join(bytes([stream, 0, 0, 0]) + struct.pack('>I', len(data)) + data for stream, data in chunks)


class Engine:
    """Fake Docker API: validates every path against the real allowlist."""
    def __init__(self, workspace_probe):
        self.calls, self.bodies, self.states, self.log = [], [], [], frames((1, b'4 passed\n'))
        self.exit_code, self.oom, self.never_exits, self.probe = 0, False, False, workspace_probe
        self.image_config = {'Env': ['PATH=/usr/local/bin:/usr/bin:/bin', 'PYTHONPATH=/app'], 'Volumes': None}
        self.exists, self.lose_create_reply, self.delete_status, self.drift = False, False, 204, {}

    def request(self, method, path, *, body=None, timeout, maximum=4194304):
        assert _ENDPOINTS[method].fullmatch(path), path
        assert 0 < timeout <= 2
        short = path.split('?')[0].replace(CID, '<id>')
        if 'minimoi-check-' in short:
            short = short.split('minimoi-check-')[0] + '<name>' + ('/json' if short.endswith('/json') else '')
        self.calls.append((method, short))
        if path.startswith('/images/'):
            return Reply(200, json.dumps({'Config': self.image_config}).encode())
        if method == 'DELETE':
            if self.delete_status == 204:
                self.exists = False
            return Reply(self.delete_status, b'')
        if short == '/containers/<name>/json':
            return Reply(200 if self.exists else 404, b'{}')
        if path.startswith('/containers/create'):
            self.bodies.append(body)
            self.exists = True
            self.probe(body['HostConfig']['Mounts'][0]['Source'])
            if self.lose_create_reply:
                raise RuntimeError('engine_delivery_unknown')
            return Reply(201, json.dumps({'Id': CID}).encode())
        if path.endswith('/json'):
            b = self.bodies[-1]
            exited = 'start' in [c[1].rsplit('/', 1)[-1] for c in self.calls] and not self.never_exits
            host = dict(b['HostConfig'], **self.drift)
            return Reply(200, json.dumps({'Image': b['Image'], 'HostConfig': host,
                                          'Config': {'User': b['User'], 'Entrypoint': b['Entrypoint'], 'Cmd': b['Cmd']},
                                          'State': {'Status': 'exited' if exited else 'running',
                                                    'ExitCode': self.exit_code, 'OOMKilled': self.oom}}).encode())
        if '/logs' in path:
            return Reply(200, self.log)
        return Reply(204, b'')


class Images:
    """Fake WorkspaceImages: a plain directory stands in for the loop mount."""
    def __init__(self):
        self.calls, self.mounted, self.mount_raises_after = [], set(), False

    def create(self, image, *, deadline):
        self.calls.append('create')
        image.write_bytes(b'')

    def mount(self, image, point, *, deadline):
        self.calls.append('mount')
        self.mounted.add(point)
        (point / 'lost+found').mkdir(mode=0o700)  # what mkfs leaves
        if self.mount_raises_after:
            raise TimeoutError('mount timed out after the kernel mounted')

    def unmount(self, point, *, deadline):
        self.calls.append('unmount')
        self.mounted.discard(point)
        for folder, dirs, files in os.walk(point, topdown=False):
            for name in files + dirs:
                path = os.path.join(folder, name)
                os.unlink(path) if not os.path.isdir(path) or os.path.islink(path) else os.rmdir(path)

    def proof(self, point, *, deadline):
        return {'filesystem': 'ext4'} if point in self.mounted else None


@pytest.fixture
def checks(rig, tmp_path):  # noqa: F811
    seen = {}

    def probe(source):
        root = Path(source)
        seen['files'] = {str(p.relative_to(root)): (p.is_symlink(), oct(p.lstat().st_mode & 0o777))
                         for p in root.rglob('*')}
        seen['bytes'] = {str(p.relative_to(root)): p.read_bytes() for p in root.rglob('*')
                         if p.is_file() and not p.is_symlink()}
    engine, images = Engine(probe), Images()
    workspace = tmp_path.resolve() / 'checks'
    workspace.mkdir(mode=0o700)

    def runner(**changes):
        args = dict(commands={'unit': ('/opt/executor-tools/build-test-wrapper', '60', 'tests')}, image=IMAGE,
                    engine=engine, images=images, workspace_root=workspace, base_snapshots=rig['snapshots'],
                    repository_id='repo', limits=LIMITS, timeout_s=60, memory_bytes=512 * 1024 ** 2,
                    owner=(os.getuid(), os.getgid()), mountinfo=True)
        args.update(changes)
        return ContainerChecks(**args)
    files = {**BASE_FILES, 'nested/run': ('100755', b'run'), 'tests/test_x.py': ('100644', b'def test(): pass\n'),
             'link': ('120000', b'keep.txt')}
    pub, raw, _ = rig['publication'](files)
    return SimpleNamespace(rig=rig, engine=engine, images=images, workspace=workspace, runner=runner, pub=pub,
                           raw=raw, seen=seen, identity=SimpleNamespace(session='test'))


def test_check_runs_on_exactly_the_result_tree_in_a_locked_down_container(checks):
    [check] = checks.runner().run(checks.pub, checks.raw, checks.identity, checks.rig['kept'])
    assert check.status == 'passed' and check.exit_code == 0 and check.name == 'unit'
    assert checks.rig['kept'].get(check.log_sha256) == b'4 passed\n'
    files = checks.seen['files']
    assert set(files) == {'keep.txt', 'nested', 'nested/run', 'big.bin', 'tests', 'tests/test_x.py', 'link'}
    assert files['nested/run'] == (False, '0o755') and files['keep.txt'] == (False, '0o644')
    assert files['link'][0] is True and checks.seen['bytes']['tests/test_x.py'] == b'def test(): pass\n'
    body = checks.engine.bodies[0]
    host = body['HostConfig']
    assert body['Image'] == IMAGE and body['User'] == '65532:65532' and body['NetworkDisabled'] is True
    assert host['NetworkMode'] == 'none' and host['ReadonlyRootfs'] and host['CapDrop'] == ['ALL']
    assert host['SecurityOpt'] == ['no-new-privileges:true'] and host['Privileged'] is False
    assert [m['Target'] for m in host['Mounts']] == ['/workspace'] and host['Binds'] == []
    assert body['Entrypoint'] == ['/opt/executor-tools/build-test-wrapper'] and body['Cmd'] == ['60', 'tests']
    assert not any('TOKEN' in e or 'KEY' in e for e in body['Env'])
    methods = [c for c in checks.engine.calls if c[0] != 'GET']
    assert methods == [('POST', '/containers/create'), ('POST', '/containers/<id>/start'),
                       ('DELETE', '/containers/<name>')]
    assert body['HostConfig']['Ulimits'][0] == {'Name': 'core', 'Soft': 0, 'Hard': 0}
    assert checks.images.calls == ['create', 'mount', 'unmount'] and list(checks.workspace.iterdir()) == []
    env = json.loads(checks.rig['kept'].get(check.environment_sha256))
    assert env['image'] == IMAGE and env['network'] == 'none' and env['tree'] == checks.pub.result_revision


@pytest.mark.parametrize('case,expected', [('failed', 'failed'), ('oom', 'out_of_memory'), ('output', 'output_limit')])
def test_failure_states_are_recorded_not_passed(checks, case, expected):
    if case == 'failed':
        checks.engine.exit_code = 1
    elif case == 'oom':
        checks.engine.exit_code, checks.engine.oom = 137, True
    else:
        checks.engine.log = frames((1, b'x' * (1024 * 1024)))
    [check] = checks.runner().run(checks.pub, checks.raw, checks.identity, checks.rig['kept'])
    assert check.status == expected


def test_timeout_kills_then_removes(checks, monkeypatch):
    import services.agent_publisher_runtime.isolated_checks as module
    checks.engine.never_exits = True
    monkeypatch.setattr(module, 'POLL_S', .01)
    [check] = checks.runner(timeout_s=1).run(checks.pub, checks.raw, checks.identity, checks.rig['kept'])
    assert check.status == 'timed_out' and check.exit_code is None
    assert ('POST', '/containers/<id>/kill') in checks.engine.calls
    assert ('DELETE', '/containers/<name>') in checks.engine.calls and list(checks.workspace.iterdir()) == []


def test_engine_failure_raises_and_still_cleans_up(checks):
    def broken(*a, **kw):
        raise RuntimeError('engine_delivery_unknown')
    original = checks.engine.request
    checks.engine.request = lambda m, p, **kw: broken() if p.endswith('/start') else original(m, p, **kw)
    with pytest.raises(RuntimeError):
        checks.runner().run(checks.pub, checks.raw, checks.identity, checks.rig['kept'])
    assert ('DELETE', '/containers/<name>') in checks.engine.calls and not checks.engine.exists
    assert checks.images.calls == ['create', 'mount', 'unmount'] and list(checks.workspace.iterdir()) == []


def test_publication_binding_and_profile_refusals(checks):
    runner = checks.runner()
    for pub in (replace(checks.pub, result_revision='a' * 40), replace(checks.pub, base_revision='a' * 40)):
        with pytest.raises(ActionContractError):
            runner.run(pub, checks.raw, checks.identity, checks.rig['kept'])
    with pytest.raises(ActionContractError, match='check_profile_mismatch'):
        runner.run(replace(checks.pub, required_checks=('unit', 'lint')), checks.raw, checks.identity,
                   checks.rig['kept'])
    with pytest.raises(ActionContractError, match='check_repository'):
        checks.runner(repository_id='other').run(checks.pub, checks.raw, checks.identity, checks.rig['kept'])
    assert [c for c in checks.engine.calls if not c[1].startswith('/images/')] == [] and checks.images.calls == []


def test_configuration_refusals(checks):
    for bad in (dict(image='repo:latest'), dict(timeout_s=0), dict(timeout_s=901), dict(memory_bytes=1),
                dict(commands={'unit': ('relative',)}), dict(workspace_root='relative')):
        with pytest.raises(ActionContractError):
            checks.runner(**bad)


def test_materialize_refuses_a_non_empty_workspace_and_never_follows_links(checks, tmp_path):
    entries, read = result_tree(checks.raw, base_snapshots=checks.rig['snapshots'], repository_id='repo',
                                limits=LIMITS, pub=checks.pub)
    full = tmp_path / 'full'
    full.mkdir()
    (full / 'planted').write_text('x')
    with pytest.raises(ActionContractError, match='check_workspace_not_empty'):
        materialize(entries, read, full, owner=(os.getuid(), os.getgid()))
    target = tmp_path / 'outside'
    target.mkdir()
    linked = tmp_path / 'linked'
    linked.symlink_to(target)
    with pytest.raises(OSError):
        materialize(entries, read, linked, owner=(os.getuid(), os.getgid()))
    assert list(target.iterdir()) == []


def test_demux_rejects_bad_framing():
    assert demux(frames((1, b'a'), (2, b'b'))) == b'ab'
    with pytest.raises(ActionContractError):
        demux(b'\x05\x00\x00\x00\x00\x00\x00\x01x')
    with pytest.raises(ActionContractError):
        demux(b'\x01\x00\x00\x00' + struct.pack('>I', 100) + b'short')


def test_engine_allowlist_is_narrow():
    name = 'minimoi-check-12345678-1234-1234-1234-123456789abc'
    assert _ENDPOINTS['DELETE'].fullmatch(f'/containers/{name}?force=1&v=1')
    assert not _ENDPOINTS['DELETE'].fullmatch('/containers/' + CID + '?force=1&v=1')
    assert not _ENDPOINTS['DELETE'].fullmatch('/containers/minimoi-exec-12345678-1234-1234-1234-123456789abc-cli?force=1&v=1')
    assert not _ENDPOINTS['DELETE'].fullmatch('/containers/minimoi-check-x?force=1')
    assert not _ENDPOINTS['DELETE'].fullmatch('/images/sha256:' + CID)
    assert _ENDPOINTS['POST'].fullmatch('/containers/create?name=minimoi-check-12345678-1234-1234-1234-123456789abc')
    assert not _ENDPOINTS['POST'].fullmatch('/containers/create?name=minimoi-check-x')


def run(checks, **changes):
    return checks.runner(**changes).run(checks.pub, checks.raw, checks.identity, checks.rig['kept'])


def test_lost_create_reply_still_removes_the_container_by_name(checks):
    checks.engine.lose_create_reply = True
    with pytest.raises(RuntimeError):
        run(checks)
    assert ('DELETE', '/containers/<name>') in checks.engine.calls and not checks.engine.exists
    assert list(checks.workspace.iterdir()) == []


def test_container_that_will_not_go_away_is_an_error_not_a_result(checks, monkeypatch):
    import services.agent_publisher_runtime.isolated_checks as module
    monkeypatch.setattr(module, 'GRACE_S', .3)
    monkeypatch.setattr(module, 'POLL_S', .05)
    checks.engine.delete_status = 409
    with pytest.raises(ActionContractError, match='check_container_not_removed'):
        run(checks)
    assert list(checks.workspace.iterdir()) == []


def test_mount_that_timed_out_after_mounting_is_still_unmounted(checks):
    checks.images.mount_raises_after = True
    with pytest.raises(TimeoutError):
        run(checks)
    assert checks.images.calls == ['create', 'mount', 'unmount'] and list(checks.workspace.iterdir()) == []


def test_unreadable_log_is_never_a_pass(checks):
    checks.engine.log = b'\x01\x00\x00\x00' + struct.pack('>I', 100) + b'cut'
    [check] = run(checks)
    assert check.status == 'log_unavailable'


@pytest.mark.parametrize('config', [{'Volumes': {'/workspace/x': {}}}, {'Env': ['LD_PRELOAD=/evil.so']}])
def test_image_with_volumes_or_unexpected_environment_is_refused(checks, config):
    checks.engine.image_config = dict(checks.engine.image_config, **config)
    with pytest.raises(ActionContractError, match='check_image_shape'):
        run(checks)
    assert checks.images.calls == []


@pytest.mark.parametrize('drift', [{'NetworkMode': 'bridge'}, {'Privileged': True}, {'Mounts': []}])
def test_daemon_drift_from_the_requested_shape_refuses(checks, drift):
    checks.engine.drift = drift
    with pytest.raises(ActionContractError, match='check_engine_drift'):
        run(checks)
    assert not [c for c in checks.engine.calls if c[1].endswith('/start')] and not checks.engine.exists


def test_lost_and_found_is_removed_and_large_trees_stay_within_file_limits(checks, tmp_path):
    import resource
    files = {f'{"/".join(f"d{j}" for j in range(i % 7 + 1))}/n{i}/f.txt': ('100644', b'x') for i in range(600)}
    pub, raw, _ = checks.rig['publication'](files)
    entries, read = result_tree(raw, base_snapshots=checks.rig['snapshots'], repository_id='repo', limits=LIMITS,
                                pub=pub)
    assert sum(1 for m, _ in entries.values() if m == '40000') > 600
    root = tmp_path / 'ws'
    root.mkdir()
    (root / 'lost+found').mkdir(mode=0o700)
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    inherited = len(os.listdir('/dev/fd'))  # earlier tests of the same run may still hold files
    resource.setrlimit(resource.RLIMIT_NOFILE, (inherited + 110, hard))
    try:
        materialize(entries, read, root, owner=(os.getuid(), os.getgid()))
    finally:
        resource.setrlimit(resource.RLIMIT_NOFILE, (soft, hard))
    assert not (root / 'lost+found').exists() and (root / 'd0' / 'n0' / 'f.txt').read_bytes() == b'x'
    assert oct((root / 'd0').stat().st_mode & 0o777) == '0o755'
