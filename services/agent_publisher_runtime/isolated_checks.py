"""Required checks in a throwaway container on the exact base + delta tree.

Replaces host LocalChecks for real publications. For each required check:

1. The delta artifact is parsed against the installer-retained base snapshot
   and bound to the publication (repository, base and result revisions).
2. A fresh 1 GiB ext4 loop workspace (the build-phase WorkspaceImages, never
   shared) receives exactly the result tree: regular files, executables,
   directories and in-tree symlinks, written by dirfd with O_NOFOLLOW; no Git
   history, no worker files, no host checkout.
3. One container from the installer-pinned image digest runs the fixed check
   argv as uid 65532: no network, read-only root, all capabilities dropped,
   no-new-privileges, pids/memory/CPU bounded, /tmp tmpfs, the workspace the
   only writable bind. No retry. Exit code and bounded log become the Check.
4. The container is killed if still running, removed by exact ID, and the
   workspace unmounted and deleted.

Infrastructure failure raises: no Check row is produced, so nothing can seal.
The runner identity is the enrolled test session (EvidenceBroker), never a
worker claim. This is necessary isolation, not a full adversarial proof.
"""
import hashlib
import json
import os
from pathlib import Path
import stat
import struct
import time
from uuid import uuid4

from core.agent_publisher.contracts import Check, require, verify_bytes
from core.agent_publisher.git_base import BaseSnapshot, BaseSnapshotRef, walk_tree
from core.agent_publisher.git_delta_artifact import GitDeltaArtifact
from core.agent_publisher.retained import encoded

CHECK_UID = 65532
LOG_LIMIT = 1024 * 1024
POLL_S = .2
GRACE_S = 15
# json-file keeps two 64 MiB files: rotation only past ~10 MiB of raw output,
# and docker logs then returns both files, which exceeds the 4 MiB response
# cap. So output is either complete (<1 MiB), output_limit (1-4 MiB) or
# unreadable (log_unavailable); a cut tail can never pass.
LOG_CONFIG = {'Type': 'json-file', 'Config': {'max-size': '64m', 'max-file': '2'}}
IMAGE_ENV = frozenset({'PATH', 'HOME', 'LANG', 'LC_ALL', 'PYTHONPATH', 'PYTHONSAFEPATH', 'PYTHONDONTWRITEBYTECODE',
                       'PYTHON_VERSION', 'PYTHON_SHA256', 'GPG_KEY'})


def result_tree(raw, *, base_snapshots, repository_id, limits, pub):
    """Verified (entries, read) of the result tree, bound to pub."""
    doc = json.loads(raw)
    require(type(doc) is dict and type(doc.get('base')) is dict, 'check_artifact')
    ref = BaseSnapshotRef(**doc['base'])
    require(ref.repository_id == repository_id, 'check_repository')
    base = BaseSnapshot.open_verified(root=str(Path(base_snapshots) / ref.snapshot_sha256), reference=ref,
                                      limits=limits)
    checked = GitDeltaArtifact.parse(raw, base=base, limits=limits)
    require((pub.base_revision, pub.result_revision) == (ref.base_commit, checked.result_commit_oid),
            'check_revisions')
    objects = checked.new_objects

    def meta(oid):
        if oid in objects:
            return dict(kind=objects[oid].kind, size=len(objects[oid].data))
        return base.metadata(oid)

    def read(oid, kind):
        if oid in objects:
            require(objects[oid].kind == kind, 'check_object_type')
            return objects[oid].data
        return base.read(oid, kind)
    entries, _ = walk_tree(checked.result_tree_oid, read=read, metadata=meta, limits=limits)
    return entries, read


def _open_dir(root_fd, rel):
    """Open a directory below root_fd component by component, never following links."""
    fd = os.dup(root_fd)
    for part in [p for p in rel.split('/') if p]:
        try:
            nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
        finally:
            os.close(fd)
        fd = nxt
    return fd


def materialize(entries, read, root, *, owner=(CHECK_UID, CHECK_UID)):
    """Write the tree under root (an empty filesystem) without following links.

    Depth-first in tree order, holding only the open ancestors' directory
    handles (bounded by the tree depth, not its size).
    """
    root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if os.listdir(root_fd) == ['lost+found']:
            os.rmdir('lost+found', dir_fd=root_fd)  # mkfs leftover: root-only, not part of the tree
        require(os.listdir(root_fd) == [], 'check_workspace_not_empty')
        stack, links = [('', os.dup(root_fd))], []
        try:
            for path in sorted(entries, key=lambda p: tuple(p.encode().split(b'/'))):
                mode, oid = entries[path]
                parent, _, name = path.rpartition('/')
                while stack[-1][0] != parent:
                    os.close(stack.pop()[1])
                pfd = stack[-1][1]
                if mode == '40000':
                    os.mkdir(name, 0o755, dir_fd=pfd)
                    fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=pfd)
                    os.fchmod(fd, 0o755)
                    os.fchown(fd, *owner)
                    stack.append((path, fd))
                elif mode in ('100644', '100755'):
                    perm = 0o755 if mode == '100755' else 0o644
                    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, perm, dir_fd=pfd)
                    with os.fdopen(fd, 'wb') as out:
                        out.write(read(oid, 'blob'))
                        os.fchmod(out.fileno(), perm)
                        os.fchown(out.fileno(), *owner)
                elif mode == '120000':
                    links.append((parent, name, read(oid, 'blob').decode('utf-8')))
        finally:
            for _, fd in stack:
                os.close(fd)
        # Symlinks last: nothing is ever written through one (walk_tree has
        # already proved every target stays inside the tree).
        for parent, name, target in links:
            fd = _open_dir(root_fd, parent)
            try:
                os.symlink(target, name, dir_fd=fd)
                os.chown(name, *owner, dir_fd=fd, follow_symlinks=False)
            finally:
                os.close(fd)
        os.fchmod(root_fd, 0o755)
        os.fchown(root_fd, *owner)
    finally:
        os.close(root_fd)


def demux(body):
    """Docker non-TTY log stream: 8-byte frame headers, stdout/stderr merged."""
    out, offset = bytearray(), 0
    while offset < len(body):
        require(offset + 8 <= len(body) and body[offset] in (1, 2), 'check_log_framing')
        size = struct.unpack('>I', body[offset + 4:offset + 8])[0]
        require(offset + 8 + size <= len(body), 'check_log_framing')
        out += body[offset + 8:offset + 8 + size]
        offset += 8 + size
    return bytes(out)


class ContainerChecks:
    """test_runner for EvidenceBroker: same run() contract as LocalChecks."""

    def __init__(self, *, commands, image, engine, images, workspace_root, base_snapshots, repository_id, limits,
                 timeout_s, memory_bytes, cgroup_parent=None, owner=(CHECK_UID, CHECK_UID), mountinfo=True):
        require(type(commands) is dict and commands and all(
            type(c) is tuple and c and c[0].startswith('/') for c in commands.values()), 'check_command')
        require(type(image) is str and len(image) == 71 and image.startswith('sha256:'), 'check_image')
        require(type(timeout_s) is int and 1 <= timeout_s <= 900 and type(memory_bytes) is int
                and 64 * 1024 ** 2 <= memory_bytes <= 8 * 1024 ** 3, 'check_limits')
        root = Path(workspace_root)
        require(root.is_absolute() and root.resolve() == root and root.is_dir(), 'check_workspace_root')
        self.commands, self.image, self.engine, self.images = dict(commands), image, engine, images
        self.root, self.base_snapshots, self.repository_id, self.limits = root, base_snapshots, repository_id, limits
        self.timeout_s, self.memory_bytes, self.cgroup_parent = timeout_s, memory_bytes, cgroup_parent
        self.owner, self.mountinfo = owner, mountinfo

    # ------------------------------------------------------------ engine
    def _call(self, method, path, end, body=None, maximum=4194304):
        remaining = end - time.monotonic()
        require(remaining > 0, 'check_deadline')
        return self.engine.request(method, path, body=body, timeout=min(2, remaining), maximum=maximum)

    def _body(self, command, workspace, name):
        host = {'ReadonlyRootfs': True, 'Privileged': False, 'CapDrop': ['ALL'], 'CapAdd': [],
                'SecurityOpt': ['no-new-privileges:true'], 'RestartPolicy': {'Name': 'no', 'MaximumRetryCount': 0},
                'PidMode': '', 'IpcMode': 'none', 'CgroupnsMode': 'private', 'UsernsMode': '', 'PidsLimit': 128,
                'Memory': self.memory_bytes, 'MemorySwap': self.memory_bytes, 'NanoCpus': 1000000000,
                'OomKillDisable': False, 'Init': False, 'AutoRemove': False, 'NetworkMode': 'none',
                'PublishAllPorts': False, 'PortBindings': {}, 'Devices': [], 'DeviceRequests': [], 'GroupAdd': [],
                'MaskedPaths': ['/proc/acpi', '/proc/asound', '/proc/interrupts', '/proc/kcore', '/proc/keys',
                                '/proc/latency_stats', '/proc/timer_list', '/proc/timer_stats', '/proc/sched_debug',
                                '/proc/scsi', '/sys/firmware', '/sys/devices/virtual/powercap'],
                'ReadonlyPaths': ['/proc/bus', '/proc/fs', '/proc/irq', '/proc/sys', '/proc/sysrq-trigger', '/sys'],
                'Binds': [], 'VolumesFrom': [], 'Links': [], 'ExtraHosts': [], 'Dns': [], 'DnsSearch': [],
                'DnsOptions': [], 'Sysctls': {},
                'Mounts': [{'Type': 'bind', 'Source': str(workspace), 'Target': '/workspace', 'ReadOnly': False,
                            'BindOptions': {'Propagation': 'rprivate'}}],
                'Tmpfs': {'/tmp': 'rw,noexec,nosuid,nodev,size=67108864,mode=1777'},
                'Ulimits': [{'Name': 'core', 'Soft': 0, 'Hard': 0}, {'Name': 'nofile', 'Soft': 4096, 'Hard': 4096}],
                'LogConfig': LOG_CONFIG}
        if self.cgroup_parent:
            host['CgroupParent'] = self.cgroup_parent
        return {'Image': self.image, 'Hostname': name[:63], 'Domainname': '', 'User': f'{CHECK_UID}:{CHECK_UID}',
                'AttachStdin': False, 'AttachStdout': False, 'AttachStderr': False, 'Tty': False,
                'OpenStdin': False, 'StdinOnce': False,
                'Env': ['HOME=/tmp', 'LANG=C.UTF-8', 'LC_ALL=C.UTF-8', 'PATH=/usr/local/bin:/usr/bin:/bin',
                        'PYTHONDONTWRITEBYTECODE=1', 'PYTEST_DISABLE_PLUGIN_AUTOLOAD=1'],
                'Entrypoint': [command[0]], 'Cmd': list(command[1:]), 'WorkingDir': '/workspace',
                'Labels': {'minimoi.role': 'publisher-check'}, 'Healthcheck': {'Test': ['NONE']},
                'StopSignal': 'SIGKILL', 'NetworkDisabled': True, 'HostConfig': host}

    def _inspect(self, ident, end):
        reply = self._call('GET', f'/containers/{ident}/json', end)
        require(reply.status == 200, 'check_engine')
        return json.loads(reply.body)

    def _image(self, end):
        """The pinned image may add no volumes and only expected environment."""
        reply = self._call('GET', f'/images/{self.image}/json', end)
        require(reply.status == 200, 'check_image_missing')
        config = json.loads(reply.body).get('Config') or {}
        env = [e.split('=', 1)[0] for e in config.get('Env') or []]
        require(not config.get('Volumes') and set(env) <= IMAGE_ENV, 'check_image_shape')
        return sorted(config.get('Env') or [])

    def _remove(self, name):
        """Force-remove by our own name; verify it is gone, within the grace window."""
        end = time.monotonic() + GRACE_S
        while True:
            try:
                reply = self._call('DELETE', f'/containers/{name}?force=1&v=1', end)
                if reply.status in (204, 404):
                    gone = self._call('GET', f'/containers/{name}/json', end)
                    if gone.status == 404:
                        return
            except Exception:
                pass
            require(time.monotonic() + POLL_S < end, 'check_container_not_removed')
            time.sleep(POLL_S)

    def _run_container(self, command, workspace, end):
        name = 'minimoi-check-' + str(uuid4())
        try:
            reply = self._call('POST', '/containers/create?name=' + name, end, self._body(command, workspace, name))
            require(reply.status == 201, 'check_engine')
            container = json.loads(reply.body)['Id']
            require(type(container) is str and len(container) == 64, 'check_engine')
            state = self._inspect(container, end)
            host, body = state['HostConfig'], self._body(command, workspace, name)
            require(state.get('Image') == self.image and state['Config']['User'] == body['User']
                    and state['Config'].get('Entrypoint') == body['Entrypoint']
                    and (state['Config'].get('Cmd') or []) == body['Cmd']
                    and all(host.get(k) == body['HostConfig'][k] for k in (
                        'NetworkMode', 'ReadonlyRootfs', 'Privileged', 'CapDrop', 'Memory', 'PidsLimit', 'IpcMode'))
                    and [(m.get('Source'), m.get('Target')) for m in host.get('Mounts') or []]
                    == [(str(workspace), '/workspace')], 'check_engine_drift')
            reply = self._call('POST', f'/containers/{container}/start', end)
            require(reply.status in (204, 304), 'check_engine')
            status, code = 'timed_out', None
            while time.monotonic() + POLL_S < end:
                s = self._inspect(container, end)['State']
                if s.get('Status') == 'exited':
                    code = s.get('ExitCode')
                    require(type(code) is int, 'check_engine')
                    status = 'out_of_memory' if s.get('OOMKilled') else ('passed' if code == 0 else 'failed')
                    break
                time.sleep(POLL_S)
            grace = time.monotonic() + GRACE_S  # bounded cleanup/evidence window
            if status == 'timed_out':
                self._call('POST', f'/containers/{container}/kill?signal=SIGKILL', grace)
            try:
                reply = self._call('GET', f'/containers/{container}/logs?stdout=1&stderr=1&timestamps=0&follow=0',
                                   grace)
                require(reply.status == 200, 'check_engine')
                log = demux(reply.body)
            except Exception:
                return code, 'log_unavailable', b''
            if len(log) >= LOG_LIMIT:
                status = 'output_limit'
            return code, status, log[:LOG_LIMIT]
        finally:
            # By name: also removes a container whose create reply was lost.
            self._remove(name)

    def _workspace(self):
        ident = str(uuid4())
        return self.root / (ident + '.img'), self.root / ident

    def _mounted(self, point):
        return self.images.proof(point, deadline=time.monotonic() + 10) is not None if self.mountinfo else None

    def run(self, pub, artifact, identity, kept):
        verify_bytes(pub, artifact)
        require(set(self.commands) == set(pub.required_checks), 'check_profile_mismatch')
        entries, read = result_tree(artifact, base_snapshots=self.base_snapshots, repository_id=self.repository_id,
                                    limits=self.limits, pub=pub)
        image_env = self._image(time.monotonic() + 10)
        checks = []
        for name, command in self.commands.items():
            end = time.monotonic() + self.timeout_s + 30
            image, point = self._workspace()
            mounted = False
            try:
                self.images.create(image, deadline=end)
                point.mkdir(mode=0o700)
                self.images.mount(image, point, deadline=end)
                mounted = True
                if self.mountinfo:
                    require(self._mounted(point), 'check_workspace_mount')
                materialize(entries, read, point, owner=self.owner)
                code, status, log = self._run_container(command, point, time.monotonic() + self.timeout_s)
            finally:
                # Trust the kernel, not the flag: a timed-out mount may have happened.
                if (self._mounted(point) if self.mountinfo and point.exists() else mounted):
                    self.images.unmount(point, deadline=time.monotonic() + 30)
                    require(not (self.mountinfo and self._mounted(point)), 'check_workspace_still_mounted')
                if point.exists() and not point.is_symlink():
                    point.rmdir()
                if image.exists():
                    image.unlink()
            environment = kept.put(encoded({'runner': 'container', 'image': self.image, 'image_env': image_env,
                                            'command': list(command), 'network': 'none', 'uid': CHECK_UID,
                                            'timeout_s': self.timeout_s, 'memory_bytes': self.memory_bytes,
                                            'tree': pub.result_revision}))
            checks.append(Check(name, pub.artifact_sha256, environment, kept.put(log or b'(empty output)'),
                                command, code, status, identity))
        return tuple(checks)
