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
if removal fails the call fails. An edition already installed is refused
(create-only): reuse its checkout.

The returned checkout is then sealed after the host readonly bind mount
(seal_checkout) and named by a review profile whose commit is the result
commit, so register_profile binds the profile to this edition and no other.
No container start, no qualification, no task authority.
"""
import hashlib
import io
import json
from pathlib import Path
import shutil
import tarfile
import tempfile

from core.agent_publisher.git_base import BaseSnapshot, BaseSnapshotRef, walk_tree
from core.agent_publisher.git_delta_artifact import GitDeltaArtifact
from core.agent_publisher.git_delta_target import _loose
from . import build_workspace as bw
from .config import need
from .registry import _root, check_time, git_tree, initialize, install_checkout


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
        return install_checkout(root, repo, result_revision, archive, git=git, deadline=deadline,
                                omit_symlinks=links)
    finally:
        shutil.rmtree(scratch)
