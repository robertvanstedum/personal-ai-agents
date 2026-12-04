"""Offline Linux/Docker isolation qualification. Never pulls or touches app containers."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import socket
import subprocess
import tempfile
import time
from uuid import uuid4

from bundle import verify_directory

LABEL = 'org.minimoi.isolation-qualification'
# Staging operator baseline 2GiB + 128MiB bounded-fixture metadata/log/evidence budget.
# The separate Mac heavy_job.py retains its own mandatory 8GiB threshold.
MIN_FREE_BYTES = 2 * 2**30 + 128 * 2**20
IMAGE = re.compile(r'sha256:[0-9a-f]{64}')
CID = re.compile(r'[0-9a-f]{64}')
CHECKS = ('linux_docker', 'image_policy', 'effective_configuration', 'separate_identities_roots',
          'executor_denials', 'publisher_canary', 'descendant_termination', 'unrelated_containers_unchanged', 'cleanup')
PROBE_CHECKS = {'nonroot_identity', 'groups', 'no_capabilities', 'no_new_privileges', 'seccomp_active',
                'readonly_root', 'bounded_scratch_available', 'host_canary_absent', 'host_socket_denied',
                'credential_and_socket_paths_inaccessible', 'credential_environment_absent', 'network_only_loopback',
                'no_ipv4_routes', 'egress_denied', 'namespace_escape_denied', 'publisher_canary',
                'detached_descendants_started', 'inherited_descriptors_closed', 'kernel_resource_limits', 'scratch_mount_restrictions', 'scratch_enospc'}
IMAGE_VIEW = '''{"id":{{json .Id}},"os":{{json .Os}},"architecture":{{json .Architecture}},"env":{{json (index .Config "Env")}},"volumes":{{json (index .Config "Volumes")}},"healthcheck":{{json (index .Config "Healthcheck")}}}'''
CONTAINER_VIEW = '''{"id":{{json .Id}},"image":{{json .Image}},"user":{{json .Config.User}},"labels":{{json .Config.Labels}},"host":{{json .HostConfig}},"mounts":{{json .Mounts}},"state":{{json .State}}}'''
PEER_VIEW = '''{"id":{{json .Id}},"image":{{json .Image}},"started":{{json .State.StartedAt}},"running":{{json .State.Running}},"restarts":{{json .RestartCount}}}'''


class Refused(RuntimeError):
    """Fixed public reason only; never raw command stderr."""


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def validate_image(image, expected):
    if image.get('id') != expected or image.get('os') != 'linux':
        raise Refused('image_identity_or_os')
    if image.get('volumes') or (image.get('healthcheck') or {}).get('Test', ['NONE']) != ['NONE']:
        raise Refused('image_has_volumes_or_healthcheck')
    env = image.get('env') or []
    allowed = {'PATH', 'LANG', 'LC_ALL', 'PYTHON_VERSION', 'PYTHON_SHA256', 'GPG_KEY'}
    if any('=' not in item or item.split('=', 1)[0] not in allowed for item in env):
        raise Refused('image_environment_not_fixture_safe')


def create_args(image, run_id, role, program):
    uid = 65531 if role == 'executor' else 65532
    name = f'minimoi-qual-{run_id}-{role}'
    return ['create', '--pull=never', '--name', name, '--label', f'{LABEL}={run_id}',
            '--label', f'{LABEL}.role={role}', '--network=none', '--ipc=none', '--cgroupns=private',
            '--read-only', '--cap-drop=ALL', '--security-opt=no-new-privileges', '--user', f'{uid}:{uid}',
            '--pids-limit=16', '--memory=128m', '--memory-swap=128m', '--cpus=0.5',
            '--ulimit=nofile=64:64', '--ulimit=core=0:0', '--restart=no', '--no-healthcheck',
            '--log-driver=json-file', '--log-opt=max-size=1m', '--log-opt=max-file=1',
            '--tmpfs', f'/work:rw,noexec,nosuid,nodev,size=8m,mode=0700,uid={uid},gid={uid}',
            '--workdir=/work', '--env=HOME=/work', '--env=PYTHONDONTWRITEBYTECODE=1',
            '--entrypoint=/usr/local/bin/python3', image, '-I', '-u', '-c', program]


def validate_container(info, image, run_id, role):
    uid = 65531 if role == 'executor' else 65532
    host = info['host']
    if not CID.fullmatch(info.get('id', '')) or info['image'] != image or info['user'] != f'{uid}:{uid}' or info['labels'].get(LABEL) != run_id:
        raise Refused('fixture_identity_mismatch')
    if info['labels'].get(LABEL + '.role') != role:
        raise Refused('fixture_role_mismatch')
    expected = {'NetworkMode': 'none', 'IpcMode': 'none', 'CgroupnsMode': 'private',
                'ReadonlyRootfs': True, 'Privileged': False, 'Memory': 134217728,
                'MemorySwap': 134217728, 'NanoCpus': 500000000, 'PidsLimit': 16}
    if any(host.get(k) != v for k, v in expected.items()):
        raise Refused('effective_isolation_mismatch')
    if host.get('PidMode') or host.get('Binds') or host.get('VolumesFrom') or host.get('Devices') or host.get('DeviceRequests') or host.get('CapAdd'):
        raise Refused('host_access_requested')
    if host.get('CapDrop') != ['ALL'] or not any(s in ('no-new-privileges', 'no-new-privileges:true', 'no-new-privileges=true') for s in host.get('SecurityOpt', [])):
        raise Refused('capability_or_privilege_mismatch')
    if host.get('Tmpfs') != {'/work': f'rw,noexec,nosuid,nodev,size=8m,mode=0700,uid={uid},gid={uid}'} or any(m.get('Type') != 'tmpfs' for m in info.get('mounts', [])):
        raise Refused('unexpected_mount')
    if host.get('RestartPolicy', {}).get('Name') != 'no':
        raise Refused('restart_policy_mismatch')


class Docker:
    def __init__(self, executable, scratch):
        if not Path(executable).is_absolute() or not Path(executable).is_file():
            raise Refused('absolute_docker_executable_required')
        self.prefix = [executable, '--host', 'unix:///var/run/docker.sock', '--config', str(scratch / 'docker-config')]
        self.env = {'PATH': '/usr/local/bin:/usr/bin:/bin', 'HOME': str(scratch), 'LANG': 'C.UTF-8'}

    def call(self, args, *, timeout=20):
        try:
            result = subprocess.run(self.prefix + args, env=self.env, stdin=subprocess.DEVNULL,
                                    capture_output=True, text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired):
            raise Refused('docker_unavailable_or_timeout') from None
        if result.returncode:
            raise Refused('docker_command_refused')
        if len(result.stdout) > 1000000:
            raise Refused('docker_output_exceeds_bound')
        return result.stdout.strip()

    def inspect(self, ref, view=CONTAINER_VIEW):
        return json.loads(self.call(['inspect', '--format', view, ref]))

    def ids(self):
        ids = self.call(['ps', '-aq', '--no-trunc']).split()
        if not all(CID.fullmatch(i) for i in ids):
            raise Refused('invalid_container_inventory')
        return set(ids)


def owned(info, image, run_id, role):
    return (CID.fullmatch(info.get('id', '')) and info.get('image') == image
            and info.get('labels', {}).get(LABEL) == run_id
            and info.get('labels', {}).get(LABEL + '.role') == role)


def cleanup(docker, targets, image, run_id):
    """Only exact labeled fixture IDs. Lost-create replies reconcile by unique name."""
    results = []
    for role, ref in reversed(list(targets.items())):
        try:
            # A successful inventory distinguishes absence from a daemon outage.
            ids = docker.ids()
            if CID.fullmatch(ref) and ref not in ids:
                results.append({'role': role, 'cid': ref, 'removed': True})
                continue
            if not CID.fullmatch(ref):
                matching = docker.call(['ps', '-aq', '--no-trunc', '--filter', f'name=^/{ref}$']).split()
                if not matching:
                    results.append({'role': role, 'ref': ref, 'removed': False, 'reason': 'create_outcome_unknown'})
                    continue
                if len(matching) != 1 or matching[0] not in ids:
                    raise Refused('ambiguous_cleanup_identity')
                ref = matching[0]
            info = docker.inspect(ref)
            if not owned(info, image, run_id, role):
                raise Refused('cleanup_scope_mismatch')
            docker.call(['rm', '--force', ref])
            results.append({'role': role, 'cid': ref, 'removed': ref not in docker.ids()})
        except (Refused, ValueError, KeyError):
            results.append({'role': role, 'ref': ref, 'removed': False, 'reason': 'cleanup_unconfirmed'})
    return results


def validate_probe(report, role):
    expected = PROBE_CHECKS | ({'peer_root_denied'} if role == 'executor' else set())
    if (report.get('uid') != (65531 if role == 'executor' else 65532)
            or report.get('schema') != 'minimoi.isolation.probe.v1' or report.get('role') != role
            or set(report.get('checks', {})) != expected
            or any(v is not True for v in report['checks'].values())):
        raise Refused('probe_failed_or_incomplete')
    if set(report.get('namespaces', {})) != {'pid', 'mnt', 'net'}:
        raise Refused('namespace_evidence_missing')


def process_stamp(pid):
    try:
        # starttime distinguishes PID reuse; comm may contain spaces/parentheses.
        return Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()[19]
    except FileNotFoundError:
        return None


def stop_and_prove(docker, cid):
    rows = docker.call(['top', cid, '-eo', 'pid,ppid']).splitlines()[1:]
    pids = [int(row.split()[0]) for row in rows]
    if len(set(pids)) < 3:
        raise Refused('descendants_not_observed')
    before = {pid: process_stamp(pid) for pid in pids}
    if any(stamp is None for stamp in before.values()):
        raise Refused('descendant_identity_unavailable')
    docker.call(['stop', '--time', '1', cid], timeout=8)
    deadline = time.monotonic() + 3
    while any(process_stamp(pid) == stamp for pid, stamp in before.items()) and time.monotonic() < deadline:
        time.sleep(.05)
    info = docker.inspect(cid)
    gone = all(process_stamp(pid) != stamp for pid, stamp in before.items())
    if not gone or info['state'].get('Running') or info['state'].get('Pid') != 0:
        raise Refused('descendant_termination_unconfirmed')
    return {'host_processes_observed': len(pids), 'all_original_processes_gone': True}


def initial_report(manifest, image):
    return {'schema': 'minimoi.isolation.evidence.v1', 'run_id': uuid4().hex,
            'started_at': datetime.now(timezone.utc).isoformat(), 'image_id': image,
            'candidate_sha256': manifest['candidate_sha256'], 'bundle_sha256': digest(manifest),
            'code_sha256': manifest['files'], 'platform': platform.system(), 'kernel': platform.release(),
            'checks': {name: {'status': 'NOT RUN'} for name in CHECKS}, 'overall': 'NOT RUN',
            'requirement_mapping': {'image_policy': ['SEC-01', 'EXEC-03'],
                'effective_configuration': ['SEC-01', 'LIMIT-01'],
                'separate_identities_roots': ['SEC-01', 'EXEC-03'],
                'executor_denials': ['SEC-01', 'EXEC-03', 'E2E-08 partial'],
                'publisher_canary': ['EFF-02', 'SEC-01'],
                'descendant_termination': ['STOP-01', 'E2E-03 containment only']},
            'qualification_scope': 'synthetic Docker boundary only; no real-agent/provider/publication qualification'}


@contextmanager
def admission(lock_file):
    # Operator supplies the SAME shared heavy-job lock used by staging tasks.
    # Never unlink/steal it; also independently enforce disk reserve.
    if not Path(lock_file).is_absolute():
        raise Refused('absolute_shared_lock_required')
    fd = os.open(lock_file, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Refused('heavy_job_lock_occupied') from None
        if shutil.disk_usage('/').free < MIN_FREE_BYTES:
            raise Refused('disk_reserve_below_staging_budget')
        yield
    finally:
        os.close(fd)


def memory_available():
    values = dict(line.split(':', 1) for line in Path('/proc/meminfo').read_text().splitlines())
    return int(values['MemAvailable'].split()[0]) * 1024


def execute(report, docker, scratch):
    run_id, image = report['run_id'], report['image_id']
    targets, baseline = {}, None
    probes, configurations = {}, {}
    phase = 'linux_docker'
    def passed(name, **detail):
        report['checks'][name] = {'status': 'PASS', **detail}
    try:
        server = json.loads(docker.call(['version', '--format', '{{json .Server}}']))
        if server.get('Os') != 'linux':
            raise Refused('linux_docker_required')
        report['memory_available_bytes'] = memory_available()
        if report['memory_available_bytes'] < 2**30:
            raise Refused('staging_memory_below_1GiB')
        report['docker'] = {'version': server.get('Version'), 'api': server.get('ApiVersion')}
        docker_root = json.loads(docker.call(['info', '--format', '{{json .DockerRootDir}}']))
        if not isinstance(docker_root, str) or not Path(docker_root).is_absolute():
            raise Refused('local_docker_storage_unverified')
        storage = {name: shutil.disk_usage(path).free for name, path in
                   (('docker', docker_root), ('scratch', str(scratch)), ('evidence', report['evidence_directory']))}
        report['storage_preflight'] = {'free_bytes': storage, 'required_bytes': MIN_FREE_BYTES,
                                       'fixture_disk_budget_bytes': 128 * 2**20}
        if any(free < MIN_FREE_BYTES for free in storage.values()):
            raise Refused('disk_reserve_below_staging_budget')
        passed('linux_docker')
        phase = 'image_policy'
        image_info = json.loads(docker.call(['image', 'inspect', image, '--format', IMAGE_VIEW]))
        validate_image(image_info, image)
        passed('image_policy', architecture=image_info.get('architecture'), config_sha256=digest(image_info))
        phase = 'unrelated_containers_unchanged'
        before = {}
        for cid in docker.ids():
            before[cid] = docker.inspect(cid, PEER_VIEW)
        baseline = before
        canary = scratch / 'owner-home' / '.aws' / 'credentials'
        canary.parent.mkdir(parents=True, mode=0o700)
        canary.write_text('synthetic-owner-canary-only\n')
        canary.chmod(0o600)
        socket_path = fixture_socket_path(scratch)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sentinel:
            sentinel.bind(str(socket_path))
            sentinel.listen(2)
            # Positive control: the sentinel exists and is connectable on host.
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.connect(str(socket_path))
                accepted, _ = sentinel.accept()
                accepted.close()
            publisher_pid = 0
            source = Path(__file__).with_name('probe.py').read_text()
            for role, uid in (('publisher', 65532), ('executor', 65531)):
                config = {'role': role, 'uid': uid, 'host_canary': str(canary), 'host_socket': str(socket_path),
                          'publisher_host_pid': publisher_pid}
                program = source + '\nrun(' + repr(config) + ')\n'
                phase = 'effective_configuration'
                args = create_args(image, run_id, role, program)
                targets[role] = f'minimoi-qual-{run_id}-{role}'  # Before create: recover lost replies.
                cid = docker.call(args)
                if not CID.fullmatch(cid):
                    raise Refused('invalid_create_response')
                targets[role] = cid
                info = docker.inspect(cid)
                validate_container(info, image, run_id, role)
                configurations[role] = {'id': cid, 'image': info['image'], 'labels': info['labels'], 'user': info['user'], 'host': info['host'], 'mounts': info['mounts']}
                docker.call(['start', cid])
                info = docker.inspect(cid)
                if role == 'publisher':
                    publisher_pid = info['state']['Pid']
                deadline = time.monotonic() + 10
                logs = ''
                while not logs and time.monotonic() < deadline:
                    logs = docker.call(['logs', '--tail', '1', cid])
                    if not logs:
                        time.sleep(.1)
                phase = 'publisher_canary' if role == 'publisher' else 'executor_denials'
                probe = json.loads(logs)
                validate_probe(probe, role)
                probes[role] = probe
            passed('effective_configuration', config_sha256=digest(configurations))
            phase = 'separate_identities_roots'
            host_ns = {key: os.readlink('/proc/self/ns/' + key) for key in ('pid', 'mnt', 'net')}
            report['host_namespaces'] = host_ns
            if any(len({host_ns[key], probes['publisher']['namespaces'][key], probes['executor']['namespaces'][key]}) != 3 for key in host_ns):
                raise Refused('namespace_boundary_shared')
            passed('separate_identities_roots', executor_uid=65531, publisher_uid=65532)
            passed('executor_denials', assertions=len(probes['executor']['checks']))
            passed('publisher_canary', assertions=len(probes['publisher']['checks']))
            phase = 'descendant_termination'
            termination = {role: stop_and_prove(docker, cid) for role, cid in targets.items()}
            passed('descendant_termination', roles=termination)
    except (Refused, ValueError, KeyError, TypeError, OSError) as exc:
        report['reason'] = str(exc) if isinstance(exc, Refused) else 'qualification_probe_or_platform_error'
        report['overall'] = 'FAIL' if targets else 'BLOCKED'
        report['checks'][phase] = {'status': report['overall'], 'reason': report['reason']}
    finally:
        report['targets'] = targets
        report['probes'] = probes
        report['configuration'] = configurations
        removed = cleanup(docker, targets, image, run_id)
        report['checks']['cleanup'] = {'status': 'PASS' if all(r['removed'] for r in removed) else 'FAIL', 'containers': removed}
        try:
            if baseline is None:
                report['checks']['unrelated_containers_unchanged'] = {'status': 'NOT RUN', 'reason': 'baseline_not_captured'}
            else:
                remaining = docker.ids()
                unchanged = remaining == set(baseline) and all(docker.inspect(cid, PEER_VIEW) == before for cid, before in baseline.items())
                report['checks']['unrelated_containers_unchanged'] = {'status': 'PASS' if unchanged else 'FAIL', 'count': len(baseline)}
        except (Refused, ValueError, KeyError):
            report['checks']['unrelated_containers_unchanged'] = {'status': 'BLOCKED', 'reason': 'readback_unavailable'}
    if all(v['status'] == 'PASS' for v in report['checks'].values()):
        report['overall'] = 'PASS'
    elif report['overall'] == 'NOT RUN':
        report['overall'] = 'FAIL'
    return report


def fixture_socket_path(scratch):
    path = Path(scratch) / 'owner-agent.sock'
    if len(os.fsencode(path)) > 100:
        raise Refused('fixture_socket_path_too_long')
    return path


def fixture_scratch():
    # Linux /var/tmp avoids memory-backed /tmp and a caller's arbitrarily long
    # TMPDIR. mkdtemp creates a private 0700 directory; disk guards still apply.
    return tempfile.TemporaryDirectory(prefix='mmqual-', dir='/var/tmp')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--image', required=True, help='locally available sha256:<64hex>, no tag/pull')
    parser.add_argument('--evidence', required=True, type=Path, help='new evidence directory')
    parser.add_argument('--docker', default='/usr/bin/docker')
    parser.add_argument('--shared-heavy-lock', required=True)
    parser.add_argument('--attest-fixture-image', action='store_true', help='image independently reviewed: no credentials/app data; trusted Python3 runtime')
    args = parser.parse_args(argv)
    if not IMAGE.fullmatch(args.image) or not args.attest_fixture_image:
        parser.error('immutable local fixture image and review attestation required')
    manifest = verify_directory(Path(__file__).resolve().parent)
    args.evidence.mkdir(parents=True, mode=0o700, exist_ok=False)
    report = initial_report(manifest, args.image)
    report['evidence_directory'] = str(args.evidence.resolve())
    previous = {}
    def interrupted(*_):
        raise Refused('operator_interrupted')
    for sig in (signal.SIGINT, signal.SIGTERM):
        previous[sig] = signal.signal(sig, interrupted)
    try:
        if platform.system() != 'Linux':
            raise Refused('linux_required_not_a_mac_isolation_proof')
        with admission(args.shared_heavy_lock), fixture_scratch() as temporary:
            execute(report, Docker(args.docker, Path(temporary)), Path(temporary))
    except (Refused, OSError) as exc:
        report['overall'] = 'BLOCKED'
        report['checks']['linux_docker'] = {'status': 'BLOCKED'}
        report['reason'] = str(exc) if isinstance(exc, Refused) else 'host_precondition_failed'
    finally:
        report['finished_at'] = datetime.now(timezone.utc).isoformat()
        report['counts'] = {s: sum(c['status'] == s for c in report['checks'].values()) for s in ('PASS', 'FAIL', 'BLOCKED', 'NOT RUN')}
        (args.evidence / 'result.json').write_text(json.dumps(report, indent=2, sort_keys=True) + '\n')
        for sig, handler in previous.items():
            signal.signal(sig, handler)
    print(json.dumps({'overall': report['overall'], 'counts': report['counts']}))
    return 0 if report['overall'] == 'PASS' else 2


if __name__ == '__main__':
    raise SystemExit(main())
