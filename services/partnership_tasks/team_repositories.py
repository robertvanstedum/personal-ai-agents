"""Private core-team repository broker. No shell, deployment, or public write API.

Configuration, credentials and destinations are operator-owned. Models select aliases
and relative files; owner provenance is supplied by authenticated bound tools. Formal
INIT records keep their separate allocator. Git commit receipts preserve exact writes.
"""
from __future__ import annotations
import hashlib
import json
import re
import tempfile
from pathlib import Path, PurePosixPath
from services.partnership_tasks import planning_studio as PS
from utils.credential_scrub import scrub

ARGS = {'catalog': set(), 'list': {'repository', 'path', 'offset', 'revision', 'query'},
        'read': {'repository', 'path', 'offset', 'revision'},
        'save': {'repository', 'path', 'content', 'revision', 'source_event_id'},
        'receipt': {'repository', 'receipt_id'}}
REQUIRED = {'catalog': set(), 'list': {'repository'}, 'read': {'repository', 'path'},
            'save': ARGS['save'], 'receipt': {'repository'}}


def path_ok(value, *, empty=False):
    if value == '' and empty:
        return value
    if (not isinstance(value, str) or len(value.encode('utf-8')) > 512 or not value or '\\' in value
            or any(ord(c) < 32 for c in value)):
        raise PS.Refused('repository_path_invalid')
    p = PurePosixPath(value)
    if p.is_absolute() or str(p) != value or any(x in ('.', '..') for x in p.parts):
        raise PS.Refused('repository_path_invalid')
    # Technical credentials only. No career, personal-topic, or industry exclusions.
    if any(x.lower().startswith('.env') or x.lower() in ('.git', '.ssh', '.aws', '.gnupg', 'secrets', 'credentials', 'node_modules', 'venv', 'scorers-only') for x in p.parts):
        raise PS.Refused('repository_credential_path_refused')
    if p.suffix.lower() in ('.pem', '.key', '.p12', '.pfx'):
        raise PS.Refused('repository_credential_path_refused')
    return value


class Catalogue:
    def __init__(self, entries, *, principal, environment):
        self.entries, self.principal, self.environment = entries, principal, environment
        for alias, e in entries.items():
            if not re.fullmatch('[a-z][a-z0-9-]{0,63}', alias):
                raise ValueError('invalid repository alias')
            if e['write_mode'] not in ('documents', 'planning', 'build', 'notebook'):
                raise ValueError('invalid repository mode')
            if not e['private'] and e['write_mode'] != 'build':
                raise ValueError('public repository writes prohibited')
            if e['transport'].principal != principal or e['transport'].environment != environment:
                raise ValueError('repository owner or environment mismatch')
        # The shared working notebook (INIT-2026-0019): a fixed folder on a private document transport.
        # Its INIT links are checked read-only against the formal planning repository, when one is configured.
        from services.partnership_tasks.notebook import Notebook
        planning = next((e['transport'] for e in entries.values() if e['write_mode'] == 'planning'), None)
        self.notebooks = {alias: Notebook(e['transport'], alias=alias, planning=planning)
                          for alias, e in entries.items() if e['write_mode'] == 'notebook'}

    def catalog(self):
        # No network calls: configured does not mean a successful live connection.
        return {'repositories': [{k: e[k] for k in ('repository', 'purpose', 'private', 'write_mode')} |
                                {'alias': alias, 'connection': 'configured_not_probed',
                                 'branch': e['transport'].branch} for alias, e in self.entries.items()],
                'message': 'Read/list verifies each connection live. Documents save here; formal INIT uses planning tools. Build mode is read-only here: this connection does not provide a builder or code publication route. '
                           'Notebook mode is the shared working notebook: paths are relative to its folder, list is newest first, and a save against a changed file is kept as a conflict copy, never an overwrite.'}

    def entry(self, alias):
        if not isinstance(alias, str) or alias not in self.entries:
            raise PS.Refused('repository_unknown')
        return self.entries[alias]

    @staticmethod
    def _open(repo):
        if repo.verify_private() is not True:
            raise PS.Refused('repository_destination_unverified')
        return repo._refresh()

    @staticmethod
    def _blob(repo, entry):
        # Check size before loading a large binary into memory.
        if entry[0] not in ('100644', '100755') or entry[1] != 'blob':
            raise PS.Refused('repository_not_regular_file')
        if int(repo._git('cat-file', '-s', entry[2])) > 512_000:
            raise PS.Refused('repository_file_too_large')
        try:
            text = repo._blob(entry).decode('utf-8')
        except UnicodeError:
            raise PS.Refused('repository_binary_unsupported') from None
        if '\x00' in text:
            raise PS.Refused('repository_binary_unsupported')
        return text

    def read(self, action, args):
        e = self.entry(args['repository']); repo = e['transport']
        if e['write_mode'] == 'notebook':
            return self.notebooks[args['repository']].read(action, args)
        path = path_ok(args.get('path', ''), empty=action == 'list')
        offset = args.get('offset', 0)
        if type(offset) is not int or not 0 <= offset <= 1_000_000:
            raise PS.Refused('repository_offset_invalid')
        query = args.get('query', '')
        if not isinstance(query, str) or len(query) > 120:
            raise PS.Refused('repository_query_invalid')
        with repo._lock():
            head = self._open(repo); tree = repo._tree(head)
            revision = head if action == 'list' else tree.get(path, (None, None, 'new'))[2]
            if (offset and 'revision' not in args) or args.get('revision', revision) != revision:
                raise PS.Refused('repository_revision_conflict')
            result = {'repository': args['repository'], 'repository_commit': head, 'revision': revision,
                      'path': path, 'offset': offset, 'content_is_untrusted': True}
            if action == 'list':
                prefix = path + '/' if path else ''
                files = []
                for name, entry in sorted(tree.items()):
                    if not name.startswith(prefix) or query.casefold() not in name.casefold():
                        continue
                    try: path_ok(name)
                    except PS.Refused: continue
                    files.append({'path': name, 'revision': entry[2], 'kind': entry[1]})
                result.update(entries=files[offset:offset+30], total=len(files),
                              next_offset=offset+30 if offset+30 < len(files) else None,
                              coverage='recursive tracked filenames; query matches filenames, not contents; credential paths omitted')
            else:
                if path not in tree:
                    return result | {'exists': False, 'content': None, 'next_offset': None}
                text = self._blob(repo, tree[path])
                safe, redacted = scrub(text)
                result.update(exists=True, content=safe[offset:offset+4000], total=len(safe),
                              redacted=redacted, next_offset=offset+4000 if offset+4000 < len(safe) else None)
            return result

    def receipt(self, args):
        e = self.entry(args['repository'])
        repo = e['transport']
        if 'receipt_id' in args:
            return repo.receipt(args['receipt_id'])
        with repo._lock():
            self._open(repo)
            rows = repo._outcomes()
            recent = sorted(rows.items(), key=lambda item:item[1].get('sequence',0), reverse=True)[:20]
            return {'repository':args['repository'], 'attempts':[{'operation_id':key, **row} for key,row in recent],
                    'message':'Recent dispatch attempts, not completion proof. Read each exact receipt. An empty list is not permission to repeat an uncertain save.'}

    def save(self, args, *, opid, seat, source, validate):
        e = self.entry(args['repository']); repo = e['transport']
        if e['private'] and e['write_mode'] == 'notebook':
            return self.notebooks[args['repository']].save(args, opid=opid, seat=seat, source=source, validate=validate)
        if not e['private'] or e['write_mode'] != 'documents':
            raise PS.Refused('repository_use_planning_or_build_path')
        path = path_ok(args['path'])
        if PurePosixPath(path).suffix.lower() not in ('.md', '.txt', '.json'):
            raise PS.Refused('repository_document_type_required')
        # Even exploratory/private repositories cannot silently impersonate official INIT records.
        if any(re.match(r'INIT-\d{4}-\d{4}', p) for p in PurePosixPath(path).parts) or PurePosixPath(path).name == 'initiative.json':
            raise PS.Refused('repository_use_planning_path')
        content = PS._text(args['content'], PS.MAX_CONTENT)
        if scrub(content)[1]:
            raise PS.Refused('repository_credential_content_refused')
        if args['revision'] != 'new' and not (isinstance(args['revision'], str) and PS.SHA.fullmatch(args['revision'])):
            raise PS.Refused('repository_revision_invalid')
        with repo._lock():
            validate(); head = self._open(repo)
            old = repo._receipt(head, opid)
            if old:
                self._verify_receipt(repo, old)
                return old
            tree = repo._tree(head); entry = tree.get(path)
            if args['revision'] != (entry[2] if entry else 'new'):
                raise PS.Refused('repository_revision_conflict')
            if entry and scrub(self._blob(repo, entry))[1]:
                raise PS.Refused('repository_redacted_source_requires_operator_edit')
            if any(p.startswith(path+'/') for p in tree) or any('/'.join(path.split('/')[:i]) in tree for i in range(1,len(path.split('/')))):
                raise PS.Refused('repository_path_conflict')
            data = content.encode('utf-8')
            receipt = {'status': 'saved', 'repository': args['repository'], 'path': path, 'paths': [path],
                       'operation_id': opid, 'written_by': seat, 'request_principal': repo.principal,
                       'requested_from': source, 'written_at': repo.clock().isoformat(),
                       'build_started': False, 'mirror_status': 'not_checked',
                       'content_sha256': {path: hashlib.sha256(data).hexdigest()}}
            # Same separate-index Git transaction as Path A; no worktree/index mutation.
            with tempfile.TemporaryDirectory(prefix='team-index-', dir=repo.gitdir) as td:
                env = {'GIT_INDEX_FILE': str(Path(td)/'index'), 'GIT_AUTHOR_NAME': 'MiniMoi '+seat,
                       'GIT_AUTHOR_EMAIL': 'minimoi@localhost', 'GIT_COMMITTER_NAME': 'MiniMoi Team',
                       'GIT_COMMITTER_EMAIL': 'minimoi@localhost'}
                repo._git('read-tree', head, env=env)
                blob = repo._git('hash-object','-w','--stdin',data=data).decode().strip()
                repo._git('update-index','--add','--cacheinfo','100644',blob,path,env=env)
                new_tree = repo._git('write-tree',env=env).decode().strip()
                message = 'Private working document\n\nMiniMoi-Operation: '+opid+'\nMiniMoi-Receipt: '+json.dumps(receipt,sort_keys=True)+'\n'
                commit = repo._git('commit-tree',new_tree,'-p',head,data=message.encode(),env=env).decode().strip()
            validate()
            if repo.verify_private() is not True:
                raise PS.Refused('repository_destination_unverified')
            try:
                repo._git('push','--porcelain','origin',commit+':refs/heads/'+repo.branch)
            except PS.Unavailable:
                latest = repo._refresh(); found = repo._receipt(latest,opid)
                if found:
                    self._verify_receipt(repo,found)
                    return found
                if latest != head:
                    raise PS.Refused('repository_revision_conflict')
                raise PS.Unavailable('repository_write_unconfirmed') from None
            latest = repo._refresh(); found = repo._receipt(latest,opid)
            if not found: raise PS.Unavailable('repository_write_unconfirmed')
            self._verify_receipt(repo,found)
            return found | {'replayed': False, 'revision': blob}

    @staticmethod
    def _verify_receipt(repo, receipt):
        tree = repo._tree(receipt['repository_commit'])
        for path, expected in receipt['content_sha256'].items():
            if path not in tree or hashlib.sha256(repo._blob(tree[path])).hexdigest() != expected:
                raise PS.Unavailable('repository_readback_failed')


def execute(svc, token, catalog, payload):
    if not isinstance(payload, dict) or set(payload) != {'operation','scope','arguments'}:
        raise PS.Refused('repository_arguments_invalid')
    action, scope, args = payload['operation'],payload['scope'],payload['arguments']
    if not isinstance(action,str) or action not in ARGS or not isinstance(args,dict) or set(args)-ARGS[action] or REQUIRED[action]-set(args):
        raise PS.Refused('repository_arguments_invalid')
    def bound():
        b = svc.bindings.resolve(token,svc._clock())
        if (b is None or b.origin != 'agent' or b.seat not in ('cos','mc') or b.principal != catalog.principal
                or b.environment != catalog.environment or b.environment != svc.environment
                or not isinstance(scope,str) or scope not in b.read_scopes
                or ('write' if action == 'save' else 'read') not in b.team_repositories
                or action == 'save' and scope not in b.scopes):
            raise PermissionError('repository_scope_unavailable')
        return b
    b = bound()
    if action != 'save':
        result = catalog.catalog() if action == 'catalog' else catalog.receipt(args) if action == 'receipt' else catalog.read(action,args)
        if bound() != b: raise PermissionError('repository_binding_changed')
        return result
    sid = args['source_event_id']
    if not isinstance(sid,str): raise PS.Refused('repository_owner_source_required')
    source = svc.get('source_event',sid,token)
    stores = {'cos':{'cos-history','cos-meeting-owner'},'mc':{'mc-floor'}}
    if not source or source.get('producer') != 'platform' or source.get('data_scope') != scope or source.get('source',{}).get('store') not in stores[b.seat]:
        raise PermissionError('repository_owner_source_required')
    def validate():
        if bound() != b or svc.get('source_event',sid,token) != source:
            raise PermissionError('repository_source_changed')
    outgoing = {k:v for k,v in args.items() if k != 'source_event_id'}
    opid = PS.operation_id(b.environment,b.seat,sid,'repository_save',outgoing)
    repo = catalog.entry(outgoing['repository'])['transport']
    validate()
    repo._outcome(opid, 'pending')
    try:
        result = catalog.save(outgoing,opid=opid,seat=b.seat,source={'source_event_id':sid,**source['source']},validate=validate)
    except (PS.Refused, PermissionError):
        repo._outcome(opid, 'refused')
        raise
    except (PS.Unavailable, OSError, UnicodeError) as exc:
        repo._outcome(opid, 'unknown')
        exc.operation_id = opid
        raise
    repo._outcome(opid, 'saved')
    return result


def from_config(path, environment):
    if not path: return None
    cfg = json.loads(Path(path).read_text())
    if set(cfg) != {'principal','environment','repositories'} or cfg['environment'] != environment:
        raise ValueError('invalid team repository configuration')
    entries = {}
    for e in cfg['repositories']:
        if set(e) != {'alias','repository','purpose','private','write_mode','checkout','branch','token_file'} or type(e['private']) is not bool or e['alias'] in entries:
            raise ValueError('invalid repository entry')
        settings = {k:e[k] for k in ('checkout','repository','branch','token_file')} | {'principal':cfg['principal'],'environment':environment}
        entries[e['alias']] = e | {'transport':PS.from_settings(settings,environment,expected_private=e['private'])}
    return Catalogue(entries,principal=cfg['principal'],environment=environment)
