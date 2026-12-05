"""GitHub draft pull request: a separate, separately approved effect.

Requires the exact verified Git delta publication (its own operation, grant and
receipt) and opens ONE draft pull request from that publication's branch
`publisher/<git_operation_id>` into one configured base branch. One API call,
no retry. The reply is never proof: readback lists pull requests for that exact
head and matches only when exactly one exists in this repository with the
exact base, head commit, title, body (carrying the effect marker) and draft
state; anything else is unknown.

The token is read at use from a root-only file and sent only as an HTTP
Authorization header to api.github.com over verified TLS. Redirects are never
followed; errors carry fixed codes only.
"""
from datetime import datetime, timezone
import http.client
import json
import re
import ssl
import time
from urllib.parse import quote, urlencode
from uuid import uuid4

from .contracts import Readback, require, verify_bytes
from .local_draft import DraftDependency
from .retained import encoded

NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,99}')
BRANCH = re.compile(r'[A-Za-z0-9][A-Za-z0-9_./-]{0,199}')
LOGIN = re.compile(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})(?:\[bot\])?')
TEXT_CONTROL = re.compile(r'[\x00-\x08\x0b-\x1f\x7f\r]')


def base_branch_ok(name):
    """A plain branch name GitHub stores unchanged (git check-ref-format rules)."""
    parts = name.split('/') if type(name) is str else ['']
    return (BRANCH.fullmatch(name or '') is not None and not name.startswith(('refs/', 'publisher/'))
            and '..' not in name and '@{' not in name and not name.endswith('.')
            and all(part and not part.startswith('.') and not part.endswith('.lock') for part in parts))
MAX_RESPONSE = 1024 * 1024
MARKER_FORMAT = 'minimoi.github-draft/1'


class GitHubApi:
    """Minimal REST client for exactly one repository on api.github.com."""
    HOST = 'api.github.com'

    def __init__(self, owner, repo, credential):
        require(NAME.fullmatch(owner) is not None and NAME.fullmatch(repo) is not None and credential is not None,
                'github_configuration')
        self.owner, self.repo, self.credential = owner, repo, credential

    def request(self, method, path, *, query=None, body=None, end):
        require(method in ('GET', 'POST') and path in ('pulls',), 'github_request')
        remaining = end - time.monotonic()
        require(remaining > 0, 'github_timeout')
        url = f'/repos/{quote(self.owner)}/{quote(self.repo)}/{path}' + ('?' + urlencode(query) if query else '')
        data = None if body is None else json.dumps(body, separators=(',', ':')).encode()
        headers = {'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28',
                   'User-Agent': 'minimoi-publisher', 'Authorization': 'Bearer ' + self.credential.token().decode()}
        if data is not None:
            headers['Content-Type'] = 'application/json'
        connection = http.client.HTTPSConnection(self.HOST, 443, timeout=min(30, remaining),
                                                 context=ssl.create_default_context())
        failed = False
        try:
            connection.request(method, url, body=data, headers=headers)
            response = connection.getresponse()
            raw = response.read(MAX_RESPONSE + 1)
            status = response.status
        except (OSError, http.client.HTTPException):
            failed = True  # raised below, outside the handler: no chained error text
        finally:
            connection.close()
            headers.clear()
        if failed:
            raise TimeoutError('github_transport')
        require(len(raw) <= MAX_RESPONSE, 'github_response_limit')
        try:
            return status, json.loads(raw) if raw else None
        except ValueError:
            return status, None


class GitHubDraftTarget(DraftDependency):
    def __init__(self, *, target_id, owner, repo, base_branch, author_login, repository, git_target, connect,
                 observations, api):
        require(base_branch_ok(base_branch) and LOGIN.fullmatch(author_login or '') is not None, 'github_configuration')
        require(type(api) is not type(None) and (api.owner, api.repo) == (owner, repo), 'github_configuration')
        self.target_id, self.owner, self.repo, self.base_branch = target_id, owner, repo, base_branch
        # The account the publisher token acts as: a PR anyone else opened is never ours.
        self.author_login = author_login
        self.repository, self.git, self.connect, self.observations, self.api = (
            repository, git_target, connect, observations, api)

    def _expected(self, pub, doc, source):
        """The exact pull request this approval allows, marker included.

        Refuses text GitHub would store differently (trimmed title, CR, control
        characters): the effect would happen but could never read back.
        """
        title, text = doc['title'], doc['body']
        require(title == title.strip() and '\n' not in title and '\t' not in title
                and not TEXT_CONTROL.search(title) and not TEXT_CONTROL.search(text)
                and text == text.rstrip() and '<!--' not in text, 'draft_text')
        marker = encoded(dict(schema=MARKER_FORMAT, operation_id=pub.operation_id,
                              request_sha256=pub.request.arguments_sha256, git_operation_id=doc['git_operation_id'],
                              git_request_sha256=doc['git_request_sha256'], result_commit=source.result_revision))
        body = doc['body'] + ('\n\n' if doc['body'] else '') + '<!-- ' + marker.decode() + ' -->'
        return dict(title=doc['title'], body=body, head='publisher/' + doc['git_operation_id'],
                    base=self.base_branch, draft=True, maintainer_can_modify=False), source.result_revision

    def _pulls(self, head, end):
        status, rows = self.api.request('GET', 'pulls', query={'head': f'{self.owner}:{head}', 'state': 'all',
                                                               'per_page': '100'}, end=end)
        require(status == 200 and type(rows) is list and len(rows) < 100, 'github_list')
        # Every row for this head name, whatever repository it claims (pre-check
        # blocks on any of them); readback then demands exactly one, ours.
        return [row for row in rows if type(row) is dict and type(row.get('head')) is dict
                and row['head'].get('ref') == head]

    def _ours(self, row):
        # GitHub returns canonical case; the configured remote may differ in case.
        repo = (row['head'].get('repo') or {}).get('full_name')
        user = (row.get('user') or {}).get('login')
        return (type(repo) is str and repo.casefold() == f'{self.owner}/{self.repo}'.casefold()
                and type(user) is str and user.casefold() == self.author_login.casefold())

    def send(self, pub, artifact, deadline):
        verify_bytes(pub, artifact)
        doc, source = self._dependency(pub, artifact)
        expected, _ = self._expected(pub, doc, source)
        end = time.monotonic() + min(60, max(0, (deadline - datetime.now(timezone.utc)).total_seconds()))
        require(self._pulls(expected['head'], end) == [], 'github_draft_exists')
        require(datetime.now(timezone.utc) < deadline, 'draft_deadline')
        # ONE create; GitHub itself refuses a second open PR for the same head/base.
        self.api.request('POST', 'pulls', body=expected, end=end)

    def readback(self, pub):
        if pub.target != self.target_id or pub.target_version != 'absent' or pub.draft is not True:
            return Readback('unknown')
        try:
            artifact = self.observations.get(pub.artifact_sha256)
            verify_bytes(pub, artifact)
            doc, source = self._dependency(pub, artifact)
            expected, result = self._expected(pub, doc, source)
            rows = self._pulls(expected['head'], time.monotonic() + 30)
        except Exception:
            return Readback('unknown')
        # A closed draft still matches: the approved effect happened. The
        # prerequisite push must still read back too (_dependency).
        if len(rows) != 1 or not self._ours(rows[0]):
            return Readback('unknown')
        row = rows[0]
        if not (row.get('draft') is True and row.get('title') == expected['title']
                and row.get('body') == expected['body'] and type(row.get('base')) is dict
                and row['base'].get('ref') == self.base_branch and row['head'].get('sha') == result
                and type(row.get('number')) is int and type(row.get('node_id')) is str):
            return Readback('unknown')
        ref = str(uuid4())
        self.observations.bind(pub.scope[:2], 'readback', ref, encoded({
            'target': pub.target, 'request': pub.request.arguments_sha256, 'operation_id': pub.operation_id,
            'repository': f'{self.owner}/{self.repo}', 'number': row['number'], 'node_id': row['node_id'],
            'head': expected['head'], 'head_sha': result, 'base': self.base_branch}))
        return Readback('matched', pub.request.arguments_sha256, ref)
