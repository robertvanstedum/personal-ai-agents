"""Offline disposable Git ref publication, with original-effect target readback.

No URLs, credentials, remotes, working-tree hooks or shell. Operator supplies an
exclusive private bare target and fixed ref. Git object creation is preparation;
one atomic update-ref transaction publishes ref + correlation marker. No PR is
created. A future PR adapter requires its own approved existing-authority receipt.
"""
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import subprocess
from uuid import uuid4

from .contracts import Readback, require, verify_bytes
from .retained import encoded

SHA = re.compile(r'[0-9a-f]{40}')


class LocalGitTarget:
    def __init__(self, targets, retained, *, git='/usr/bin/git'):
        self.targets = {}
        self.kept, self.git = retained, git
        require(Path(git).is_absolute(), 'git_binary')
        for ident, (path, ref) in targets.items():
            path = Path(path)
            require(path.is_absolute() and not path.is_symlink() and path.is_dir(), 'git_target')
            require(re.fullmatch(r'refs/heads/publisher/[A-Za-z0-9_-]+', ref) is not None, 'git_ref')
            self.targets[ident] = (path.resolve(), ref)
            require(self._git(path, 'rev-parse', '--is-bare-repository').strip() == b'true', 'git_not_bare')
            # A dedicated clean target, not arbitrary user-owned repo configuration.
            config = self._git(path, 'config', '--local', '--list').decode().splitlines()
            require(all(line.split('=', 1)[0] in ('core.repositoryformatversion', 'core.filemode',
                'core.bare', 'core.logallrefupdates', 'core.ignorecase', 'core.precomposeunicode')
                for line in config), 'git_target_config')

    def _git(self, path, *args, data=None, check=True):
        env = {'PATH': '/usr/bin:/bin', 'HOME': '/nonexistent', 'LANG': 'C',
               'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null',
               'GIT_TERMINAL_PROMPT': '0', 'GIT_NO_REPLACE_OBJECTS': '1',
               'GIT_AUTHOR_NAME': 'Synthetic publisher', 'GIT_AUTHOR_EMAIL': 'fixture@example.invalid',
               'GIT_COMMITTER_NAME': 'Synthetic publisher', 'GIT_COMMITTER_EMAIL': 'fixture@example.invalid',
               'GIT_AUTHOR_DATE': '2000-01-01T00:00:00+0000', 'GIT_COMMITTER_DATE': '2000-01-01T00:00:00+0000'}
        result = subprocess.run([self.git, '--git-dir', str(path), '-c', 'core.hooksPath=/dev/null',
            '-c', 'protocol.allow=never', *args], input=data, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, env=env, timeout=10, close_fds=True)
        if check:
            require(result.returncode == 0, 'git_command_failed')
        return result.stdout if result.returncode == 0 else None

    def _target(self, pub):
        require(pub.target in self.targets, 'target_unavailable')
        path, ref = self.targets[pub.target]
        require(path.resolve() == path and not path.is_symlink(), 'git_target_changed')
        return path, ref

    def prepare_commit(self, target, artifact, base):
        """Trusted fixture preparation: return deterministic result commit ID.
        Does not change a ref or count as publication. Caller pins result in approval.
        """
        path, _ = self.targets[target]
        require(SHA.fullmatch(base) is not None, 'git_base')
        doc = json.loads(artifact)
        require(type(doc) is dict and set(doc) == {'files', 'message'}, 'git_artifact')
        files = doc['files']
        require(type(files) is dict and 0 < len(files) <= 32 and
                type(doc['message']) is str and 0 < len(doc['message']) <= 2000, 'git_artifact')
        tree = b''
        for name, content in sorted(files.items()):
            require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}', name) is not None
                    and name.lower() != '.git' and type(content) is str
                    and len(content.encode()) <= 1024 * 1024, 'git_artifact')
            blob = self._git(path, 'hash-object', '-w', '--stdin', data=content.encode()).strip()
            tree += b'100644 blob ' + blob + b'\t' + name.encode() + b'\n'
        tree_sha = self._git(path, 'mktree', data=tree).strip().decode()
        return self._git(path, 'commit-tree', tree_sha, '-p', base,
                         data=doc['message'].encode()).strip().decode()

    def send(self, pub, artifact, deadline):
        verify_bytes(pub, artifact)
        path, ref = self._target(pub)
        require(SHA.fullmatch(pub.result_revision) is not None and
                (pub.target_version == 'absent' or SHA.fullmatch(pub.target_version)), 'git_binding')
        commit = self.prepare_commit(pub.target, artifact, pub.base_revision)
        require(commit == pub.result_revision, 'git_result_changed')
        marker = 'refs/minimoi-effects/' + pub.operation_id
        marker_sha = self._git(path, 'hash-object', '-w', '--stdin',
                               data=encoded({'request': pub.request.arguments_sha256})).strip().decode()
        expected = '0' * 40 if pub.target_version == 'absent' else pub.target_version
        require(datetime.now(timezone.utc) < deadline, 'git_deadline')
        # Admission-time deadline only: a paused Git process can finish later.
        # Never claim hard target time fencing; committed/unknown effects cannot
        # be replaced or resent. Readback records any late admitted completion.
        # Git's ref transaction atomically commits both the physical target and
        # correlation. Existing marker or changed target refuses the entire write.
        self._git(path, 'update-ref', '--stdin', data=(f'start\nupdate {ref} {commit} {expected}\n'
            f'create {marker} {marker_sha}\nprepare\ncommit\n').encode())

    def readback(self, pub):
        path, ref = self._target(pub)
        current = self._git(path, 'rev-parse', '--verify', ref, check=False)
        marker = self._git(path, 'cat-file', 'blob', 'refs/minimoi-effects/' + pub.operation_id, check=False)
        if current is None or marker != encoded({'request': pub.request.arguments_sha256}):
            return Readback('unknown')
        if current.strip().decode() != pub.result_revision:
            return Readback('unknown')
        # Verify retained bytes still produce the exact pinned commit. No ref
        # mutation on readback (object preparation is deliberately NOT called).
        commit = self._git(path, 'cat-file', 'commit', pub.result_revision, check=False)
        if commit is None:
            return Readback('unknown')
        def valid_object(kind, raw, oid):
            return hashlib.sha1(f'{kind} {len(raw)}\0'.encode() + raw).hexdigest() == oid
        if not valid_object('commit', commit, pub.result_revision):
            return Readback('unknown')
        doc = json.loads(self.kept.get(pub.artifact_sha256))
        headers, message = commit.split(b'\n\n', 1)
        parents = [line[7:].decode() for line in headers.splitlines() if line.startswith(b'parent ')]
        if parents != [pub.base_revision] or message.rstrip(b'\n') != doc['message'].encode().rstrip(b'\n'):
            return Readback('unknown')
        tree_id = headers.splitlines()[0].removeprefix(b'tree ').decode()
        tree = self._git(path, 'cat-file', 'tree', tree_id, check=False)
        if tree is None or not valid_object('tree', tree, tree_id):
            return Readback('unknown')
        listing = self._git(path, 'ls-tree', '-z', tree_id, check=False)
        if listing is None:
            return Readback('unknown')
        seen = {}
        for entry in listing.rstrip(b'\0').split(b'\0'):
            meta, name = entry.split(b'\t', 1)
            mode, kind, oid = meta.decode().split(' ')
            if mode != '100644' or kind != 'blob':
                return Readback('unknown')
            blob = self._git(path, 'cat-file', 'blob', oid, check=False)
            if blob is None or not valid_object('blob', blob, oid):
                return Readback('unknown')
            seen[name.decode()] = blob
        if seen != {name: text.encode() for name, text in doc['files'].items()}:
            return Readback('unknown')
        observation = encoded({'scope': pub.scope, 'request': pub.request.arguments_sha256,
                               'target': pub.target, 'ref': ref, 'commit': pub.result_revision,
                               'commit_object_sha256': hashlib.sha256(commit).hexdigest()})
        evidence = str(uuid4())
        self.kept.bind(pub.scope[:2], 'readback', evidence, observation)
        return Readback('matched', pub.request.arguments_sha256, evidence)
