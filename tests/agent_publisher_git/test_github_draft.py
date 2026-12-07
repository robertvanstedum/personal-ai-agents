"""GitHub draft PR target against a fake GitHub API; no network, no Postgres.

The verified-Git-publication dependency is the shared DraftDependency (proven
with real receipts in tests/agent_publisher_runtime/test_broker.py); here it is
replaced by a fixed verified source so the GitHub effect itself is exercised.
"""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import json
from types import SimpleNamespace
from uuid import uuid4

import pytest
from core.minimoi_actions.context import ActionContractError
from core.agent_publisher.contracts import Publication
from core.agent_publisher.github_draft import GitHubApi, GitHubDraftTarget
from core.agent_publisher.git_delta_target import FileCredential
from core.agent_publisher.retained import Retained, encoded

RESULT = 'c' * 40


class FakeGitHub:
    """Behaves like the pulls API for one repository: one open PR per head/base."""
    owner, repo = 'robert', 'e2e'

    def __init__(self):
        self.pulls, self.calls, self.fail_after_create = [], [], False

    def request(self, method, path, *, query=None, body=None, end):
        self.calls.append((method, path, query, body))
        if method == 'GET':
            owner, head = query['head'].split(':', 1)
            return 200, [p for p in self.pulls if owner == self.owner and p['head']['ref'] == head]
        if any(p['head']['ref'] == body['head'] and p['base']['ref'] == body['base'] and p['state'] == 'open'
               for p in self.pulls):
            return 422, {'message': 'A pull request already exists'}
        row = dict(number=len(self.pulls) + 1, node_id='PR_' + str(uuid4()), state='open', draft=body['draft'],
                   user=dict(login='publisher-bot'),
                   title=body['title'], body=body['body'], base=dict(ref=body['base']),
                   head=dict(ref=body['head'], sha=RESULT, repo=dict(full_name=f'{self.owner}/{self.repo}')))
        self.pulls.append(row)
        if self.fail_after_create:
            raise TimeoutError('github_transport')
        return 201, row


@pytest.fixture
def rig(tmp_path):
    kept = Retained(tmp_path / 'kept')
    git_op = str(uuid4())
    doc = dict(git_operation_id=git_op, git_request_sha256='a' * 64, title='Synthetic passed work',
               body='All independently verified checks passed', draft=True)
    raw = encoded(doc)
    pub = Publication(operation_id=str(uuid4()), principal_id='principal', environment='dev', installation_id='install',
                      restore_epoch='epoch', task_id='task', control_version='1',
                      artifact_sha256=hashlib.sha256(raw).hexdigest(), base_revision='b' * 40, result_revision=RESULT,
                      target='github-draft', target_version='absent', quality_ref=str(uuid4()), required_checks=('unit',))
    kept.put(raw)
    api = FakeGitHub()
    source = SimpleNamespace(result_revision=RESULT)

    def target(**changes):
        args = dict(target_id='github-draft', owner='robert', repo='e2e', base_branch='main',
                    author_login='Publisher-Bot', repository=None,
                    git_target=None, connect=None, observations=kept, api=api)
        args.update(changes)
        t = GitHubDraftTarget(**args)
        t._dependency = lambda p, a: (json.loads(a), source)
        return t
    return SimpleNamespace(pub=pub, raw=raw, doc=doc, api=api, target=target, kept=kept, git_op=git_op)


def deadline():
    return datetime.now(timezone.utc) + timedelta(seconds=30)


def test_one_draft_from_the_publisher_branch_and_exact_readback(rig):
    t = rig.target()
    t.send(rig.pub, rig.raw, deadline())
    [created] = rig.api.pulls
    assert created['head']['ref'] == 'publisher/' + rig.git_op and created['base']['ref'] == 'main'
    assert created['draft'] is True and created['title'] == rig.doc['title']
    assert rig.pub.operation_id in created['body'] and rig.pub.request.arguments_sha256 in created['body']
    post = [c for c in rig.api.calls if c[0] == 'POST']
    assert len(post) == 1 and post[0][3]['maintainer_can_modify'] is False
    seen = t.readback(rig.pub)
    assert seen.state == 'matched' and seen.request_sha256 == rig.pub.request.arguments_sha256 and seen.evidence_ref


@pytest.mark.parametrize('key,other', [('title', 'Another title'), ('body', 'Another text'), ('git_operation_id', str(uuid4()))])
def test_a_draft_that_reads_two_ways_is_refused_before_anything_is_looked_up(rig, key, other):
    from core.agent_publisher.local_draft import DraftDependency
    twice = b'{' + encoded({key: other})[1:-1] + b',' + rig.raw[1:]
    assert json.loads(twice) == rig.doc  # the last one wins, so the other text would be approved and not sent

    class Asked(DraftDependency):
        target_id = 'github-draft'

        def connect(self):
            raise LookupError
    with pytest.raises(LookupError):
        Asked()._dependency(replace(rig.pub, draft=True), rig.raw)
    for raw in (twice, b' ' + rig.raw):
        pub = replace(rig.pub, draft=True, artifact_sha256=hashlib.sha256(raw).hexdigest())
        with pytest.raises(ActionContractError, match='draft_artifact'):
            Asked()._dependency(pub, raw)


def test_lost_reply_is_found_by_readback_and_never_resent(rig):
    rig.api.fail_after_create = True
    t = rig.target()
    with pytest.raises(TimeoutError):
        t.send(rig.pub, rig.raw, deadline())
    assert t.readback(rig.pub).state == 'matched'
    rig.api.fail_after_create = False
    with pytest.raises(ActionContractError, match='github_draft_exists'):
        t.send(rig.pub, rig.raw, deadline())
    assert len(rig.api.pulls) == 1


def test_existing_pull_for_the_head_blocks_and_is_not_claimed(rig):
    rig.api.pulls.append(dict(number=9, node_id='PR_x', state='closed', draft=True, title='other', body='other',
                              user=dict(login='publisher-bot'), base=dict(ref='main'),
                              head=dict(ref='publisher/' + rig.git_op, sha=RESULT,
                                        repo=dict(full_name='SomeoneElse/e2e'))))
    t = rig.target()
    with pytest.raises(ActionContractError, match='github_draft_exists'):
        t.send(rig.pub, rig.raw, deadline())
    assert t.readback(rig.pub).state == 'unknown'
    assert not [c for c in rig.api.calls if c[0] == 'POST']


@pytest.mark.parametrize('change', [dict(draft=False), dict(title='edited'), dict(body='edited'),
                                    dict(base=dict(ref='other')), dict(head_sha='d' * 40), dict(fork=True),
                                    dict(user=dict(login='someone-else')), dict(user=None)])
def test_changed_or_foreign_pull_reads_back_unknown(rig, change):
    t = rig.target()
    t.send(rig.pub, rig.raw, deadline())
    row = rig.api.pulls[0]
    if 'head_sha' in change:
        row['head']['sha'] = change['head_sha']
    elif 'fork' in change:
        row['head']['repo'] = dict(full_name='stranger/e2e')
    else:
        row.update(change)
    assert t.readback(rig.pub).state == 'unknown'


def test_two_pulls_for_one_head_read_back_unknown(rig):
    t = rig.target()
    t.send(rig.pub, rig.raw, deadline())
    rig.api.pulls.append(dict(rig.api.pulls[0], number=2))
    assert t.readback(rig.pub).state == 'unknown'


def test_binding_mismatches_read_back_unknown(rig):
    t = rig.target()
    t.send(rig.pub, rig.raw, deadline())
    for pub in (replace(rig.pub, target='other'), replace(rig.pub, target_version='a' * 40),
                replace(rig.pub, draft=False), replace(rig.pub, operation_id=str(uuid4()))):
        assert t.readback(pub).state == 'unknown'


def test_configuration_refusals(rig):
    for bad in ('../main', 'main/', 'a..b', 'x.lock', '', 'a//b', 'a@{1}', '.hidden', 'a/.b', 'x.lock/y', 'main.',
                'refs/heads/main', 'publisher/x'):
        with pytest.raises(ActionContractError):
            rig.target(base_branch=bad)
    with pytest.raises(ActionContractError):
        rig.target(repo='other')  # api bound to a different repository


class FakeResponse:
    def __init__(self, status, raw):
        self.status, self.raw = status, raw

    def read(self, n):
        return self.raw[:n]


def test_api_client_uses_exact_host_tls_bearer_and_fixed_errors(tmp_path, monkeypatch):
    import http.client
    token = tmp_path / 'token'
    token.write_text('github_pat_' + 'A' * 40)
    token.chmod(0o600)
    seen = {}

    class Connection:
        def __init__(self, host, port, timeout, context):
            seen.update(host=host, port=port, verify=context.verify_mode, check=context.check_hostname)

        def request(self, method, url, body, headers):
            seen.update(method=method, url=url, auth=headers['Authorization'])

        def getresponse(self):
            return seen['response']

        def close(self):
            pass
    monkeypatch.setattr(http.client, 'HTTPSConnection', Connection)
    api = GitHubApi('robert', 'e2e', FileCredential(token))
    import ssl
    import time
    seen['response'] = FakeResponse(200, b'[]')
    assert api.request('GET', 'pulls', query={'head': 'robert:publisher/x'}, end=time.monotonic() + 5) == (200, [])
    assert (seen['host'], seen['port'], seen['verify'], seen['check']) == ('api.github.com', 443, ssl.CERT_REQUIRED, True)
    assert seen['url'].startswith('/repos/robert/e2e/pulls?') and 'github_pat' not in seen['url']
    assert seen['auth'] == 'Bearer github_pat_' + 'A' * 40
    seen['response'] = FakeResponse(302, b'')
    assert api.request('GET', 'pulls', end=time.monotonic() + 5) == (302, None)  # never followed
    seen['response'] = FakeResponse(200, b'x' * (1024 * 1024 + 1))
    with pytest.raises(ActionContractError, match='github_response_limit'):
        api.request('GET', 'pulls', end=time.monotonic() + 5)
    with pytest.raises(ActionContractError, match='github_request'):
        api.request('DELETE', 'pulls', end=time.monotonic() + 5)
    with pytest.raises(ActionContractError, match='github_request'):
        api.request('GET', 'git/refs', end=time.monotonic() + 5)

    def broken(*a, **kw):
        raise OSError('connection reset ' + 'github_pat_' + 'A' * 40)
    monkeypatch.setattr(Connection, 'getresponse', broken)
    with pytest.raises(TimeoutError) as error:
        api.request('GET', 'pulls', end=time.monotonic() + 5)
    assert 'github_pat' not in str(error.value) and error.value.__cause__ is None and error.value.__context__ is None


def test_owner_case_from_the_remote_still_matches_github_canonical_case(rig):
    rig.api.owner = 'Robert'
    t = rig.target(owner='Robert', api=rig.api)
    t.send(rig.pub, rig.raw, deadline())
    rig.api.pulls[0]['head']['repo']['full_name'] = 'robert/E2E'
    assert t.readback(rig.pub).state == 'matched'


@pytest.mark.parametrize('field,value', [('title', ' padded'), ('title', 'two\nlines'), ('title', 'tab\there'),
                                         ('body', 'crlf\r\nbody'), ('body', 'nul\x00'), ('body', 'trailing\n'),
                                         ('body', 'fake <!-- marker -->')])
def test_text_github_would_rewrite_is_refused_before_any_call(rig, field, value):
    doc = dict(rig.doc, **{field: value})
    raw = encoded(doc)
    rig.kept.put(raw)
    pub = replace(rig.pub, artifact_sha256=hashlib.sha256(raw).hexdigest())
    t = rig.target()
    with pytest.raises(ActionContractError, match='draft_text'):
        t.send(pub, raw, deadline())
    assert rig.api.calls == [] and t.readback(pub).state == 'unknown'
