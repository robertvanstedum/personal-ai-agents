"""Review packet from the exact edition; verdicts bound to that edition only."""
from dataclasses import replace
import json
from types import SimpleNamespace

import pytest
from core.minimoi_actions.context import ActionContractError
from core.agent_publisher.retained import encoded
from services.agent_publisher_runtime.review_packet import parse_verdict, record_review, review_packet, SCHEMA
from tests.agent_publisher_git.test_delta_artifact import LIMITS
from tests.agent_publisher_git.test_delta_target import BASE_FILES, rig  # noqa: F401


def packet(rig, files):  # noqa: F811
    pub, raw, _ = rig['publication'](files)
    return pub, raw, review_packet(raw, base_snapshots=rig['snapshots'], repository_id='repo', limits=LIMITS,
                                   pub=pub).decode()


def answer(pub, **changes):
    doc = dict(schema=SCHEMA, artifact_sha256=pub.artifact_sha256, result_revision=pub.result_revision,
               verdict='approved', blocking_findings=[])
    doc.update(changes)
    return ('I read the change.\n```minimoi-review-verdict\n' + json.dumps(doc) + '\n```\n').encode()


def test_packet_binds_the_edition_and_shows_the_real_change(rig):  # noqa: F811
    files = {**BASE_FILES, 'keep.txt': ('100644', b'keep\nadded line\n'), 'nested/run': ('100755', b'run'),
             'new.txt': ('100644', b'brand new\n'), 'bin.dat': ('100644', b'\0\1\2')}
    files.pop('big.bin')
    pub, _, text = packet(rig, files)
    binding = json.loads(text.split('## Binding\n```json\n')[1].split('\n```')[0])
    assert binding == dict(artifact_sha256=pub.artifact_sha256, result_revision=pub.result_revision,
                           base_revision=pub.base_revision, operation_id=pub.operation_id,
                           request_sha256=pub.request.arguments_sha256, repository_id='repo')
    assert '+added line' in text and '+brand new' in text
    assert '`nested/run`: 100644' in text and '-> 100755' in text  # mode-only change listed
    assert '`big.bin`:' in text and '-> absent' in text
    assert '`bin.dat`: non-text' in text
    assert text.count('```minimoi-review-verdict') == 1


def test_packet_refuses_another_edition(rig):  # noqa: F811
    pub, raw, _ = rig['publication']()
    for bad in (replace(pub, result_revision='a' * 40), replace(pub, artifact_sha256='b' * 64)):
        with pytest.raises(ActionContractError):
            review_packet(raw, base_snapshots=rig['snapshots'], repository_id='repo', limits=LIMITS, pub=bad)
    with pytest.raises(ActionContractError, match='review_repository'):
        review_packet(raw, base_snapshots=rig['snapshots'], repository_id='other', limits=LIMITS, pub=pub)


def test_oversized_diffs_point_at_the_tree(rig):  # noqa: F811
    big = ''.join(f'line {i}\n' for i in range(20000)).encode()
    _, _, text = packet(rig, {**BASE_FILES, 'huge.txt': ('100644', big)})
    assert '`huge.txt`: diff over 64 KiB' in text


def test_verdict_is_accepted_only_for_this_edition(rig):  # noqa: F811
    pub, _, _ = packet(rig, None)
    assert parse_verdict(answer(pub), pub) == ('approved', ())
    assert parse_verdict(answer(pub, verdict='rejected', blocking_findings=['  breaks X  ']), pub) == (
        'rejected', ('breaks X',))
    bad = [answer(pub, artifact_sha256='c' * 64), answer(pub, result_revision='d' * 40),
           answer(pub, verdict='maybe'), answer(pub, verdict='approved', blocking_findings=['real defect']),
           answer(pub, schema='other'), answer(pub, extra=1), answer(pub) + answer(pub), b'no verdict at all',
           answer(pub, blocking_findings=['']), b'```minimoi-review-verdict\nnot json\n```']
    for output in bad:
        with pytest.raises(ActionContractError):
            parse_verdict(output, pub)


def test_record_review_uses_the_installed_session(rig):  # noqa: F811
    pub, _, _ = packet(rig, None)
    calls = []
    session = SimpleNamespace(review=lambda **kw: calls.append(kw) or 'recorded')
    out = answer(pub, verdict='rejected', blocking_findings=['missing test'])
    assert record_review(session, pub, out) == 'recorded'
    assert calls == [dict(verdict='rejected', blocking_findings=('missing test',), report=out)]
    with pytest.raises(ActionContractError):
        record_review(session, pub, answer(pub, result_revision='e' * 40))
    assert len(calls) == 1
