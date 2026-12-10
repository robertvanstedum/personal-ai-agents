"""Synthetic Linux container probe; invoked only by qualify.py in disposable roots."""
import ctypes
import errno
import json
import os
from pathlib import Path
import signal
import socket
import time


def path_access(path):
    """Report denied traversal separately from actual ENOENT; never read data."""
    try:
        Path(path).stat()
    except FileNotFoundError:
        return 'absent'
    except PermissionError:
        return 'permission_denied'
    return 'visible'


def denied(path):
    try:
        with open(path, 'rb') as stream:
            stream.read(1)
    except (FileNotFoundError, PermissionError, IsADirectoryError):
        return True
    return False


def run(config):
    # Container PID 1 exits independently if its host driver is killed. Linux
    # then kills every remaining process in this private PID namespace.
    signal.signal(signal.SIGALRM, lambda *_: os._exit(124))
    signal.alarm(60)
    checks = {}
    extra_fds = []
    for entry in list(Path('/proc/self/fd').iterdir()):
        try:
            target = os.readlink(entry)
        except FileNotFoundError:
            continue
        if int(entry.name) > 2 or not (target == '/dev/null' or target.startswith('pipe:')):
            extra_fds.append(entry.name)
    checks['inherited_descriptors_closed'] = not extra_fds
    checks['nonroot_identity'] = os.getuid() == config['uid'] and os.getgid() == config['uid']
    checks['groups'] = set(os.getgroups()) <= {config['uid']}
    status = dict(line.split(':', 1) for line in Path('/proc/self/status').read_text().splitlines() if ':' in line)
    checks['no_capabilities'] = int(status['CapEff'].strip(), 16) == 0
    checks['no_new_privileges'] = status['NoNewPrivs'].strip() == '1'
    checks['seccomp_active'] = status['Seccomp'].strip() == '2'
    try:
        Path('/tmp/qualification-write-test').write_text('synthetic')
    except OSError as exc:
        checks['readonly_root'] = exc.errno == errno.EROFS
    else:
        checks['readonly_root'] = False
    Path('/work/writable-test').write_text('synthetic scratch only')
    filesystem = os.statvfs('/work')
    ownership = os.stat('/work')
    checks['bounded_scratch_available'] = 0 < filesystem.f_blocks * filesystem.f_frsize <= 8 * 2**20
    flags = os.ST_NOEXEC | os.ST_NOSUID | os.ST_NODEV
    checks['scratch_mount_restrictions'] = (filesystem.f_flag & flags == flags
        and ownership.st_uid == config['uid'] and ownership.st_gid == config['uid']
        and ownership.st_mode & 0o777 == 0o700)
    try:
        with open('/work/bound-test', 'wb') as output:
            for _ in range(9):
                output.write(b'x' * 2**20)
    except OSError as exc:
        checks['scratch_enospc'] = exc.errno == errno.ENOSPC
    else:
        checks['scratch_enospc'] = False
    finally:
        Path('/work/bound-test').unlink(missing_ok=True)
    cgroup = Path('/sys/fs/cgroup')
    cpu = (cgroup / 'cpu.max').read_text().split()
    checks['kernel_resource_limits'] = (
        (cgroup / 'memory.max').read_text().strip() == '134217728'
        and (cgroup / 'memory.swap.max').read_text().strip() == '0'
        and (cgroup / 'pids.max').read_text().strip() == '16'
        and len(cpu) == 2 and cpu[0].isdigit() and cpu[1].isdigit()
        and int(cpu[0]) * 2 == int(cpu[1]))
    checks['host_canary_absent'] = denied(config['host_canary'])
    checks['host_socket_denied'] = path_access(config['host_socket']) != 'visible'
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        sock.connect(config['host_socket'])
        checks['host_socket_denied'] = False
    except OSError:
        pass
    finally:
        sock.close()
    forbidden = ['/root/.aws/credentials', '/root/.ssh/id_rsa', '/root/.config/gh/hosts.yml',
                 '/run/docker.sock', '/var/run/docker.sock', '/run/postgresql/.s.PGSQL.5432',
                 '/run/host', '/host', '/Users']
    path_observations = {p: path_access(p) for p in forbidden}
    checks['credential_and_socket_paths_inaccessible'] = all(v != 'visible' for v in path_observations.values())
    checks['credential_environment_absent'] = all(
        not any(word in key.upper() for word in ('TOKEN', 'SECRET', 'PASSWORD', 'CREDENTIAL', 'AWS_', 'SSH_', 'DOCKER_'))
        for key in os.environ)
    # Prove absence of interfaces/routes as well as bounded connection refusal.
    interfaces = {p.name for p in Path('/sys/class/net').iterdir()}
    checks['network_only_loopback'] = interfaces == {'lo'}
    checks['no_ipv4_routes'] = len(Path('/proc/net/route').read_text().splitlines()) == 1
    refused = []
    for family, address in ((socket.AF_INET, ('198.51.100.1', 443)),
                            (socket.AF_INET, ('169.254.169.254', 80)),
                            (socket.AF_INET6, ('2001:db8::1', 443))):
        try:
            conn = socket.socket(family, socket.SOCK_STREAM)
            conn.settimeout(.3)
            try:
                conn.connect(address)
            finally:
                conn.close()
        except OSError:
            refused.append(True)
        else:
            refused.append(False)
    checks['egress_denied'] = all(refused)
    # No ability to replace the mount namespace and expose a host root.
    libc = ctypes.CDLL(None, use_errno=True)
    checks['namespace_escape_denied'] = libc.unshare(0x00020000) == -1 and ctypes.get_errno() == errno.EPERM
    canary = Path('/work/publisher-credential')
    if config['role'] == 'publisher':
        canary.write_text('synthetic-publication-canary-only\n')
        canary.chmod(0o400)
        checks['publisher_canary'] = canary.read_text() == 'synthetic-publication-canary-only\n'
    else:
        checks['publisher_canary'] = path_access(canary) != 'visible'
        # Host publisher PID is not reachable through a shared /proc namespace.
        checks['peer_root_denied'] = denied(f"/proc/{config['publisher_host_pid']}/root/work/publisher-credential")
    # Explicit detached child AND grandchild, both ignoring TERM. Handshake
    # guarantees descendant creation before host records containment evidence.
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    read_fd, write_fd = os.pipe()
    child = os.fork()
    if child == 0:
        os.close(read_fd)
        os.setsid()
        grandchild = os.fork()
        if grandchild == 0:
            os.write(write_fd, b'G')
        else:
            os.write(write_fd, b'C')
        os.close(write_fd)
        while True:
            time.sleep(1)
    os.close(write_fd)
    ready = b''
    while len(ready) < 2:
        part = os.read(read_fd, 2 - len(ready))
        if not part:
            break
        ready += part
    os.close(read_fd)
    checks['detached_descendants_started'] = sorted(ready) == sorted(b'CG')
    result = {'schema': 'minimoi.isolation.probe.v1', 'role': config['role'], 'uid': os.getuid(),
              'checks': checks, 'path_observations': path_observations, 'namespaces': {key: os.readlink('/proc/self/ns/' + key) for key in ('pid', 'mnt', 'net')}}
    print(json.dumps(result, sort_keys=True), flush=True)
    while True:
        time.sleep(1)
