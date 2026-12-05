"""Independent review input and verdict, bound to one exact edition.

The packet is built by trusted code from the verified delta artifact and the
retained base, never from the author's conversation or summary: the binding
(operation, artifact digest, base/result revisions, request digest), the full
change manifest, and bounded unified diffs of text files. The reviewer runs
as its own enrolled session (provider-neutral here) and must end with exactly
one verdict block naming the same artifact digest and result revision. A
verdict for any other edition is refused; a review may report findings but
cannot alter the edition it judges. The broker records it with the
reviewer's own token (EvidenceBroker.review), never the author's.
"""
import difflib
import json
import re

from core.agent_publisher.contracts import require, verify_bytes
from core.agent_publisher.git_base import BaseSnapshot, BaseSnapshotRef
from core.agent_publisher.git_delta_artifact import GitDeltaArtifact
from core.agent_publisher.retained import encoded

SCHEMA = 'minimoi.review-verdict/1'
FILE_DIFF_LIMIT = 64 * 1024
PACKET_LIMIT = 1024 * 1024
VERDICT_BLOCK = re.compile(r'```minimoi-review-verdict\n(.*?)\n```', re.S)


def _text(data):
    if b'\0' in data[:8192]:
        return None
    try:
        return data.decode('utf-8')
    except UnicodeDecodeError:
        return None


def review_packet(raw, *, base_snapshots, repository_id, limits, pub):
    verify_bytes(pub, raw)
    doc = json.loads(raw)
    require(type(doc) is dict and type(doc.get('base')) is dict, 'review_artifact')
    ref = BaseSnapshotRef(**doc['base'])
    require(ref.repository_id == repository_id, 'review_repository')
    from pathlib import Path
    base = BaseSnapshot.open_verified(root=str(Path(base_snapshots) / ref.snapshot_sha256), reference=ref,
                                      limits=limits)
    checked = GitDeltaArtifact.parse(raw, base=base, limits=limits)
    require((pub.base_revision, pub.result_revision) == (ref.base_commit, checked.result_commit_oid),
            'review_revisions')
    objects = checked.new_objects

    def blob(oid):
        return objects[oid].data if oid in objects else base.read(oid, 'blob')

    binding = dict(artifact_sha256=pub.artifact_sha256, result_revision=pub.result_revision,
                   base_revision=pub.base_revision, operation_id=pub.operation_id,
                   request_sha256=pub.request.arguments_sha256, repository_id=repository_id)
    lines = ['# Independent review packet', '',
             'You are the independent reviewer of exactly this edition. Judge the change itself, from this',
             'packet and the read-only result tree; you have no access to the author or its conversation.',
             'Report blocking findings for defects that must be fixed before publication.', '',
             '## Binding', '```json', encoded(binding).decode(), '```', '',
             f'## Changed paths ({len(checked.change_manifest)})', '']
    leaves = []
    for c in checked.change_manifest:
        before = f'{c.before_mode} {c.before_oid[:12]}' if c.before_oid else 'absent'
        after = f'{c.after_mode} {c.after_oid[:12]}' if c.after_oid else 'absent'
        lines.append(f'- `{c.path}`: {before} -> {after}')
        if '40000' not in (c.before_mode, c.after_mode):
            leaves.append(c)
    lines += ['', '## Diffs', '']
    omitted = []
    for c in leaves:
        old = blob(c.before_oid) if c.before_oid else b''
        new = blob(c.after_oid) if c.after_oid else b''
        a, b = _text(old), _text(new)
        if a is None or b is None or '120000' in (c.before_mode, c.after_mode):
            lines.append(f'`{c.path}`: non-text or link change ({len(old)} -> {len(new)} bytes)')
            continue
        diff = ''.join(difflib.unified_diff(a.splitlines(True), b.splitlines(True), 'a/' + c.path, 'b/' + c.path))
        if len(diff.encode()) > FILE_DIFF_LIMIT:
            omitted.append(c.path)
            lines.append(f'`{c.path}`: diff over {FILE_DIFF_LIMIT // 1024} KiB; read it in the result tree')
            continue
        lines += ['```diff', diff.rstrip('\n'), '```']
    lines += ['', '## Your answer',
              'End with exactly one block in this form (no other block with this label):', '',
              '```minimoi-review-verdict',
              encoded(dict(schema=SCHEMA, artifact_sha256=pub.artifact_sha256, result_revision=pub.result_revision,
                           verdict='approved or rejected', blocking_findings=['one line per blocking defect'],
                           notes='optional')).decode(),
              '```', '']
    packet = '\n'.join(lines).encode()
    if len(packet) > PACKET_LIMIT:
        # Keep the binding, manifest and answer form; drop diffs, point at the tree.
        head = '\n'.join(lines[:lines.index('## Diffs')])
        tail = '\n'.join(lines[lines.index('## Your answer') - 1:])
        packet = (head + '\n## Diffs\n\nDiffs exceed the packet limit; read the changed paths in the result tree.\n'
                  + tail).encode()
    return packet


def parse_verdict(output, pub):
    """(verdict, blocking_findings) from the reviewer's output, for this edition only."""
    require(type(output) is bytes and len(output) <= 4 * 1024 * 1024, 'review_output')
    text = output.decode('utf-8', 'replace')
    blocks = VERDICT_BLOCK.findall(text)
    require(len(blocks) == 1, 'review_verdict_count')
    try:
        doc = json.loads(blocks[0])
    except ValueError:
        doc = None
    require(type(doc) is dict and set(doc) <= {'schema', 'artifact_sha256', 'result_revision', 'verdict',
                                               'blocking_findings', 'notes'}
            and doc.get('schema') == SCHEMA, 'review_verdict_form')
    require(doc.get('artifact_sha256') == pub.artifact_sha256 and doc.get('result_revision') == pub.result_revision,
            'review_other_edition')
    findings = doc.get('blocking_findings')
    require(doc.get('verdict') in ('approved', 'rejected') and type(findings) is list and len(findings) <= 100
            and all(type(f) is str and f.strip() and len(f) <= 2000 for f in findings), 'review_verdict_form')
    # An approval carrying blocking findings is a contradiction, not an approval.
    require(not (doc['verdict'] == 'approved' and findings), 'review_verdict_contradiction')
    return doc['verdict'], tuple(f.strip() for f in findings)


def record_review(session, pub, output):
    """Record through the installed candidate session (reviewer token bound there)."""
    verdict, findings = parse_verdict(output, pub)
    return session.review(verdict=verdict, blocking_findings=findings, report=output)
