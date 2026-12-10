"""Local logic tests only. Fake Docker is NOT Linux isolation evidence."""
import copy
import io
import json
from pathlib import Path
import subprocess
import sys
import tarfile
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'scripts/agent_framework_qualification'))
import bundle
import qualify as q

IMAGE = 'sha256:' + 'a' * 64
RUN = '1' * 32


def fixture(role='executor'):
    uid = 65531 if role == 'executor' else 65532
    return {'id': ('b' if role == 'executor' else 'c') * 64, 'image': IMAGE,
            'user': f'{uid}:{uid}', 'labels': {q.LABEL: RUN, q.LABEL + '.role': role},
            'mounts': [], 'state': {'Running': True, 'Pid': 123},
            'host': {'NetworkMode': 'none', 'IpcMode': 'none', 'CgroupnsMode': 'private',
                     'ReadonlyRootfs': True, 'Privileged': False, 'Memory': 134217728,
                     'MemorySwap': 134217728, 'NanoCpus': 500000000, 'PidsLimit': 16,
                     'CapDrop': ['ALL'], 'SecurityOpt': ['no-new-privileges'],
                     'Tmpfs': {'/work': f'rw,noexec,nosuid,nodev,size=8m,mode=0700,uid={uid},gid={uid}'},
                     'RestartPolicy': {'Name': 'no'}}}


def image():
    return {'id': IMAGE, 'os': 'linux', 'architecture': 'amd64', 'env': ['PATH=/usr/local/bin:/usr/bin:/bin'],
            'volumes': None, 'healthcheck': None}


def probe(role):
    names = q.PROBE_CHECKS | ({'peer_root_denied'} if role == 'executor' else set())
    return {'schema': 'minimoi.isolation.probe.v1', 'role': role, 'uid': 65531 if role == 'executor' else 65532,
            'checks': dict.fromkeys(names, True),
            'namespaces': {key: f'{key}:[{10 if role == "publisher" else 20}]' for key in ('pid', 'mnt', 'net')}}


@pytest.mark.parametrize('role', ['executor', 'publisher'])
def test_fixture_command_has_no_host_mount_or_network_or_secret_source(role):
    args = q.create_args(IMAGE, RUN, role, 'synthetic code')
    assert '--pull=never' in args and '--network=none' in args
    assert '--read-only' in args and '--memory=128m' in args
    assert not set(args) & {'--privileged', '-v', '--volume', '--mount', '--env-file', '--device', '--pid=host'}
    assert args[-4:] == ['-I', '-u', '-c', 'synthetic code']
    assert args[args.index('--entrypoint=/usr/local/bin/python3') + 1] == IMAGE
    assert all('TOKEN' not in arg and 'AWS_' not in arg for arg in args)


@pytest.mark.parametrize('change', [
    {'id': 'sha256:' + 'b'*64}, {'os': 'windows'}, {'env': ['AWS_SECRET_ACCESS_KEY=synthetic']},
    {'env': ['GH_TOKEN=synthetic']}, {'env': ['UNKNOWN=something']}, {'volumes': {'/data': {}}},
    {'healthcheck': {'Test': ['CMD', 'wget', 'https://example.invalid']}}
])
def test_rejects_nonfixture_images(change):
    value = image()
    value.update(change)
    with pytest.raises(q.Refused):
        q.validate_image(value, IMAGE)


def test_minimal_image_and_explicit_disabled_healthcheck():
    q.validate_image(image(), IMAGE)
    value = image()
    value['healthcheck'] = {'Test': ['NONE']}
    q.validate_image(value, IMAGE)


@pytest.mark.parametrize('key,value', [
    ('NetworkMode', 'host'), ('IpcMode', 'host'), ('PidMode', 'host'), ('CgroupnsMode', 'host'),
    ('ReadonlyRootfs', False), ('Privileged', True), ('Memory', 0), ('MemorySwap', -1),
    ('PidsLimit', 0), ('NanoCpus', 0), ('Binds', ['/var/run/docker.sock:/var/run/docker.sock']),
    ('VolumesFrom', ['portal']), ('Devices', [{'PathOnHost': '/dev/sda'}]),
    ('DeviceRequests', [{'Driver': 'nvidia'}]), ('CapAdd', ['SYS_ADMIN']),
    ('CapDrop', []), ('SecurityOpt', ['no-new-privileges:false']), ('Tmpfs', {'/work': 'rw,size=2g'}),
    ('RestartPolicy', {'Name': 'always'})
])
def test_effective_config_refuses_every_boundary_relaxation(key, value):
    info = fixture()
    info['host'][key] = value
    with pytest.raises(q.Refused):
        q.validate_container(info, IMAGE, RUN, 'executor')


def test_effective_config_rejects_foreign_mount_user_and_label():
    for field, value in [('mounts', [{'Type': 'bind', 'Source': '/home'}]), ('user', '0'),
                         ('labels', {q.LABEL: 'foreign'}), ('image', 'sha256:'+'d'*64)]:
        info = fixture()
        info[field] = value
        with pytest.raises(q.Refused):
            q.validate_container(info, IMAGE, RUN, 'executor')


@pytest.mark.parametrize('role', ['executor', 'publisher'])
def test_effective_config_accepts_exact_fixture(role):
    q.validate_container(fixture(role), IMAGE, RUN, role)


def test_probe_requires_all_assertions_boolean_and_correct_role():
    value = probe('executor')
    q.validate_probe(value, 'executor')
    for mutation in ('missing', 'false', 'truthy', 'identity', 'uid', 'namespaces'):
        changed = copy.deepcopy(value)
        if mutation == 'missing':
            changed['checks'].pop('peer_root_denied')
        elif mutation == 'false':
            changed['checks']['egress_denied'] = False
        elif mutation == 'truthy':
            changed['checks']['egress_denied'] = 'true'
        elif mutation == 'identity':
            changed['role'] = 'publisher'
        elif mutation == 'uid':
            changed['uid'] = 0
        else:
            changed['namespaces'] = {}
        with pytest.raises(q.Refused):
            q.validate_probe(changed, 'executor')


class CleanupDocker:
    def __init__(self, info=None, failed=False):
        self.info = info or fixture()
        self.present = True
        self.failed = failed
        self.calls = []
    def ids(self):
        if self.failed:
            raise q.Refused('daemon_unavailable')
        return {self.info['id']} if self.present else set()
    def inspect(self, ref):
        return self.info
    def call(self, args):
        self.calls.append(args)
        if args[0] == 'ps':
            return self.info['id'] if self.present else ''
        if args[0] == 'rm':
            self.present = False
            return self.info['id']
        raise AssertionError(args)


def test_cleanup_removes_only_exact_owned_container():
    docker = CleanupDocker()
    result = q.cleanup(docker, {'executor': fixture()['id']}, IMAGE, RUN)
    assert result == [{'role': 'executor', 'cid': fixture()['id'], 'removed': True}]
    assert docker.calls == [['rm', '--force', fixture()['id']]]


@pytest.mark.parametrize('change', [{'image': 'sha256:' + 'd'*64}, {'labels': {q.LABEL: 'foreign'}},
                                    {'labels': {q.LABEL: RUN, q.LABEL+'.role': 'publisher'}}])
def test_cleanup_never_removes_foreign_identity(change):
    info = fixture()
    info.update(change)
    docker = CleanupDocker(info)
    assert q.cleanup(docker, {'executor': info['id']}, IMAGE, RUN)[0]['removed'] is False
    assert not any(c[0] == 'rm' for c in docker.calls)


def test_lost_create_response_reconciles_exact_unique_name():
    docker = CleanupDocker()
    name = f'minimoi-qual-{RUN}-executor'
    assert q.cleanup(docker, {'executor': name}, IMAGE, RUN)[0]['removed']
    assert docker.calls[0][-1] == f'name=^/{name}$'


def test_cleanup_daemon_failure_is_not_absence():
    docker = CleanupDocker(failed=True)
    assert q.cleanup(docker, {'executor': fixture()['id']}, IMAGE, RUN)[0]['removed'] is False
    assert docker.calls == []


def test_cleanup_confirmed_absence_is_idempotent():
    docker = CleanupDocker()
    docker.present = False
    assert q.cleanup(docker, {'executor': fixture()['id']}, IMAGE, RUN)[0]['removed']
    assert docker.calls == []


def test_docker_uses_local_socket_empty_config_and_filtered_environment(tmp_path, monkeypatch):
    binary = tmp_path / 'docker'
    binary.touch()
    monkeypatch.setenv('DOCKER_HOST', 'tcp://not-allowed:2375')
    monkeypatch.setenv('AWS_SECRET_ACCESS_KEY', 'synthetic-private')
    run = Mock(return_value=SimpleNamespace(returncode=0, stdout='ok', stderr=''))
    monkeypatch.setattr(q.subprocess, 'run', run)
    docker = q.Docker(str(binary), tmp_path)
    assert docker.call(['version']) == 'ok'
    args, options = run.call_args
    assert args[0][1:3] == ['--host', 'unix:///var/run/docker.sock']
    assert options['env'] == {'PATH': '/usr/local/bin:/usr/bin:/bin', 'HOME': str(tmp_path), 'LANG': 'C.UTF-8'}
    assert options['stdin'] == subprocess.DEVNULL


def test_docker_errors_do_not_emit_raw_stderr(tmp_path, monkeypatch):
    binary = tmp_path / 'docker'
    binary.touch()
    monkeypatch.setattr(q.subprocess, 'run', Mock(return_value=SimpleNamespace(returncode=1, stdout='', stderr='SYNTHETIC_SECRET')))
    with pytest.raises(q.Refused, match='docker_command_refused') as error:
        q.Docker(str(binary), tmp_path).call(['version'])
    assert 'SECRET' not in str(error.value)


def test_admission_refuses_low_disk_and_busy_lock(tmp_path, monkeypatch):
    lock = str(tmp_path / 'heavy.lock')
    monkeypatch.setattr(q.shutil, 'disk_usage', lambda _: SimpleNamespace(free=2*2**30))
    with pytest.raises(q.Refused, match='disk_reserve'):
        with q.admission(lock):
            pytest.fail('must not enter')
    monkeypatch.setattr(q.shutil, 'disk_usage', lambda _: SimpleNamespace(free=3*2**30))
    with q.admission(lock):
        with pytest.raises(q.Refused, match='occupied'):
            with q.admission(lock):
                pytest.fail('must not steal lock')
    with q.admission(lock):
        pass


def test_admission_rejects_symlink_lock(tmp_path):
    target = tmp_path / 'target'
    target.touch()
    lock = tmp_path / 'lock'
    lock.symlink_to(target)
    with pytest.raises(OSError):
        with q.admission(str(lock)):
            pytest.fail('must not follow symlink')


def test_bundle_is_deterministic_and_extracts_only_verified_files(tmp_path):
    first, second = tmp_path/'first.tar', tmp_path/'second.tar'
    bundle.prepare(first, 'a'*64)
    bundle.prepare(second, 'a'*64)
    assert first.read_bytes() == second.read_bytes()
    bundle.verify_archive(first, tmp_path/'extracted')
    assert bundle.verify_directory(tmp_path/'extracted')['candidate_sha256'] == 'a'*64
    with pytest.raises(FileExistsError):
        bundle.prepare(first, 'a'*64)
    (tmp_path/'extracted'/'probe.py').write_text('changed')
    with pytest.raises(ValueError, match='digest'):
        bundle.verify_directory(tmp_path/'extracted')


@pytest.mark.parametrize('kind', ['traversal', 'symlink', 'duplicate', 'large', 'bad_digest'])
def test_bundle_rejects_unsafe_archive_before_creating_destination(tmp_path, kind):
    good = tmp_path/'good.tar'
    bundle.prepare(good, 'a'*64)
    with tarfile.open(good) as source:
        members = [(m, source.extractfile(m).read()) for m in source]
    if kind == 'duplicate':
        members[-1] = members[0]
    elif kind == 'traversal':
        members[0][0].name = '../escape'
    elif kind == 'symlink':
        members[0][0].type = tarfile.SYMTYPE
        members[0][0].linkname = '/tmp/escape'
    elif kind == 'large':
        members[0][0].size = 250001
        members[0] = (members[0][0], b'x'*250001)
    else:
        m, _ = members[0]
        m.size = 7
        members[0] = (m, b'changed')
    bad = tmp_path/'bad.tar'
    with tarfile.open(bad, 'w') as archive:
        for member, data in members:
            archive.addfile(member, io.BytesIO(data))
    with pytest.raises(ValueError):
        bundle.verify_archive(bad, tmp_path/'out')
    assert not (tmp_path/'out').exists()


def test_nonlinux_main_emits_blocked_not_pass(tmp_path, monkeypatch):
    monkeypatch.setattr(q, 'verify_directory', lambda _: {'candidate_sha256': 'a'*64, 'files': {}})
    monkeypatch.setattr(q.platform, 'system', lambda: 'Darwin')
    docker = Mock(side_effect=AssertionError('must not contact Docker'))
    monkeypatch.setattr(q, 'Docker', docker)
    evidence = tmp_path/'evidence'
    assert q.main(['--image', IMAGE, '--evidence', str(evidence), '--shared-heavy-lock', str(tmp_path/'lock'), '--attest-fixture-image']) == 2
    report = json.loads((evidence/'result.json').read_text())
    assert report['overall'] == 'BLOCKED'
    assert report['checks']['executor_denials']['status'] == 'NOT RUN'
    assert report['counts']['PASS'] == 0
    docker.assert_not_called()


@pytest.mark.parametrize('args', [[], ['--image', 'python:latest'], ['--image', IMAGE]])
def test_cli_refuses_missing_attestation_or_unpinned_image(args, tmp_path):
    with pytest.raises(SystemExit):
        q.main(args + ['--evidence', str(tmp_path/'evidence'), '--shared-heavy-lock', str(tmp_path/'lock')])
    assert not (tmp_path/'evidence').exists()


def test_termination_requires_three_processes_and_checks_pid_reuse(monkeypatch):
    docker = Mock()
    docker.call.side_effect = ['PID PPID\n101 1\n102 101\n103 102', 'stopped']
    docker.inspect.return_value = {'state': {'Running': False, 'Pid': 0}}
    stamps = {101: iter(['one', None, None]), 102: iter(['two', 'new', 'new']), 103: iter(['three', None, None])}
    monkeypatch.setattr(q, 'process_stamp', lambda pid: next(stamps[pid]))
    assert q.stop_and_prove(docker, 'b'*64)['all_original_processes_gone']
    assert docker.call.call_args_list[1].args[0] == ['stop', '--time', '1', 'b'*64]


def test_termination_refuses_missing_descendants():
    docker = Mock()
    docker.call.return_value = 'PID PPID\n101 1'
    with pytest.raises(q.Refused, match='descendants_not_observed'):
        q.stop_and_prove(docker, 'b'*64)
    assert docker.call.call_count == 1


def test_lost_create_with_no_container_visible_stays_unconfirmed():
    docker = CleanupDocker()
    docker.present = False
    name = f'minimoi-qual-{RUN}-executor'
    result = q.cleanup(docker, {'executor': name}, IMAGE, RUN)
    assert result == [{'role': 'executor', 'ref': name, 'removed': False, 'reason': 'create_outcome_unknown'}]
    assert not any(c[0] == 'rm' for c in docker.calls)
    # The daemon may complete create after the failed call/first empty lookup.
    docker.present = True
    assert q.cleanup(docker, {'executor': name}, IMAGE, RUN)[0]['removed']


class LifecycleDocker:
    def __init__(self, failure=None, add_peer=False):
        self.containers = {}
        self.commands = []
        self.failure = failure
        self.add_peer = add_peer
        self.peer = {'id': 'd'*64, 'image': 'sha256:'+'e'*64, 'started': 'unchanged', 'running': True, 'restarts': 0}
    def ids(self):
        extra = {'e'*64} if self.add_peer and self.commands else set()
        return {self.peer['id'], *self.containers} | extra
    def inspect(self, ref, view=None):
        if ref == self.peer['id']:
            return dict(self.peer)
        return self.containers[ref]
    def call(self, args, **kwargs):
        self.commands.append(args)
        command = args[0]
        if command == 'version':
            return json.dumps({'Os': 'linux', 'Version': '25.0.18', 'ApiVersion': '1.44'})
        if command == 'info':
            return json.dumps('/synthetic/docker')
        if command == 'image':
            return json.dumps(image())
        if command == 'create':
            role = 'executor' if args[args.index('--name')+1].endswith('-executor') else 'publisher'
            info = fixture(role)
            self.containers[info['id']] = info
            if self.failure == 'create' and role == 'executor':
                raise q.Refused('docker_unavailable_or_timeout')
            return info['id']
        if command == 'start':
            return args[1]
        if command == 'logs':
            role = self.containers[args[-1]]['labels'][q.LABEL+'.role']
            value = probe(role)
            if self.failure == 'probe' and role == 'executor':
                value['checks']['egress_denied'] = False
            return json.dumps(value)
        if command == 'rm':
            if self.failure == 'cleanup':
                raise q.Refused('docker_unavailable_or_timeout')
            self.containers.pop(args[-1])
            return args[-1]
        if command == 'ps':
            role = 'executor' if args[-1].endswith('-executor$') else 'publisher'
            info = fixture(role)
            return info['id'] if info['id'] in self.containers else ''
        raise AssertionError(args)


class SyntheticSocket:
    def __init__(self, *args):
        pass
    def __enter__(self):
        return self
    def __exit__(self, *args):
        pass
    def bind(self, *args):
        pass
    def listen(self, *args):
        pass
    def connect(self, *args):
        pass
    def accept(self):
        return SyntheticSocket(), None
    def close(self):
        pass


def lifecycle(monkeypatch, tmp_path, failure=None):
    monkeypatch.setattr(q, 'memory_available', lambda: 2**31)
    monkeypatch.setattr(q.socket, 'socket', SyntheticSocket)
    monkeypatch.setattr(q,'fixture_socket_path',lambda _:Path('/var/tmp/mmqual-synthetic/owner-agent.sock'))
    monkeypatch.setattr(q.os, 'readlink', lambda path: path + ':[host]')
    monkeypatch.setattr(q, 'stop_and_prove', lambda *args: {'host_processes_observed': 3, 'all_original_processes_gone': True})
    report = q.initial_report({'candidate_sha256': 'a'*64, 'files': {}}, IMAGE)
    report['run_id'] = RUN
    report['evidence_directory'] = str(tmp_path)
    monkeypatch.setattr(q.shutil, 'disk_usage', lambda _: SimpleNamespace(free=3*2**30))
    docker = LifecycleDocker(failure)
    return q.execute(report, docker, tmp_path), docker


def test_lifecycle_success_records_config_identity_and_cleanup(monkeypatch, tmp_path):
    report, docker = lifecycle(monkeypatch, tmp_path)
    assert report['overall'] == 'PASS'
    assert all(check['status'] == 'PASS' for check in report['checks'].values())
    assert report['configuration']['publisher']['id'] != report['configuration']['executor']['id']
    assert report['checks']['unrelated_containers_unchanged']['count'] == 1
    assert docker.containers == {}
    assert not any(c[0] in ('pull', 'build', 'restart', 'exec', 'network', 'volume') for c in docker.commands)
    assert all(c[-1] != docker.peer['id'] for c in docker.commands if c[0] in ('rm', 'stop'))


@pytest.mark.parametrize('failure', ['create', 'probe', 'cleanup'])
def test_partial_failures_never_pass_and_cleanup_is_always_attempted(monkeypatch, tmp_path, failure):
    report, docker = lifecycle(monkeypatch, tmp_path, failure)
    assert report['overall'] == 'FAIL'
    assert sum(c[0] == 'rm' for c in docker.commands) == 2
    if failure == 'cleanup':
        assert report['checks']['cleanup']['status'] == 'FAIL'
        assert len(docker.containers) == 2
    else:
        assert report['checks']['cleanup']['status'] == 'PASS'
        assert docker.containers == {}


def test_unrelated_addition_is_not_silently_ignored(monkeypatch, tmp_path):
    original = LifecycleDocker.ids
    def with_new_container(self):
        values = original(self)
        if any(c[0] == 'rm' for c in self.commands):
            values.add('f'*64)
        return values
    monkeypatch.setattr(LifecycleDocker, 'ids', with_new_container)
    report, docker = lifecycle(monkeypatch, tmp_path)
    assert report['overall'] == 'FAIL'
    assert report['checks']['unrelated_containers_unchanged']['status'] == 'FAIL'
    assert not any(c[-1] == 'f'*64 for c in docker.commands if c[0] == 'rm')


def test_result_verifier_binds_candidate_image_code_counts_and_config(monkeypatch, tmp_path):
    report, _ = lifecycle(monkeypatch, tmp_path)
    manifest = {'candidate_sha256': 'a'*64, 'files': {}}
    report['platform'] = 'Linux'
    report['counts'] = {s: sum(c['status'] == s for c in report['checks'].values()) for s in ('PASS', 'FAIL', 'BLOCKED', 'NOT RUN')}
    path = tmp_path/'result.json'
    path.write_text(json.dumps(report))
    assert bundle.verify_result(path, manifest, IMAGE)['overall'] == 'PASS'
    for change in ('image', 'candidate', 'code', 'counts', 'config', 'cleanup', 'os', 'namespace', 'termination', 'cid', 'cleanup_cid'):
        bad = copy.deepcopy(report)
        if change == 'image':
            bad['image_id'] = 'sha256:'+'f'*64
        elif change == 'candidate':
            bad['candidate_sha256'] = 'b'*64
        elif change == 'code':
            bad['code_sha256'] = {'other': 'c'*64}
        elif change == 'counts':
            bad['counts']['PASS'] = 0
        elif change == 'config':
            bad['configuration']['executor']['host']['Privileged'] = True
        elif change == 'cleanup':
            bad['checks']['cleanup']['containers'] = []
        elif change == 'namespace':
            bad['probes']['executor']['namespaces'] = bad['probes']['publisher']['namespaces']
        elif change == 'termination':
            bad['checks']['descendant_termination']['roles'] = {}
        elif change == 'cid':
            bad['configuration']['executor']['id'] = 'invalid'
        elif change == 'cleanup_cid':
            bad['checks']['cleanup']['containers'][0]['cid'] = 'e'*64
        else:
            bad['platform'] = 'Darwin'
        path.write_text(json.dumps(bad))
        with pytest.raises((ValueError, q.Refused)):
            bundle.verify_result(path, manifest, IMAGE)


def test_preflight_low_memory_creates_nothing(monkeypatch, tmp_path):
    monkeypatch.setattr(q, 'memory_available', lambda: 2**29)
    report = q.initial_report({'candidate_sha256': 'a'*64, 'files': {}}, IMAGE)
    report['run_id'] = RUN
    docker = LifecycleDocker()
    result = q.execute(report, docker, tmp_path)
    assert result['overall'] == 'BLOCKED'
    assert result['reason'] == 'staging_memory_below_1GiB'
    assert result['checks']['unrelated_containers_unchanged']['status'] == 'NOT RUN'
    assert not any(c[0] == 'create' for c in docker.commands)


def test_optional_image_keys_use_missing_key_safe_index_template():
    # Docker25 uses Go templates with missingkey=error for dotted map lookups.
    # Sparse official Python Config can omit all three optional keys.
    for key in ('Env','Volumes','Healthcheck'):
        assert '.Config.' + key not in q.IMAGE_VIEW
        assert '{{json (index .Config "' + key + '")}}' in q.IMAGE_VIEW
    q.validate_image({'id':IMAGE,'os':'linux','architecture':'amd64'},IMAGE)
    with pytest.raises(q.Refused,match='volumes_or_healthcheck'):
        q.validate_image({'id':IMAGE,'os':'linux','healthcheck':{'Test':['CMD','unsafe']}},IMAGE)


def test_fixture_scratch_ignores_long_tmpdir_without_relaxing_disk_guard(monkeypatch):
    monkeypatch.setenv('TMPDIR','/opt/'+'very-long-operator-path/'*20)
    temporary=Mock(return_value='sentinel')
    monkeypatch.setattr(q.tempfile,'TemporaryDirectory',temporary)
    assert q.fixture_scratch()=='sentinel'
    temporary.assert_called_once_with(prefix='mmqual-',dir='/var/tmp')
    assert q.MIN_FREE_BYTES==2*2**30+128*2**20


def test_socket_path_bound_is_measured_in_bytes():
    assert q.fixture_socket_path('/var/tmp/mmqual-123').name=='owner-agent.sock'
    with pytest.raises(q.Refused,match='socket_path_too_long'):
        q.fixture_socket_path('/var/tmp/'+'é'*60)


@pytest.mark.parametrize('outcome,expected',[(FileNotFoundError,'absent'),(PermissionError,'permission_denied'),(None,'visible')])
def test_python312_path_access_distinguishes_absent_denied_and_visible(monkeypatch,outcome,expected):
    import importlib.util
    spec=importlib.util.spec_from_file_location('qualification_probe',ROOT/'scripts/agent_framework_qualification/probe.py')
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    original=Path.stat
    def stat(path,*args,**kwargs):
        if str(path)=='/synthetic/forbidden':
            if outcome:
                raise outcome('synthetic')
            return object()
        return original(path,*args,**kwargs)
    monkeypatch.setattr(Path,'stat',stat)
    assert module.path_access('/synthetic/forbidden')==expected
    assert 'credential_and_socket_paths_inaccessible' in q.PROBE_CHECKS
    assert 'credential_and_socket_paths_absent' not in q.PROBE_CHECKS


def test_path_probe_does_not_accept_other_io_errors(monkeypatch):
    import importlib.util
    spec=importlib.util.spec_from_file_location('qualification_probe',ROOT/'scripts/agent_framework_qualification/probe.py')
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    original=Path.stat
    def stat(path,*args,**kwargs):
        if str(path)=='/synthetic/forbidden':
            raise OSError('synthetic storage error')
        return original(path,*args,**kwargs)
    monkeypatch.setattr(Path,'stat',stat)
    with pytest.raises(OSError):
        module.path_access('/synthetic/forbidden')
