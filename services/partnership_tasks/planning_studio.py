"""Owner-requested formal INIT writes to the existing private Planning Studio Git repository.

This is not the PI store and never writes the refreshable agent mirror. A configured
Git checkout supplies credentials/remote configuration; a separate index builds commits
without changing its worktree or ordinary index. Only a confirmed remote write is saved.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tempfile
import time
from contextlib import contextmanager
from datetime import datetime, timezone

from core.canonical_json import digest
from core.shared_files.readable_text import Unreadable, html_note, html_text, parts

ID = re.compile(r"INIT-(\d{4})-(\d{4})\Z")
PREFIX = re.compile(r"initiatives/(INIT-(\d{4})-(\d{4}))(?:-|/)")
SHA = re.compile(r"[0-9a-f]{40}\Z")
MAX_CONTENT = 120_000
MAX_BLOB = 512_000
# What a read opens (issue 1062). A write stays narrower: _document(), Markdown only.
TOP_DOCUMENTS = ('README.md', 'NOW.md', 'PLAN.md')
READ_FOLDERS = ('documents', 'handoffs')
HTML = frozenset({'.html', '.htm'})
MAX_HTML = 4_000_000            # a page is mostly its pictures, which are left out before anything is sent
LIST_ROWS, LIST_BYTES = 100, 30_000
MAX_METADATA = 8_000
COORDINATION_ID = 'INIT-2026-0024'
COORDINATION_READS = frozenset({
    '00_START_HERE.md',
    '20_FOUNDATIONAL_ARCHITECTURE_SPEC_v1.0_2026-12-03.md',
    '43_COORDINATION_REVIEW_v0.4_2026-12-13/01_DESIGN.md',
    '43_COORDINATION_REVIEW_v0.4_2026-12-13/17_LAYER_DECISION.md',
    '44_MINIMOI_1.3_ARCHITECTURE_AGENT_COORDINATION_AND_CONTINUITY.md',
    '49_MC_HANDOFFS_OF_SAVED_WORK_CANDIDATE_5.md',
    '46_MINIMOI_1.3_CONSOLIDATED_STAGING_BUILD_PLAN_v0.1_2026-12-15.md',
})
# Initiative metadata only: these record Robert's decisions, never runtime grants.
METADATA_FIELDS = {'title': 160, 'status': 80, 'roadmap_authority': 80,
                   'implementation_authority': 80, 'next_gate': 240,
                   'steward': 80, 'decision_owner': 160, 'release_target': 80}



class Refused(ValueError):
    pass


class Unavailable(RuntimeError):
    pass


class HistoryIncomplete(Unavailable):
    """Git could not read a commit that the copy's own history names (issue 1061)."""


GIT_S = 45                      # any ordinary Git call
REPAIR_S = 300                  # the one fetch that brings the whole history again; the host's health runner waits longer
REPAIR_EVERY_S = 6 * 3600       # at most one repair in this time, whatever its result
REPAIR_FILE = 'minimoi-history-repair.json'
# Git's own words for a commit that is not in the copy (LC_ALL=C). A refused login or a lost connection says none of these.
MISSING_COMMIT = re.compile(rb'^(?:error|fatal): (?:could not read|could not parse commit|failed to traverse parents of commit)'
                            rb' [0-9a-f]{40}\b', re.I | re.M)


def _text(value, limit):
    if not isinstance(value, str) or not value.strip() or len(value.encode('utf-8')) > limit or '\x00' in value:
        raise Refused('planning_text_invalid')
    return value


def _path(value):
    if not isinstance(value, str) or len(value) > 180 or '\\' in value:
        raise Refused('planning_document_invalid')
    p = PurePosixPath(value)
    if str(p) != value or p.is_absolute() or any(x in ('.', '..') for x in p.parts):
        raise Refused('planning_document_invalid')
    if any(not re.fullmatch(r'[A-Za-z0-9_. -]+', x) for x in p.parts):
        raise Refused('planning_document_invalid')
    return p


def _document(value):
    """A document that may be written."""
    p = _path(value)
    if value not in TOP_DOCUMENTS and not (len(p.parts) >= 2 and p.parts[0] == 'documents' and p.suffix == '.md'):
        raise Refused('planning_document_invalid')
    return value


def _read_document(iid, value):
    """A document that may be read. Only the coordination initiative exposes its selected design records."""
    if value in TOP_DOCUMENTS or iid == COORDINATION_ID and isinstance(value, str) and value in COORDINATION_READS:
        return value
    p = _path(value)
    if len(p.parts) < 2 or p.parts[0] not in READ_FOLDERS:
        raise Refused('planning_document_invalid')
    if p.suffix.lower() != '.md' and p.suffix.lower() not in HTML:
        raise Refused('planning_document_type_unsupported')
    return value


def _metadata(meta, part):
    """The initiative's own record as a reply carries it: whole with part 1, a stub with later parts, never unbounded."""
    if part == 1 and len(json.dumps(meta, ensure_ascii=False).encode()) <= MAX_METADATA:
        return meta
    keys = ('initiative_id', *METADATA_FIELDS) if part == 1 else ('title', 'status', 'source')
    return {k: meta[k][:240] if isinstance(meta[k], str) else None for k in keys if k in meta}


def _reply(data, text, part, about=''):
    """One part of a document's text, and in plain words which part it is, what it is and how to get the next."""
    pieces = parts(text)
    if part > len(pieces):
        raise Refused('planning_part_not_found')
    note = [about] if about else []
    if len(pieces) > 1:
        note.append(f'This is part {part} of {len(pieces)}, not the whole document. ' + (
            f'Send the same call with part {part + 1} for the next.' if part < len(pieces) else 'This is the last part.')
            + ' If revision is not the same in every part, the document changed: start again at part 1. Never save this '
              'document from only some of its parts.')
    return {**data, 'metadata': _metadata(data['metadata'], part), 'exists': True, 'part': part, 'parts': len(pieces),
            'next_part': part + 1 if part < len(pieces) else None, 'characters': len(text),
            **({'note': ' '.join(note)} if note else {}), 'content': pieces[part - 1]}


class Repository:
    """One administrator-bound owner/environment and existing PRIVATE remote repository.

    verify_private must positively check the configured destination; never supplied by
    an agent. False/unknown disables writes. No provisioning/credential work occurs here.
    """
    def __init__(self, checkout, *, principal, environment, verify_private, branch='main', clock=None):
        self.checkout = Path(checkout).resolve()
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_/-]{0,100}', branch) or '..' in branch:
            raise ValueError('invalid branch')
        self.principal, self.environment, self.branch = principal, environment, branch
        self.verify_private = verify_private
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self._may_repair = False            # only reconcile(), the health run, turns this on
        self.gitdir = Path(self._git('rev-parse', '--absolute-git-dir').decode().strip())
        self.ref = 'refs/remotes/origin/' + branch
        self._guard_checkout()

    GUARD = ('#!/bin/sh\n# minimoi-writer-guard\n'
             '# This checkout is written only through Git plumbing (a separate index, commit-tree, an explicit push).\n'
             '# Its work tree and ordinary index are deliberately empty and HEAD is stale, so "git status" shows every\n'
             '# file as deleted. A plain "git commit" here would record those deletions. Edit a normal clone instead.\n'
             'echo "Refused: MiniMoi writer checkout. Every file shows as deleted on purpose; commit from a normal clone." >&2\n'
             'exit 1\n')

    def _guard_checkout(self):
        """Refuse ordinary commits in the writer's checkout; commit-tree (the writer's path) runs no hooks."""
        hook = self.gitdir / 'hooks' / 'pre-commit'
        try:
            if hook.exists() and 'minimoi-writer-guard' not in hook.read_text(errors='replace'):
                return          # an operator's own hook stays theirs
            if not hook.exists() or hook.read_text() != self.GUARD:
                hook.parent.mkdir(exist_ok=True)
                hook.write_text(self.GUARD)
            hook.chmod(0o755)
        except OSError:
            pass                # a read-only gitdir must not stop the writer; the guard is a courtesy

    def _git(self, *args, data=None, env=None, timeout=GIT_S):
        """Every Git call goes through here, so a subclass that adds the credential adds it to all of them, including
        the fetch Git starts by itself for a file (blob) that this partial copy does not hold yet."""
        e = dict(os.environ)
        for k in list(e):
            if k.startswith('GIT_TRACE') or k in ('GIT_CURL_VERBOSE', 'GIT_INDEX_FILE', 'GIT_DIR', 'GIT_WORK_TREE'):
                e.pop(k)
        e.update(GIT_TERMINAL_PROMPT='0', GIT_ASKPASS='/bin/false', LC_ALL='C')
        e.update(env or {})
        try:
            r = subprocess.run(['git', '-C', str(self.checkout), *args], input=data, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, timeout=timeout, env=e)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Unavailable('planning_repository_unavailable') from exc
        if r.returncode:
            if MISSING_COMMIT.search(r.stderr):
                raise HistoryIncomplete('planning_history_incomplete')
            raise Unavailable('planning_git_failed')  # never forward URLs, credentials or remote stderr
        return r.stdout

    @contextmanager
    def _lock(self):
        with open(self.gitdir / 'minimoi-initiative.lock', 'a') as f:
            while True:
                try:
                    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    # A repair can take minutes and the task service answers one request at a time: say so, do not wait.
                    if self._repair_running():
                        raise Unavailable('planning_history_repairing') from None
                    time.sleep(0.05)
            yield

    def _repair_note(self):
        """(state, age in seconds) of the last repair, or (None, None)."""
        try:
            note = json.loads((self.gitdir / REPAIR_FILE).read_text())
            age = (self.clock() - datetime.fromisoformat(note['at'])).total_seconds()
        except (OSError, ValueError, TypeError, KeyError):
            return None, None
        return (note.get('state'), age) if age >= 0 else (None, None)

    def _repair_running(self):
        state, age = self._repair_note()
        return state == 'running' and age < REPAIR_S + 60

    def _note_repair(self, state):
        from core.jobs.status import write_json_atomic
        write_json_atomic(self.gitdir, REPAIR_FILE, {'state': state, 'at': self.clock().isoformat()})

    def _walk(self, *args):
        """A Git call that follows history. When a commit is missing, the health run brings the history again, once, and
        repeats the call. Other callers get the error at once: they are inside a request that cannot wait minutes, and
        the next health run, at most five minutes later, makes the repair. The caller holds the lock."""
        try:
            return self._git(*args)
        except HistoryIncomplete:
            if not self._may_repair:
                raise
            self._repair()
        try:
            return self._git(*args)
        except HistoryIncomplete:
            self._note_repair('failed')
            raise Unavailable('planning_history_repair_failed') from None

    def _repair(self):
        """Fetch the branch's whole history again, without file contents. Never touches the outcomes ledger or the remote."""
        state, age = self._repair_note()
        if state is not None and age < REPAIR_EVERY_S:
            raise Unavailable('planning_history_repair_failed')     # this process holds the lock, so 'running' was cut off
        self._note_repair('running')
        # The mark of where the copy was cut is set aside, not lifted with --unshallow: with it, a server may again leave
        # out history it believes the copy holds. Without it, and with --refetch, the server is told of nothing held and
        # sends every commit.
        cut, aside = self.gitdir / 'shallow', self.gitdir / 'shallow.minimoi-aside'
        try:
            if cut.exists():
                os.replace(cut, aside)
            # No automatic maintenance here: after --refetch it would repack everything inside this call's time.
            self._git('fetch', '--quiet', '--no-tags', '--no-auto-maintenance', '--refetch', '--filter=blob:none',
                      'origin', '+refs/heads/' + self.branch + ':' + self.ref, timeout=REPAIR_S)
        except (Unavailable, OSError):
            if aside.exists():
                os.replace(aside, cut)
            self._note_repair('failed')
            raise Unavailable('planning_history_repair_failed') from None
        aside.unlink(missing_ok=True)
        self._note_repair('ok')

    def _refresh(self):
        # Keep automatic maintenance attached so the fetch waits for its children.
        # The fetch reads history too: it compares the old tip with the new one.
        self._walk('-c', 'gc.autoDetach=false', '-c', 'maintenance.autoDetach=false',
                   'fetch', '--quiet', '--no-tags', 'origin', '+refs/heads/' + self.branch + ':' + self.ref)
        head = self._git('rev-parse', self.ref).decode().strip()
        if not SHA.fullmatch(head):
            raise Unavailable('planning_head_invalid')
        return head

    def _tree(self, head):
        out = {}
        for entry in self._git('ls-tree', '-rz', head).split(b'\0'):
            if not entry:
                continue
            attrs, name = entry.split(b'\t', 1)
            mode, kind, sha = attrs.decode().split()
            out[name.decode('utf-8')] = (mode, kind, sha)
        return out

    def _blob(self, entry, limit=MAX_BLOB):
        if entry[0] not in ('100644', '100755') or entry[1] != 'blob':
            raise Refused('planning_not_regular_file')
        data = self._git('cat-file', 'blob', entry[2])
        if len(data) > limit:
            raise Refused('planning_file_too_large')
        return data

    def _catalog(self, tree):
        found, reserved = {}, set()
        for path, entry in tree.items():
            m = PREFIX.match(path)
            if m:
                reserved.add(m[1])
            if not re.fullmatch(r'initiatives/[^/]+/initiative\.json', path):
                continue
            try:
                meta = json.loads(self._blob(entry))
            except (UnicodeError, ValueError) as exc:
                raise Refused('planning_metadata_invalid') from exc
            iid = meta.get('initiative_id') if isinstance(meta, dict) else None
            if not isinstance(iid, str) or not ID.fullmatch(iid):
                raise Refused('planning_metadata_invalid')
            reserved.add(iid)
            if iid in found:
                raise Refused('planning_duplicate_canonical_id')
            found[iid] = (path.rsplit('/', 1)[0], meta)
        return found, reserved

    @staticmethod
    def _revision(tree, folder, document):
        return digest([tree[folder + '/initiative.json'][2], tree.get(folder + '/' + document)])

    def _read(self, head, tree, iid, document):
        catalog, _ = self._catalog(tree)
        if iid not in catalog:
            raise Refused('planning_initiative_not_found')
        folder, meta = catalog[iid]
        entry = tree.get(folder + '/' + document)
        text = None if entry is None else self._blob(entry).decode('utf-8')
        return {'initiative_id': iid, 'metadata': meta, 'document': document, 'content': text,
                'revision': self._revision(tree, folder, document), 'repository_commit': head}

    def _read_part(self, head, tree, iid, document, part):
        """_read() for a reader: a page as its text, any document in parts, and a missing one said to be missing."""
        catalog, _ = self._catalog(tree)
        if iid not in catalog:
            raise Refused('planning_initiative_not_found')
        folder, meta = catalog[iid]
        data = {'initiative_id': iid, 'metadata': meta, 'document': document,
                'revision': self._revision(tree, folder, document), 'repository_commit': head}
        entry = tree.get(folder + '/' + document)
        if entry is None:
            if any(path.startswith(folder + '/' + document + '/') for path in tree):
                raise Refused('planning_not_regular_file')
            if part != 1:
                raise Refused('planning_part_not_found')
            return {**data, 'metadata': _metadata(meta, 1), 'exists': False, 'content': None}
        if PurePosixPath(document).suffix.lower() in HTML:
            try:
                text, omitted = html_text(self._blob(entry, MAX_HTML).decode('utf-8-sig', 'replace'))
            except Unreadable:
                raise Refused('planning_document_unreadable') from None
            return _reply({**data, 'extracted_text': True, 'diagrams_omitted': omitted}, text, part, html_note(text, omitted))
        try:
            text = self._blob(entry).decode('utf-8')
        except UnicodeDecodeError:
            raise Refused('planning_document_not_text') from None
        return _reply(data, text, part)

    def _sizes(self, blobs):
        """{blob: bytes} for the files whose size can be had quickly.

        A partial copy holds a file only once it was opened, and Git knows no size without the file. The missing ones are
        fetched together, once, in a few seconds; what does not arrive has no size in the answer. The task service's
        callers wait 15 seconds, so a listing must never wait on this.
        """
        def held():
            out = self._git('cat-file', '--batch-check=%(objectname) %(objectsize)', data='\n'.join(blobs).encode(),
                            env={'GIT_NO_LAZY_FETCH': '1'}, timeout=3).decode()
            return {sha: int(size) for sha, _, size in (line.partition(' ') for line in out.splitlines()) if size.isdigit()}

        sizes = {}
        try:
            sizes = held()
            wanted = [b for b in blobs if b not in sizes]
            if wanted:
                self._git('-c', 'fetch.negotiationAlgorithm=noop', 'fetch', '--quiet', '--no-tags', '--no-write-fetch-head',
                          '--no-auto-maintenance', '--recurse-submodules=no', '--filter=blob:none', '--stdin', 'origin',
                          data='\n'.join(wanted).encode(), timeout=6)
                sizes = held()
        except Unavailable:
            pass
        return sizes

    def _documents(self, head, tree, iid, part):
        """What an initiative holds: names, types and sizes, and which of them a read opens. Never any content."""
        catalog, _ = self._catalog(tree)
        if iid not in catalog:
            raise Refused('planning_initiative_not_found')
        folder, meta = catalog[iid]
        rows, elsewhere = [], {}
        for path in sorted(p[len(folder) + 1:] for p in tree if p.startswith(folder + '/')):
            top = path.split('/', 1)[0]
            if path == 'initiative.json':
                continue
            if '/' in path and top not in READ_FOLDERS:
                elsewhere[top] = elsewhere.get(top, 0) + 1
                continue
            entry, why = tree[folder + '/' + path], None
            try:
                _read_document(iid, path)
                if entry[0] not in ('100644', '100755') or entry[1] != 'blob':
                    why = 'a link, not a file'
            except Refused as exc:
                why = ('this type cannot be opened' if str(exc) == 'planning_document_type_unsupported' else
                       'only README.md, NOW.md and PLAN.md open here' if '/' not in path else 'this name cannot be asked for')
            row = {'document': path if len(path) <= 180 else path[:180] + '...',
                   'type': PurePosixPath(path).suffix.lower().lstrip('.')[:20] or 'none', 'size': None, 'opens': why is None}
            rows.append((entry[2], {**row, **({'why': why} if why else {})}))
        pages, used = [[]], 0
        for sha, row in rows:
            size = len(json.dumps(row, ensure_ascii=False).encode('utf-8', 'replace')) + 20
            if pages[-1] and (len(pages[-1]) >= LIST_ROWS or used + size > LIST_BYTES):
                pages.append([])
                used = 0
            pages[-1].append((sha, row))
            used += size
        if part > len(pages):
            raise Refused('planning_part_not_found')
        shown = pages[part - 1]
        sizes = self._sizes(sorted({sha for sha, row in shown if row['opens']}))
        for sha, row in shown:
            row['size'] = sizes.get(sha)
            limit = MAX_HTML if '.' + row['type'] in HTML else MAX_BLOB
            if row['opens'] and (row['size'] or 0) > limit:
                row.update(opens=False, why='too large to open')
        others = sorted(elsewhere.items())
        note = ('Files on the main branch of the filed Planning repository. A file that is not here may not be committed yet; '
                'that does not show it does not exist. Sizes are in bytes; null means not known here.')
        if len(pages) > 1:
            note = (f'This is part {part} of {len(pages)} of the list, not all of it. '
                    + (f'Send the same call with part {part + 1} for the next. ' if part < len(pages) else '') + note)
        return {'initiative_id': iid, 'title': str(meta.get('title') or '')[:240], 'repository_commit': head,
                'documents': [row for _, row in shown], 'total': len(rows), 'part': part, 'parts': len(pages),
                'next_part': part + 1 if part < len(pages) else None, 'truncated': len(pages) > 1,
                'other_folders': [{'folder': name[:180], 'files': n} for name, n in others[:20]],
                'other_folders_not_listed': max(len(others) - 20, 0), 'note': note}

    def read(self, args):
        if not isinstance(args, dict) or set(args) - {'initiative_id', 'document', 'part', 'list'}:
            raise Refused('planning_arguments_invalid')
        iid, part, listing = args.get('initiative_id'), args.get('part', 1), 'list' in args
        if type(part) is not int or not 1 <= part <= 1000:
            raise Refused('planning_part_invalid')
        if (listing and (args['list'] != 'documents' or 'document' in args) or iid is None and (listing or 'part' in args)):
            raise Refused('planning_arguments_invalid')
        doc = _read_document(iid, args.get('document', 'README.md'))
        # A pinned Dev snapshot is identified separately from the private Git head.
        snapshot = os.environ.get("MINIMOI_DESIGN_SNAPSHOT")
        if snapshot and not listing and self.environment == "dev" and iid == COORDINATION_ID:
            name = args.get("document", "00_START_HERE.md")
            if name in COORDINATION_READS and (Path(snapshot) / name).is_file():
                if self.verify_private() is not True:
                    raise Refused("planning_private_destination_unverified")
                data = (Path(snapshot) / name).read_bytes()
                sha = hashlib.sha256(data).hexdigest()
                if json.loads((Path(snapshot) / "manifest.json").read_text())[name] != sha:
                    raise Refused("planning_snapshot_changed")
                return _reply(dict(initiative_id=iid, document=name, revision="snapshot:" + sha, repository_commit=None,
                                   metadata={"source":"staging snapshot", "sha256":sha}), data.decode("utf-8"), part)
        with self._lock():
            if self.verify_private() is not True:
                raise Refused('planning_private_destination_unverified')
            head = self._refresh()
            tree = self._tree(head)
            if iid is None:
                catalog, _ = self._catalog(tree)
                return {'repository_commit': head, 'initiatives': [
                    {'initiative_id': i, 'title': m.get('title'), 'status': m.get('status')}
                    for i, (_, m) in sorted(catalog.items())]}
            if not isinstance(iid, str) or not ID.fullmatch(iid):
                raise Refused('planning_id_invalid')
            if listing:
                return self._documents(head, tree, iid, part)
            if iid == COORDINATION_ID and 'document' not in args:
                folder, _ = self._catalog(tree)[0].get(iid, (None, None))
                if folder and folder + '/README.md' not in tree and folder + '/00_START_HERE.md' in tree:
                    doc = '00_START_HERE.md'
            return self._read_part(head, tree, iid, doc, part)

    def receipt(self, operation_id):
        if not isinstance(operation_id, str) or not re.fullmatch(r'[0-9a-f]{64}', operation_id):
            raise Refused('planning_operation_id_invalid')
        with self._lock():
            if self.verify_private() is not True:
                raise Refused('planning_private_destination_unverified')
            head = self._refresh()
            found = self._receipt(head, operation_id)
            return found or {'status': 'not_found', 'operation_id': operation_id,
                             'repository_commit': head, 'message': 'No committed receipt found. This is not permission to create again.'}

    def _receipt(self, head, operation_id):
        # Receipts live in the existing repository's commit history, not another store.
        hits = self._walk('log', head, '--format=%H', '--grep=^MiniMoi-Operation: ' + operation_id + '$').decode().splitlines()
        if not hits:
            return None
        message = self._git('show', '-s', '--format=%B', hits[0]).decode()
        for line in message.splitlines():
            if line.startswith('MiniMoi-Receipt: '):
                try:
                    receipt = json.loads(line.removeprefix('MiniMoi-Receipt: '))
                    return {**receipt, 'repository_commit': hits[0], 'replayed': True}
                except (ValueError, TypeError) as exc:
                    raise Unavailable('planning_receipt_invalid') from exc
        raise Unavailable('planning_receipt_missing')

    def _outcomes(self):
        path = self.gitdir / 'minimoi-planning-outcomes.json'
        if not path.exists():
            return {}
        try:
            rows = json.loads(path.read_text())
            if not isinstance(rows, dict) or any(not re.fullmatch(r'[0-9a-f]{64}', k) or
                    not isinstance(v, dict) or v.get('state') not in ('pending', 'unknown', 'saved', 'refused')
                    for k, v in rows.items()):
                raise ValueError()
            return rows
        except (OSError, ValueError) as exc:
            raise Unavailable('planning_health_ledger_unreadable') from exc

    def _outcome(self, opid, state):
        # Operational evidence only, never an initiative authority or content store.
        from core.jobs.status import write_json_atomic
        with self._lock():
            rows = self._outcomes()
            rows[opid] = {'state': state, 'at': self.clock().isoformat(),
                          'sequence': max((v.get('sequence', 0) for v in rows.values()), default=0) + 1}
            terminal = sorted((k for k, v in rows.items() if v['state'] in ('saved', 'refused')),
                              key=lambda k: rows[k].get('sequence', 0))
            for key in terminal[:-100]:
                rows.pop(key)
            write_json_atomic(self.gitdir, 'minimoi-planning-outcomes.json', rows)

    def reconcile(self, *, validate_initiatives=True):
        """Read-only remote check; resolves uncertain receipts, never retries a write. May repair the copy's history."""
        with self._lock():
            self._may_repair = True
            try:
                return self._reconcile(validate_initiatives)
            finally:
                self._may_repair = False

    def _reconcile(self, validate_initiatives):
        from core.jobs.status import write_json_atomic
        if self.verify_private() is not True:
            raise Unavailable('planning_private_destination_unverified')
        head = self._refresh()
        if validate_initiatives:
            self._catalog(self._tree(head))
        rows = self._outcomes()
        unresolved = 0
        for opid, row in rows.items():
            if row['state'] == 'refused':
                continue
            receipt = self._receipt(head, opid)
            if not receipt:
                unresolved += 1
                continue
            tree = self._tree(receipt['repository_commit'])
            hashes = receipt.get('content_sha256')
            if not isinstance(hashes, dict) or not hashes:
                raise Unavailable('planning_receipt_evidence_missing')
            for path, expected in hashes.items():
                if path not in tree or hashlib.sha256(self._blob(tree[path])).hexdigest() != expected:
                    raise Unavailable('planning_receipt_readback_failed')
            row['state'] = 'saved'
        write_json_atomic(self.gitdir, 'minimoi-planning-outcomes.json', rows)
        # A refusal is an answer the caller was given, not a fault, and it does not hide another operation's unconfirmed save.
        # (A retry of the same operation replaces its row, so a refused retry is no longer counted as unconfirmed.)
        last = max((v for v in rows.values() if v['state'] != 'refused'), key=lambda v: v.get('sequence', 0),
                   default={'state': 'saved'})
        return {'writer': 'ok' if last['state'] == 'saved' else 'failed',
                'reconciliation': 'ok' if not unresolved else 'failed',
                'unresolved': unresolved}

    def write(self, action, args, *, operation_id, source, seat, validate):
        validate()
        if not isinstance(operation_id, str) or not re.fullmatch(r'[0-9a-f]{64}', operation_id):
            raise Refused('planning_operation_id_invalid')
        self._outcome(operation_id, 'pending')
        try:
            result = self._write(action, args, operation_id=operation_id, source=source, seat=seat, validate=validate)
        except (Refused, PermissionError):
            self._outcome(operation_id, 'refused')
            raise
        except (Unavailable, OSError, UnicodeError):
            self._outcome(operation_id, 'unknown')
            raise
        self._outcome(operation_id, 'saved')
        return result

    def _write(self, action, args, *, operation_id, source, seat, validate):
        if action not in ('create', 'update') or not isinstance(args, dict):
            raise Refused('planning_arguments_invalid')
        create = action == 'create'
        required = {'title', 'content'} if create else {'initiative_id', 'expected_revision'}
        # A new initiative may be filed with the same owner-requested metadata an update may set (issue 762):
        # the tool's one schema offers these fields for both actions.
        allowed = required | set(METADATA_FIELDS) | (set() if create else {'document', 'content'})
        if not re.fullmatch(r'[0-9a-f]{64}', operation_id):
            raise Refused('planning_arguments_invalid')
        if not required <= set(args):
            raise Refused('planning_arguments_missing')       # create: title and content; update: id and revision
        if set(args) - allowed:
            raise Refused('planning_arguments_unexpected')    # e.g. initiative_id or document on a create
        changes = {k: _text(args[k], limit).strip() for k, limit in METADATA_FIELDS.items()
                   if k in args and not (create and k == 'title')}
        if action == 'update' and 'content' not in args and not changes:
            raise Refused('planning_nothing_to_update')
        content = _text(args['content'], MAX_CONTENT) if 'content' in args else None
        for attempt in range(3):
            with self._lock():
                validate()
                if self.verify_private() is not True:
                    raise Refused('planning_private_destination_unverified')
                head = self._refresh()
                old = self._receipt(head, operation_id)
                if old:
                    validate()
                    return old
                tree = self._tree(head)
                catalog, reserved = self._catalog(tree)
                moment = self.clock().astimezone(timezone.utc)
                stamp = moment.date().isoformat()
                if action == 'create':
                    title = _text(args['title'], 160).strip()
                    year = stamp[:4]
                    number = max([int(i[-4:]) for i in reserved if i.startswith('INIT-' + year + '-')] or [0]) + 1
                    if number > 9999:
                        raise Refused('planning_number_series_full')
                    iid = f'INIT-{year}-{number:04d}'
                    slug = re.sub(r'[^a-z0-9]+', '-', title.lower()).strip('-')[:70].rstrip('-') or 'initiative'
                    folder, document = 'initiatives/' + iid + '-' + slug, 'README.md'
                    meta = {'schema_version': '0.1', 'initiative_id': iid, 'slug': slug, 'title': title,
                            'created_at': stamp, 'updated_at': stamp, 'status': 'captured',
                            'origin': {'type': 'conversation', 'source': source, 'filed_by': seat},
                            'steward': seat, 'decision_owner': 'Robert', 'domains': ['planning_studio'],
                            'roadmap_authority': 'none', 'implementation_authority': 'none',
                            'release_target': None, 'next_gate': 'owner_review', **changes}
                else:
                    iid = args['initiative_id']
                    if not isinstance(iid, str) or not ID.fullmatch(iid) or iid not in catalog:
                        raise Refused('planning_initiative_not_found')
                    folder, meta = catalog[iid]
                    document = _document(args.get('document', 'README.md'))
                    if args['expected_revision'] != self._revision(tree, folder, document):
                        # A revision belongs to one document, and planning_read gives the README's unless asked for another
                        # (production, 7 Dec: a first PLAN.md was refused). For a document that does not exist yet, the
                        # README's current revision is enough: it proves the metadata is current, and nothing is replaced.
                        if args['expected_revision'] != self._revision(tree, folder, 'README.md'):
                            raise Refused('planning_revision_conflict')
                        if folder + '/' + document in tree:
                            raise Refused('planning_revision_is_for_readme_read_this_document')
                    if folder + '/' + document in tree:
                        self._blob(tree[folder + '/' + document])  # no symlink replacement
                    meta = {**meta, **changes, 'updated_at': stamp}  # explicit owner-requested initiative decisions; no runtime grants
                target = folder + '/' + document
                # No file may replace an existing directory; no symlink/submodule ancestors.
                if any(x.startswith(target + '/') for x in tree) or any(
                        '/'.join(target.split('/')[:i]) in tree for i in range(1, len(target.split('/')))):
                    raise Refused('planning_path_conflict')
                files = {folder + '/initiative.json': (json.dumps(meta, ensure_ascii=False, indent=2) + '\n').encode()}
                if content is not None:
                    files[target] = content.encode('utf-8')
                receipt = {'status': 'saved', 'initiative_id': iid, 'document': document,
                           'action': action, 'operation_id': operation_id,
                           'written_by': seat, 'requested_by': 'Robert', 'request_principal': self.principal,
                           'requested_from': source, 'written_at': moment.isoformat(),
                           'paths': sorted(files), 'metadata_fields_changed': sorted(changes),
                           'build_started': False, 'mirror_status': 'not_checked',
                           'content_sha256': {path: hashlib.sha256(data).hexdigest() for path, data in files.items()}}
                with tempfile.TemporaryDirectory(prefix='planning-index-', dir=self.gitdir) as td:
                    env = {'GIT_INDEX_FILE': str(Path(td) / 'index'), 'GIT_AUTHOR_NAME': 'MiniMoi ' + seat,
                           'GIT_AUTHOR_EMAIL': 'minimoi@localhost', 'GIT_COMMITTER_NAME': 'MiniMoi Planning Studio',
                           'GIT_COMMITTER_EMAIL': 'minimoi@localhost'}
                    self._git('read-tree', head, env=env)
                    for path, data in files.items():
                        sha = self._git('hash-object', '-w', '--stdin', data=data).decode().strip()
                        self._git('update-index', '--add', '--cacheinfo', '100644', sha, path, env=env)
                    new_tree = self._git('write-tree', env=env).decode().strip()
                    message = ('Planning Studio ' + action + ' ' + iid + '\n\nMiniMoi-Operation: ' + operation_id +
                               '\nMiniMoi-Receipt: ' + json.dumps(receipt, sort_keys=True) + '\n')
                    commit = self._git('commit-tree', new_tree, '-p', head, data=message.encode(), env=env).decode().strip()
                validate()
                if self.verify_private() is not True:
                    raise Refused('planning_private_destination_unverified')
                try:
                    self._git('push', '--porcelain', 'origin', commit + ':refs/heads/' + self.branch)
                except Unavailable:
                    # A lost response may follow a successful push. Reconcile the exact operation.
                    latest = self._refresh()
                    matched = self._receipt(latest, operation_id)
                    if matched:
                        return matched
                    if latest != head:
                        if action == 'create':
                            continue  # old-parent non-forced push cannot subsequently succeed
                        raise Refused('planning_revision_conflict')
                    raise Unavailable('planning_write_unconfirmed')
                latest = self._refresh()
                confirmed = self._receipt(latest, operation_id)
                if not confirmed:
                    raise Unavailable('planning_write_unconfirmed')
                # Read exact committed bytes, not a mutable local worktree.
                actual = self._read(commit, self._tree(commit), iid, document)
                if (content is not None and actual['content'] != content) or actual['metadata'] != meta:
                    raise Unavailable('planning_readback_failed')
                return {**confirmed, 'replayed': False, 'revision': actual['revision']}

        raise Unavailable('planning_concurrent_write_unconfirmed')


def execute(svc, token, repository, payload):
    if not isinstance(payload, dict) or set(payload) != {'operation', 'scope', 'arguments'}:
        raise Refused('planning_arguments_invalid')
    action, scope, args = payload['operation'], payload['scope'], payload['arguments']
    if action not in ('read', 'receipt', 'create', 'update') or not isinstance(scope, str) or not isinstance(args, dict):
        raise Refused('planning_arguments_invalid')

    def bound():
        b = svc.bindings.resolve(token, svc._clock())
        need = 'read' if action in ('read', 'receipt') else 'write'
        if (b is None or b.origin != 'agent' or b.seat not in ('cos', 'mc') or
                b.principal != repository.principal or b.environment != repository.environment or
                b.environment != svc.environment or scope not in b.read_scopes or
                need not in b.planning_initiatives or (action not in ('read', 'receipt') and scope not in b.scopes)):
            raise PermissionError('planning_scope_unavailable')
        return b

    b = bound()
    if action == 'read':
        return repository.read(args)
    if action == 'receipt':
        if set(args) != {'operation_id'}:
            raise Refused('planning_arguments_invalid')
        return repository.receipt(args['operation_id'])
    sid = args.get('source_event_id')
    if not isinstance(sid, str):
        raise Refused('planning_owner_source_required')
    source = svc.get('source_event', sid, token)
    allowed = {'cos': {'cos-history', 'cos-meeting-owner'}, 'mc': {'mc-floor'}}
    if (not source or source.get('producer') != 'platform' or source.get('data_scope') != scope or
            source.get('source', {}).get('store') not in allowed[b.seat]):
        raise PermissionError('planning_owner_source_required')

    def validate():
        if bound() != b or svc.get('source_event', sid, token) != source:
            raise PermissionError('planning_source_or_binding_changed')

    outgoing = {k: v for k, v in args.items() if k != 'source_event_id'}
    opid = operation_id(b.environment, b.seat, sid, action, outgoing)
    try:
        return repository.write(action, outgoing, operation_id=opid, source={'source_event_id': sid, **source['source']},
                                seat=b.seat, validate=validate)
    except Unavailable as exc:
        exc.operation_id = opid
        raise


def operation_id(environment, seat, source_id, action, arguments):
    # Deterministic at the trusted caller too, so even a lost HTTP response retains a recovery handle.
    return hashlib.sha256(json.dumps([environment, seat, source_id, action, arguments],
                                    sort_keys=True, ensure_ascii=False).encode()).hexdigest()



def from_config(path, environment):
    """Opt-in runtime configuration; never creates a checkout or changes any credential/grant.

    Both Git fetch/push and the privacy check use the named token file. A scoped credential
    and a dedicated checkout of the existing private repo must be provisioned by the operator.
    """
    if not path:
        return None
    return from_settings(json.loads(Path(path).read_text()), environment)


def from_settings(cfg, environment, *, expected_private=True):
    # Shared transport only. Generic repository files do not use the INIT allocator.
    import base64
    import requests
    if set(cfg) != {'checkout', 'repository', 'branch', 'principal', 'environment', 'token_file'}:
        raise ValueError('invalid Planning Studio configuration')
    if cfg['environment'] != environment or not re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+', cfg['repository']):
        raise ValueError('invalid Planning Studio destination binding')
    expected_url = 'https://github.com/' + cfg['repository'] + '.git'

    def token():
        t = Path(cfg['token_file']).read_text().strip()
        if not t or any(c.isspace() for c in t):
            raise Unavailable('planning_credential_unavailable')
        return t

    class PrivateGitHubRepository(Repository):
        def _git(self, *args, data=None, env=None, timeout=GIT_S):
            auth = base64.b64encode(('x-access-token:' + token()).encode()).decode()
            configured = {'GIT_CONFIG_COUNT': '1', 'GIT_CONFIG_KEY_0': 'http.https://github.com/.extraheader',
                          'GIT_CONFIG_VALUE_0': 'AUTHORIZATION: basic ' + auth}
            return super()._git(*args, data=data, env={**configured, **(env or {})}, timeout=timeout)

    def private():
        try:
            if repo._git('remote', 'get-url', '--all', 'origin').decode().splitlines() != [expected_url]:
                return False
            # A distinct pushurl could bypass the checked destination.
            if repo._git('remote', 'get-url', '--push', '--all', 'origin').decode().splitlines() != [expected_url]:
                return False
            r = requests.get('https://api.github.com/repos/' + cfg['repository'],
                             headers={'Authorization': 'Bearer ' + token(), 'Accept': 'application/vnd.github+json'},
                             timeout=15, allow_redirects=False)
            return (r.status_code == 200 and r.json().get('private') is expected_private and
                    r.json().get('full_name', '').lower() == cfg['repository'].lower())
        except (requests.RequestException, OSError, ValueError, Unavailable):
            return False

    repo = PrivateGitHubRepository(cfg['checkout'], principal=cfg['principal'], environment=environment,
                                  branch=cfg['branch'], verify_private=private)
    return repo
