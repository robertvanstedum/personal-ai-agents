"""V2 Git delta publication: one atomic branch+marker push, exact-ref readback.

Sender object store = an installer-made READONLY base object store (the
verified current-tree closure of one admitted base commit) plus a private
per-send overlay holding only the artifact's new objects and the marker commit.
The overlay borrows the base through objects/info/alternates and records the
base commit as a shallow boundary: no history is read, copied or trusted.
Push negotiation lets a remote that already holds the base receive only the
new objects.

Remote is an operator-allowlisted exact location: an absolute local bare
repository (offline qualification) or one exact https URL. Credentials, when
needed, are read at use from a root-only file and given only to the git child
as an HTTP header; never argv, logs, receipts or errors. One send, no retry.
The reply is not proof: readback compares BOTH remote refs with the exact
result commit ID and the exact marker commit ID; anything else is unknown.

The marker is a commit whose only parent is the result commit (empty tree,
fixed identity and time, the effect document as message). A remote that
cannot connect the result to its history rejects a shallow update per ref,
outside --atomic: a marker that did not depend on the result could land
alone. As a child of the result, both refs share that fate.
"""
from datetime import datetime, timezone
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import signal
import stat
import subprocess
import sys
import tempfile
import time
import zlib
from uuid import uuid4

from .contracts import Readback, require, verify_bytes
from .retained import encoded
from .git_artifact import object_id
from .git_base import BaseSnapshot, BaseSnapshotRef, GitDeltaLimits
from .git_delta_artifact import GitDeltaArtifact

HTTPS = re.compile(r'https://github\.com/[A-Za-z0-9][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9][A-Za-z0-9_.-]{0,99}\.git')
ODB_MANIFEST = 'base-odb.json'
EMPTY_TREE = '4b825dc642cb6eb9a060e54bf8d69288fbee4904'


def _loose(objects_dir, kind, data):
    """Write one loose object; return its ID. Create-only, fsynced."""
    oid = object_id(kind, data)
    folder = Path(objects_dir) / oid[:2]
    folder.mkdir(mode=0o755, exist_ok=True)
    path = folder / oid[2:]
    if path.exists():
        return oid
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o444)
    with os.fdopen(fd, 'wb') as out:
        out.write(zlib.compress(f'{kind} {len(data)}\0'.encode() + data))
        out.flush()
        os.fsync(out.fileno())
    return oid


def install_base_store(root, base):
    """Installer only: verified BaseSnapshot -> readonly loose object store.

    Returns the store path. Create-only; an existing store is reused only if
    its manifest names exactly this base reference and object set.
    """
    require(type(base) is BaseSnapshot, 'git_base_store')
    root = Path(root)
    require(root.is_absolute() and root.resolve() == root and root.is_dir(), 'git_base_store_root')
    ref = base.reference
    final = root / ref.snapshot_sha256
    manifest = encoded({'schema': 'minimoi.git-base-odb/1', 'reference': ref.__dict__,
                        'objects': sorted(base._rows)})
    if final.exists():
        require((final / ODB_MANIFEST).read_bytes() == manifest, 'git_base_store_changed')
        return final
    staging = root / ('.install-' + str(uuid4()))
    (staging / 'objects').mkdir(parents=True, mode=0o755)
    for oid, row in base._rows.items():
        require(_loose(staging / 'objects', row['kind'], base.read(oid, row['kind'])) == oid, 'git_base_store_object')
    fd = os.open(staging / ODB_MANIFEST, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o444)
    with os.fdopen(fd, 'wb') as out:
        out.write(manifest)
        out.flush()
        os.fsync(out.fileno())
    for folder, dirs, _ in os.walk(staging):
        for name in dirs:
            os.chmod(Path(folder) / name, 0o555)
    os.rename(staging, final)  # BSD needs the moved directory writable
    os.chmod(final, 0o555)
    return final


class FileCredential:
    """Root-only token file, read at use. Never stored on the object."""
    def __init__(self, path):
        path = Path(path)
        require(path.is_absolute() and not path.is_symlink(), 'git_credential')
        self.path = path

    def token(self):
        parent = self.path.parent.lstat()
        require(stat.S_ISDIR(parent.st_mode) and parent.st_uid == os.geteuid() and not parent.st_mode & 0o022,
                'git_credential')
        fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        try:
            st = os.fstat(fd)
            require(stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid() and st.st_nlink == 1
                    and not st.st_mode & 0o077 and 0 < st.st_size <= 512, 'git_credential')
            token = os.read(fd, 513).strip()
        finally:
            os.close(fd)
        require(re.fullmatch(rb'[A-Za-z0-9_]{20,255}', token) is not None, 'git_credential')
        return token

    def header(self):
        """Git smart-HTTP form (x-access-token basic auth)."""
        return 'Authorization: Basic ' + base64.b64encode(b'x-access-token:' + self.token()).decode()


class GitDeltaPushTarget:
    def __init__(self, *, target_id, repository_id, remote, base_stores, base_snapshots, retained, limits,
                 credential=None, git='/usr/bin/git'):
        # git is also spliced into a shell command line for local remotes (_pack).
        require(type(limits) is GitDeltaLimits and re.fullmatch(r'/[A-Za-z0-9_./-]+', str(git)) is not None, 'git_configuration')
        self.target_id, self.repository_id, self.kept, self.limits, self.git = (
            target_id, repository_id, retained, limits, git)
        self.base_stores, self.base_snapshots = Path(base_stores), Path(base_snapshots)
        for p in (self.base_stores, self.base_snapshots):
            require(p.is_absolute() and p.resolve() == p and p.is_dir(), 'git_base_roots')
        if type(remote) is str and remote.startswith('https://'):
            require(HTTPS.fullmatch(remote) is not None and credential is not None, 'git_remote')
            self.local = False
        else:
            remote = Path(remote)
            require(remote.is_absolute() and remote.resolve() == remote and remote.is_dir() and credential is None,
                    'git_remote')
            self.local = True
        self.remote, self.credential = str(remote), credential

    # ------------------------------------------------------------- git child
    def _env(self, extra=()):
        allow = 'file' if self.local else 'https'
        config = [('core.hooksPath', '/dev/null'), ('protocol.allow', 'never'), (f'protocol.{allow}.allow', 'always'),
                  ('credential.helper', ''), ('http.followRedirects', 'false'), ('core.askPass', ''),
                  ('push.negotiate', 'true'), *extra]
        env = {'PATH': '/usr/bin:/bin', 'HOME': '/nonexistent', 'LANG': 'C', 'GIT_CONFIG_NOSYSTEM': '1',
               'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_TERMINAL_PROMPT': '0', 'GIT_NO_REPLACE_OBJECTS': '1',
               'GIT_ASKPASS': '/bin/false', 'SSH_ASKPASS': '/bin/false', 'GIT_CONFIG_COUNT': str(len(config))}
        for i, (key, value) in enumerate(config):
            env[f'GIT_CONFIG_KEY_{i}'], env[f'GIT_CONFIG_VALUE_{i}'] = key, value
        return env

    def _run(self, path, *args, data=None, end, check=True, remote=False):
        """Bounded child: fixed env, capped files/output, killed with its group."""
        require(end > time.monotonic(), 'git_timeout')
        extra = (('http.extraHeader', self.credential.header()),) if remote and self.credential else ()
        wrapper = ('import os,resource,sys; resource.setrlimit(resource.RLIMIT_FSIZE,(67108864,67108864)); '
                   'os.execv(sys.argv[1],sys.argv[1:])')
        argv = [sys.executable, '-I', '-c', wrapper, self.git] + (['--git-dir', str(path)] if path else []) + list(args)
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env=self._env(extra), close_fds=True, start_new_session=True)
        output = {'out': bytearray(), 'err': bytearray()}
        pending = memoryview(data or b'')
        try:
            with selectors.DefaultSelector() as selector:
                for stream, key in ((proc.stdout, 'out'), (proc.stderr, 'err')):
                    os.set_blocking(stream.fileno(), False)
                    selector.register(stream, selectors.EVENT_READ, key)
                if pending:
                    os.set_blocking(proc.stdin.fileno(), False)
                    selector.register(proc.stdin, selectors.EVENT_WRITE, 'in')
                else:
                    proc.stdin.close()
                while selector.get_map():
                    remaining = end - time.monotonic()
                    require(remaining > 0, 'git_timeout')
                    for key, _ in selector.select(min(remaining, .2)):
                        stream = key.fileobj
                        if key.data == 'in':
                            try:
                                pending = pending[os.write(stream.fileno(), pending[:65536]):]
                            except BrokenPipeError:
                                pending = memoryview(b'')
                            if not pending:
                                selector.unregister(stream)
                                stream.close()
                        else:
                            chunk = os.read(stream.fileno(), 65536)
                            if not chunk:
                                selector.unregister(stream)
                                stream.close()
                                continue
                            require(len(output[key.data]) + len(chunk) < 1114112, 'git_output_limit')
                            output[key.data].extend(chunk)
                proc.wait(timeout=max(.001, end - time.monotonic()))
            if check:
                require(proc.returncode == 0, 'git_command_failed')
            return bytes(output['out']) if proc.returncode == 0 else None
        finally:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if not stream.closed:
                    stream.close()

    def _pack(self, side):
        """Local remotes: the remote-side git drops GIT_CONFIG_* (local_repo_env),
        so hooks off must be on its own command line; -c beats repo config."""
        if not self.local:
            return ()
        return (f'--{side}-pack={self.git} -c core.hooksPath=/dev/null {side}-pack',)

    # ----------------------------------------------------------- binding
    def _validated(self, pub, raw):
        verify_bytes(pub, raw)
        doc = json.loads(raw)
        require(type(doc) is dict and type(doc.get('base')) is dict, 'git_artifact')
        ref = BaseSnapshotRef(**doc['base'])
        require(ref.repository_id == self.repository_id, 'git_repository')
        snapshot = self.base_snapshots / ref.snapshot_sha256
        base = BaseSnapshot.open_verified(root=str(snapshot), reference=ref, limits=self.limits)
        checked = GitDeltaArtifact.parse(raw, base=base, limits=self.limits)
        e = checked.effect
        require(pub.target == self.target_id and pub.target_version == 'absent'
                and e.repository_id == self.repository_id and e.operation_id == pub.operation_id
                and (pub.base_revision, pub.result_revision) == (ref.base_commit, checked.result_commit_oid),
                'git_approved_refset')
        document = e.document()
        marker = encoded(dict(schema=document['marker_format'], repository_id=self.repository_id,
                              operation_id=pub.operation_id, request_sha256=pub.request.arguments_sha256,
                              result_commit=checked.result_commit_oid, branch=document['branch']))
        return base, checked, document, marker

    @staticmethod
    def _marker_commit(result, marker):
        when = '0 +0000'
        who = 'minimoi publisher <publisher@minimoi.invalid>'
        return (f'tree {EMPTY_TREE}\nparent {result}\nauthor {who} {when}\ncommitter {who} {when}\n\n'.encode()
                + marker + b'\n')

    def _store(self, base):
        store = self.base_stores / base.reference.snapshot_sha256
        st = store.lstat()
        require(stat.S_ISDIR(st.st_mode) and st.st_uid == os.geteuid() and not st.st_mode & 0o222, 'git_base_store')
        manifest = encoded({'schema': 'minimoi.git-base-odb/1', 'reference': base.reference.__dict__,
                            'objects': sorted(base._rows)})
        require((store / ODB_MANIFEST).read_bytes() == manifest, 'git_base_store_changed')
        return store / 'objects'

    def _remote_refs(self, document, end):
        """Exact current values of BOTH refs on the remote, or None per ref."""
        out = self._run(None, 'ls-remote', '--refs', *self._pack('upload'), self.remote, document['branch'],
                        document['marker'], end=end, remote=True)
        wanted, values = {document['branch'], document['marker']}, {}
        for line in out.decode('ascii').splitlines():
            oid, ref = line.split('\t')
            # ls-remote patterns match ref-name tails (refs/x/<name> too): keep
            # only the two exact names; a foreign look-alike must not block.
            if ref in wanted:
                require(ref not in values, 'git_remote_ambiguous')
                values[ref] = oid
        return values.get(document['branch']), values.get(document['marker'])

    # ------------------------------------------------------------- effect
    def send(self, pub, raw, deadline):
        base, checked, document, marker = self._validated(pub, raw)
        end = time.monotonic() + min(120, max(0, (deadline - datetime.now(timezone.utc)).total_seconds()))
        objects = self._store(base)
        with tempfile.TemporaryDirectory(prefix='publisher-overlay-') as root:
            path = Path(root) / 'overlay.git'
            self._run(None, 'init', '--bare', '--template=', str(path), end=end)
            (path / 'objects' / 'info' / 'alternates').write_text(str(objects) + '\n')
            (path / 'shallow').write_text(base.reference.base_commit + '\n')
            for oid, obj in checked.new_objects.items():
                require(_loose(path / 'objects', obj.kind, obj.data) == oid, 'git_overlay_object')
            require(_loose(path / 'objects', 'tree', b'') == EMPTY_TREE, 'git_overlay_object')
            marker_id = _loose(path / 'objects', 'commit', self._marker_commit(checked.result_commit_oid, marker))
            # Connectivity of the exact result over overlay + readonly base.
            listed = self._run(path, 'rev-list', '--objects', '--no-object-names', checked.result_commit_oid,
                               '--not', base.reference.base_commit, end=end).split()
            require(checked.result_commit_oid.encode() in listed, 'git_overlay_incomplete')
            require(datetime.now(timezone.utc) < deadline, 'git_deadline')
            require(self._remote_refs(document, end) == (None, None), 'git_ref_not_absent')
            # ONE atomic push of both refs, each leased as absent. No retry.
            # Git skips an absent lease for a ref already holding the pushed
            # value: after the pre-check above, the only state that can slip
            # through is the approved one itself (branch at result_commit).
            self._run(path, 'push', '--atomic', '--porcelain', '--no-verify', *self._pack('receive'),
                      '--force-with-lease=' + document['branch'] + ':',
                      '--force-with-lease=' + document['marker'] + ':', self.remote,
                      checked.result_commit_oid + ':' + document['branch'], marker_id + ':' + document['marker'],
                      end=end, remote=True)

    def readback(self, pub):
        try:
            _, checked, document, marker = self._validated(pub, self.kept.get(pub.artifact_sha256))
            branch, mark = self._remote_refs(document, time.monotonic() + 60)
        except Exception:
            return Readback('unknown')
        expected = object_id('commit', self._marker_commit(checked.result_commit_oid, marker))
        if (branch, mark) != (checked.result_commit_oid, expected):
            return Readback('unknown')
        observation = encoded({'scope': pub.scope, 'request': pub.request.arguments_sha256, 'target': pub.target,
                               'remote_kind': 'local' if self.local else 'https', 'branch': document['branch'],
                               'marker': document['marker'], 'result_commit': checked.result_commit_oid,
                               'marker_commit': mark, 'artifact_sha256': pub.artifact_sha256})
        evidence = str(uuid4())
        self.kept.bind(pub.scope[:2], 'readback', evidence, observation)
        return Readback('matched', pub.request.arguments_sha256, evidence)
