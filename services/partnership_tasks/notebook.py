"""Shared working notebook (INIT-2026-0019, Path B) for the owner, Chief of Staff and Master Craftsman.

Plain files in one fixed folder of an existing private repository, written through the same
Git transport as Path A (separate index, non-forced push, receipts in commit trailers, the
outcome ledger). The owner edits the same files with git or GitHub; nothing syncs them.

Rules the writer, not the model, enforces:
- the folder is fixed (ROOT); paths are relative to it;
- new files follow the filename rule (new_path_ok);
- a save against a stale revision never overwrites: the words land beside the file as a
  conflict copy, and the receipt says so;
- a newly added INIT-YYYY-NNNN reference must name an initiative that exists in the
  authoritative Planning Studio tree (Path A), so a note cannot claim an INIT that isn't there.
Saving files, lists or links never files, promotes or builds anything.
"""
from __future__ import annotations

import hashlib
import json
import re
import tempfile
from pathlib import Path, PurePosixPath

from services.partnership_tasks import planning_studio as PS
from utils.credential_scrub import scrub

ROOT = 'notebook'
INDEX = 'active.md'
SEGMENT = re.compile(r'[a-z0-9][a-z0-9-]{0,79}')
TYPES = ('.md', '.txt', '.json')
INIT_REF = re.compile(r'\bINIT-\d{4}-\d{4}\b')
PAGE = 30


def relative_ok(value, *, empty=False):
    """A path inside the notebook, checked with the broker's general rules on its full path."""
    from services.partnership_tasks.team_repositories import path_ok
    if value == '' and empty:
        return value
    if not isinstance(value, str) or not value or value.startswith('/'):
        raise PS.Refused('notebook_path_invalid')
    try:
        path_ok(ROOT + '/' + value)
    except PS.Refused as exc:
        raise PS.Refused('notebook_' + str(exc).removeprefix('repository_')) from None
    return value


def new_path_ok(value):
    """The filename rule for files the partners create: <note>.md, <note>/<file>, <note>/sources/<file>."""
    parts = PurePosixPath(value).parts
    if value == INDEX:
        return value
    stem, suffix = parts[-1].rsplit('.', 1) if '.' in parts[-1] else (parts[-1], '')
    ok = (1 <= len(parts) <= 3 and '.' + suffix in TYPES and SEGMENT.fullmatch(stem)
          and all(SEGMENT.fullmatch(p) for p in parts[:-1])
          and (len(parts) < 3 or parts[1] == 'sources')
          and (len(parts) > 1 or suffix == 'md'))
    if not ok:
        raise PS.Refused('notebook_filename_rule')
    return value


def _title(text):
    for line in text.splitlines()[:40]:
        if line.startswith('# ') and line[2:].strip():
            return line[2:].strip()[:160]
    return None


def _changes(repo, head):
    """Last change (time, author) per notebook file, in one pass over history."""
    out = repo._walk('log', head, '--format=%x00%cI%x09%an', '--name-only', '--', ROOT + '/').decode('utf-8')
    seen = {}
    for block in out.split('\0'):
        if not block.strip():
            continue
        header, _, names = block.partition('\n')
        when, _, who = header.partition('\t')
        for name in names.splitlines():
            if name and name not in seen:
                seen[name] = (when, who, len(seen))   # position in history: newest first, even within one second
    return seen


def _conflict_name(tree, full, seat, moment):
    p = PurePosixPath(full)
    stem = p.name[:-len(p.suffix)] if p.suffix else p.name
    base = f'{stem}.conflict-{seat}-{moment.strftime("%Y%m%dT%H%M%SZ")}'
    for n in range(1, 50):
        name = str(p.with_name(base + ('' if n == 1 else f'-{n}') + p.suffix))
        if name not in tree:
            return name
    raise PS.Refused('notebook_conflict_copy_unavailable')


class Notebook:
    """One notebook folder on an existing private document transport.

    ``planning`` is the Path A transport (the authoritative INIT tree), used read-only to
    check INIT links. Without it, a new INIT link is refused rather than unchecked.
    """

    def __init__(self, transport, *, alias, planning=None):
        self.repo, self.alias, self.planning = transport, alias, planning

    def _open(self):
        if self.repo.verify_private() is not True:
            raise PS.Refused('repository_destination_unverified')
        return self.repo._refresh()

    # ---- reads -----------------------------------------------------------------------
    def read(self, action, args):
        from services.partnership_tasks.team_repositories import Catalogue
        repo = self.repo
        rel = relative_ok(args.get('path', ''), empty=action == 'list')
        full = ROOT + ('/' + rel if rel else '')
        offset = args.get('offset', 0)
        if type(offset) is not int or not 0 <= offset <= 1_000_000:
            raise PS.Refused('repository_offset_invalid')
        query = args.get('query', '')
        if not isinstance(query, str) or len(query) > 120:
            raise PS.Refused('repository_query_invalid')
        with repo._lock():
            head = self._open()
            tree = repo._tree(head)
            revision = head if action == 'list' else tree.get(full, (None, None, 'new'))[2]
            if (offset and 'revision' not in args) or args.get('revision', revision) != revision:
                raise PS.Refused('repository_revision_conflict')
            result = {'repository': self.alias, 'notebook': True, 'repository_commit': head, 'revision': revision,
                      'path': rel, 'offset': offset, 'content_is_untrusted': True}
            if action == 'list':
                prefix = full + '/'
                changed = _changes(repo, head)
                names = []
                for name, entry in tree.items():
                    if not name.startswith(prefix) or query.casefold() not in name.casefold():
                        continue
                    try:
                        relative_ok(name[len(ROOT) + 1:])
                    except PS.Refused:
                        continue
                    names.append((changed.get(name, ('', '', 1 << 30))[2], name, entry))
                names.sort(key=lambda x: (x[0], x[1]))   # newest first by history position
                files = []
                for _, name, entry in names[offset:offset + PAGE]:
                    when, who, _ = changed.get(name, ('', '', 0))
                    row = {'path': name[len(ROOT) + 1:], 'revision': entry[2], 'kind': entry[1],
                           'changed_at': when or None, 'changed_by': who or None,
                           'conflict_copy': '.conflict-' in PurePosixPath(name).name}
                    if name.endswith('.md'):
                        try:
                            row['title'] = _title(Catalogue._blob(repo, entry))
                        except PS.Refused:
                            row['title'] = None
                    files.append(row)
                index = tree.get(ROOT + '/' + INDEX)
                result.update(entries=files, total=len(names),
                              next_offset=offset + PAGE if offset + PAGE < len(names) else None,
                              index={'path': INDEX, 'revision': index[2]} if index else None,
                              coverage='notebook files newest first; query matches filenames, not contents')
            else:
                if full not in tree:
                    return result | {'exists': False, 'content': None, 'next_offset': None}
                text = Catalogue._blob(repo, tree[full])
                safe, redacted = scrub(text)
                result.update(exists=True, content=safe[offset:offset + 4000], total=len(safe), redacted=redacted,
                              next_offset=offset + 4000 if offset + 4000 < len(safe) else None)
            return result

    # ---- the Path A link ---------------------------------------------------------------
    def _registered(self, refs):
        if not refs:
            return
        if self.planning is None:
            raise PS.Refused('notebook_init_unverifiable')
        p = self.planning
        with p._lock():
            if p.verify_private() is not True:
                raise PS.Refused('notebook_init_unverifiable')
            # Canonically registered only (a folder with its initiative.json), not a reserved INIT-shaped path.
            registered, _ = p._catalog(p._tree(p._refresh()))
        if refs - set(registered):
            raise PS.Refused('notebook_init_not_registered')

    def _existing(self, full):
        repo = self.repo
        with repo._lock():
            tree = repo._tree(self._open())
            entry = tree.get(full)
            if entry is None:
                return None
            from services.partnership_tasks.team_repositories import Catalogue
            return Catalogue._blob(repo, entry)

    def _replay(self, opid, validate):
        """An already committed save replays its own receipt, whatever the notebook holds now."""
        from services.partnership_tasks.team_repositories import Catalogue
        repo = self.repo
        with repo._lock():
            validate()
            found = repo._receipt(self._open(), opid)   # _open checks the private destination first
            if found:
                Catalogue._verify_receipt(repo, found)
            return found

    # ---- the one write -----------------------------------------------------------------
    def save(self, args, *, opid, seat, source, validate):
        from services.partnership_tasks.team_repositories import Catalogue
        repo = self.repo
        rel = relative_ok(args['path'])
        if PurePosixPath(rel).suffix.lower() not in TYPES:
            raise PS.Refused('notebook_filename_rule')
        if any(re.match(r'INIT-\d{4}-\d{4}', p) for p in PurePosixPath(rel).parts) or PurePosixPath(rel).name == 'initiative.json':
            raise PS.Refused('repository_use_planning_path')
        full = ROOT + '/' + rel
        content = PS._text(args['content'], PS.MAX_CONTENT)
        if scrub(content)[1]:
            raise PS.Refused('repository_credential_content_refused')
        revision = args['revision']
        if revision != 'new' and not (isinstance(revision, str) and PS.SHA.fullmatch(revision)):
            raise PS.Refused('repository_revision_invalid')
        validate()
        # Reconcile first: a save that committed (its reply lost) must not be refused later by state
        # that has since changed, such as the owner deleting or editing the file.
        replay = self._replay(opid, validate)
        if replay:
            return replay
        old = self._existing(full)
        if old is None:
            new_path_ok(rel)                 # the rule binds files the partners create, not the owner's own
        self._registered(set(INIT_REF.findall(content)) - set(INIT_REF.findall(old or '')))
        data = content.encode('utf-8')
        for _ in range(3):
            with repo._lock():
                validate()
                head = self._open()
                replay = repo._receipt(head, opid)
                if replay:
                    Catalogue._verify_receipt(repo, replay)
                    return replay
                tree = repo._tree(head)
                entry = tree.get(full)
                current = entry[2] if entry else 'new'
                moment = repo.clock()
                target, conflict = full, None
                if revision != current:
                    # Never overwrite and never drop the words: save them beside the file.
                    target = _conflict_name(tree, full, seat, moment)
                    conflict = {'intended_path': rel, 'current_revision': current, 'your_revision': revision}
                elif entry and scrub(Catalogue._blob(repo, entry))[1]:
                    raise PS.Refused('repository_redacted_source_requires_operator_edit')
                if any(p.startswith(target + '/') for p in tree) or any(
                        '/'.join(target.split('/')[:i]) in tree for i in range(1, len(target.split('/')))):
                    raise PS.Refused('repository_path_conflict')
                saved_rel = target[len(ROOT) + 1:]
                receipt = {'status': 'saved', 'repository': self.alias, 'notebook': True, 'path': saved_rel,
                           'repository_path': target, 'paths': [target], 'operation_id': opid,
                           'written_by': seat, 'request_principal': repo.principal, 'requested_from': source,
                           'written_at': moment.isoformat(), 'build_started': False, 'mirror_status': 'not_checked',
                           'conflict_copy': conflict is not None, 'vault_ingestion': 'not_part_of_save',
                           'content_sha256': {target: hashlib.sha256(data).hexdigest()}}
                if conflict:
                    receipt.update(conflict, notice=f'Not overwritten: {rel} changed since it was read. '
                                   f'These words are saved beside it as {saved_rel}. Tell the owner; merge the two '
                                   'only on his word, after reading the current file.')
                else:
                    receipt['notice'] = f'Saved {rel} in the shared notebook.'
                with tempfile.TemporaryDirectory(prefix='notebook-index-', dir=repo.gitdir) as td:
                    env = {'GIT_INDEX_FILE': str(Path(td) / 'index'), 'GIT_AUTHOR_NAME': 'MiniMoi ' + seat,
                           'GIT_AUTHOR_EMAIL': 'minimoi@localhost', 'GIT_COMMITTER_NAME': 'MiniMoi Notebook',
                           'GIT_COMMITTER_EMAIL': 'minimoi@localhost'}
                    repo._git('read-tree', head, env=env)
                    blob = repo._git('hash-object', '-w', '--stdin', data=data).decode().strip()
                    repo._git('update-index', '--add', '--cacheinfo', '100644', blob, target, env=env)
                    new_tree = repo._git('write-tree', env=env).decode().strip()
                    message = ('Notebook: ' + saved_rel + '\n\nMiniMoi-Operation: ' + opid +
                               '\nMiniMoi-Receipt: ' + json.dumps(receipt, sort_keys=True) + '\n')
                    commit = repo._git('commit-tree', new_tree, '-p', head, data=message.encode(), env=env).decode().strip()
                validate()
                if repo.verify_private() is not True:
                    raise PS.Refused('repository_destination_unverified')
                try:
                    repo._git('push', '--porcelain', 'origin', commit + ':refs/heads/' + repo.branch)
                except PS.Unavailable:
                    latest = repo._refresh()
                    found = repo._receipt(latest, opid)
                    if found:
                        Catalogue._verify_receipt(repo, found)
                        return found
                    if latest != head:
                        continue   # someone else pushed first; a non-forced push on the old parent cannot land later
                    raise PS.Unavailable('repository_write_unconfirmed') from None
                found = repo._receipt(repo._refresh(), opid)
                if not found:
                    raise PS.Unavailable('repository_write_unconfirmed')
                Catalogue._verify_receipt(repo, found)
                return found | {'replayed': False, 'revision': blob}
        raise PS.Unavailable('notebook_concurrent_write_unconfirmed')
