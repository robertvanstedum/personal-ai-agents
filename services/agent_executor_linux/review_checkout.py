"""Installer only: one exact edition's result tree as a retained readonly checkout.

The independent reviewer (profile claude-subscription-review-v1) reads the
result tree through the ordinary research tools over /checkout. That checkout
is produced here from trusted inputs only: a base already registered in this
registry (bases/<snapshot>, re-verified in full) and the verified delta
artifact naming that base. The result commit's objects go into a fresh
scratch object store and a tar of exactly the result tree is written here
from those objects (no git archive, so no .gitattributes export rules,
filters or line-ending conversion can change it); the ordinary
install_checkout then verifies every member against the commit's tree as Git
lists it before anything is retained. The scratch store is always removed;
if removal fails the call fails. The archive is a function of the result tree,
so a repeated install finds the checkout it already made and reuses it.

install_review_edition then adds the host readonly bind mount, seals the
checkout (every file verified again through that mount) and registers it as
the one tree a review launch at this repository and commit can read. It is
repeatable after a crash at any step and after a host reboot. The reviewer
seat itself is qualified once; nothing about it changes per edition.
No container start, no qualification, no task authority.
"""
from contextlib import contextmanager
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tarfile
import tempfile
import time

from core.agent_publisher.git_base import BaseSnapshot, BaseSnapshotRef, walk_tree
from core.agent_publisher.git_delta_artifact import GitDeltaArtifact
from core.agent_publisher.git_delta_target import _loose
from . import build_workspace as bw
from .config import need
from .registry import (_directory, _json, _profile, _read, _root, _verify_checkout, canonical, check_time, git_tree, initialize,
                       install_checkout, register_edition, review_edition, seal_checkout, sha)


def kept_checkout(kept, commit, *, deadline):
    """What install_checkout returned when it made this checkout. Not verified here; seal_checkout does that."""
    raw = _read(kept / 'manifest.json', deadline=deadline)
    manifest = json.loads(raw)
    need(manifest['commit'] == commit)
    return {'archive_sha256': 'sha256:' + kept.name, 'manifest_sha256': sha(raw),
            'tree_identity': _directory(kept / 'tree', os.geteuid(), 0o555),
            'projection_sha256': sha(canonical(manifest['projection']))}


def install_review_checkout(root, raw, *, artifact_sha256, result_revision, git='/usr/bin/git', deadline):
    """Verified result checkout of exactly (artifact_sha256, result_revision)."""
    root = _root(root)
    initialize(root)
    need(type(raw) is bytes and hashlib.sha256(raw).hexdigest() == artifact_sha256)
    doc = json.loads(raw)
    need(type(doc) is dict and type(doc.get('base')) is dict)
    ref = BaseSnapshotRef(**doc['base'])
    registered, _, path = bw.registered_base(root, ref.snapshot_sha256, deadline=deadline, content=True)
    need(registered['reference'] == doc['base'])
    base = BaseSnapshot.open_verified(root=str(path / 'snapshot'), reference=ref, limits=bw.limits())
    checked = GitDeltaArtifact.parse(raw, base=base, limits=bw.limits())
    need(checked.result_commit_oid == result_revision and checked.artifact_sha256 == artifact_sha256)
    scratch = Path(tempfile.mkdtemp(prefix='.review-', dir=root / 'checkouts'))
    try:
        repo = scratch / 'repo.git'
        for folder in (repo, repo / 'objects', repo / 'refs', repo / 'refs' / 'heads'):
            folder.mkdir(mode=0o700)
        (repo / 'HEAD').write_bytes(b'ref: refs/heads/main\n')
        (repo / 'config').write_bytes(b'[core]\n\trepositoryformatversion = 0\n\tbare = true\n')
        objects = repo / 'objects'
        for oid, row in base._rows.items():
            check_time(deadline)
            need(_loose(objects, row['kind'], base.read(oid, row['kind'])) == oid)
        for oid, obj in checked.new_objects.items():
            check_time(deadline)
            need(_loose(objects, obj.kind, obj.data) == oid)
        base.recheck()

        def read(oid, kind):
            if oid in checked.new_objects:
                need(checked.new_objects[oid].kind == kind)
                return checked.new_objects[oid].data
            return base.read(oid, kind)

        def meta(oid):
            if oid in checked.new_objects:
                obj = checked.new_objects[oid]
                return dict(kind=obj.kind, size=len(obj.data))
            return base.metadata(oid)
        entries, _ = walk_tree(checked.result_tree_oid, read=read, metadata=meta, limits=bw.limits())
        # Git's own listing of the commit is the authority install_checkout checks against.
        expected = git_tree(repo, result_revision, git=git, deadline=deadline)
        leaves = {p: e for p, e in entries.items() if e[0] != '40000'}
        need(set(leaves) == set(expected))
        links = tuple(sorted(p for p, f in expected.items() if f['symlink']))
        archive = scratch / 'result.tar'
        with open(archive, 'xb') as out, tarfile.open(fileobj=out, mode='w|', format=tarfile.PAX_FORMAT,
                                                       pax_headers={'comment': result_revision}) as tar:
            for path in sorted(leaves):
                check_time(deadline)
                mode, oid = leaves[path]
                data = read(oid, 'blob')
                info = tarfile.TarInfo(path)
                info.mtime, info.uid, info.gid, info.uname, info.gname = 0, 0, 0, '', ''
                if mode == '120000':
                    info.type, info.linkname, info.mode = tarfile.SYMTYPE, data.decode('utf-8'), 0o777
                    tar.addfile(info)
                else:
                    info.size, info.mode = len(data), 0o755 if mode == '100755' else 0o644
                    tar.addfile(info, io.BytesIO(data))
        archive.chmod(0o600)
        with open(archive, 'rb') as stream:
            digest = hashlib.sha256()
            for chunk in iter(lambda: stream.read(1 << 20), b''):
                check_time(deadline)
                digest.update(chunk)
        kept = root / 'checkouts' / digest.hexdigest()
        if kept.exists():  # made by an earlier run; sealing verifies every file again
            return kept_checkout(kept, result_revision, deadline=deadline)
        return install_checkout(root, repo, result_revision, archive, git=git, deadline=deadline,
                                omit_symlinks=links)
    finally:
        shutil.rmtree(scratch)


class ReadOnlyBind:
    """Fixed-argv host bind mount of one retained tree onto itself; root only."""
    MOUNT, TABLE = '/usr/bin/mount', '/proc/self/mountinfo'

    def _readonly(self, tree):
        """One entry per mount at exactly this tree: whether it is read-only."""
        with open(self.TABLE, 'rb') as stream:
            data = stream.read(1024 * 1024 + 1)
        need(len(data) <= 1024 * 1024)
        rows = [line.split() for line in data.decode('ascii').splitlines()]
        return ['ro' in row[5].split(',') for row in rows
                if re.sub(r'\\([0-7]{3})', lambda m: chr(int(m[1], 8)), row[4]) == str(tree)]

    def _mount(self, options, *paths, deadline):
        subprocess.run([self.MOUNT, '-o', options, *paths],
                       env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LC_ALL': 'C'}, stdin=subprocess.DEVNULL,
                       capture_output=True, check=True, timeout=max(.1, deadline - time.monotonic()))

    def ensure(self, tree, *, deadline):
        check_time(deadline)
        now = self._readonly(tree)
        if not now:  # first install, or gone after a reboot
            self._mount('bind,ro,nodev,nosuid', str(tree), str(tree), deadline=deadline)
        elif now == [False]:  # mount(8) binds first and sets read-only second; it was stopped in between
            self._mount('remount,bind,ro,nodev,nosuid', str(tree), deadline=deadline)
        need(self._readonly(tree) == [True])


@contextmanager
def _installing(root, deadline):
    """One edition install or remount at a time on this host."""
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        while True:
            check_time(deadline)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                time.sleep(.05)
        yield
    finally:
        os.close(fd)


def _tree(root, checkout):
    return root / 'checkouts' / checkout['archive_sha256'][7:] / 'tree'


def install_review_edition(root, raw, *, repository_id, artifact_sha256, result_revision, binds, mounts,
                           git='/usr/bin/git', deadline):
    """The registered review checkout of this result commit, installing what is missing."""
    root = _root(root)
    with _installing(root, deadline):
        initialize(root)
        checkout = review_edition(root, repository_id, result_revision, deadline=deadline)
        if checkout is not None:
            binds.ensure(_tree(root, checkout), deadline=deadline)
            _verify_checkout(root, checkout, result_revision, deadline, mounts=mounts, content=True)
            return checkout
        need(type(raw) is bytes and json.loads(raw)['base']['repository_id'] == repository_id)
        checkout = install_review_checkout(root, raw, artifact_sha256=artifact_sha256,
                                           result_revision=result_revision, git=git, deadline=deadline)
        binds.ensure(_tree(root, checkout), deadline=deadline)
        sealed = seal_checkout(root, checkout, mounts=mounts, deadline=deadline)
        register_edition(root, repository_id=repository_id, commit=result_revision, checkout=sealed, mounts=mounts,
                         deadline=deadline)
        return sealed


def remount_profile(root, profile_digest, *, binds, deadline):
    """Controller start: a reboot dropped the mount of this profile's one checkout, and a
    launch without it would stay an unresolved allocation. The launch still verifies it."""
    root = _root(root)
    with _installing(root, deadline):
        binds.ensure(_tree(root, _profile(root, profile_digest, deadline)['checkout']), deadline=deadline)


def remount_editions(root, *, binds, deadline):
    """Reviewer controller start: a reboot dropped every bind mount. An edition
    that cannot be mounted stays unready, and its launch is refused; it must not
    keep the others from being reviewed."""
    root = _root(root)
    with _installing(root, deadline):
        initialize(root)
        for path in sorted((root / 'editions').glob('[0-9a-f]*.json')):
            try:
                binds.ensure(_tree(root, _json(path, deadline)['checkout']), deadline=deadline)
            except Exception:
                check_time(deadline)
