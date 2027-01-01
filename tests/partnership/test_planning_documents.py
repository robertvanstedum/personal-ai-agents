"""What a planning read opens and lists (issue 1062), for both seats. Synthetic local Git only; no network."""
import hashlib
import json
import os
import subprocess
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from services.partnership_tasks import planning_studio as PS
from tests.partnership.test_planning_studio import commit, git, setup  # noqa: F401  (fixture)

IID = 'INIT-2026-0001'
CAP = 64 * 1024
PAGE = ('<html><head><title>Design</title><script>secret()</script></head><body><h1>Design</h1><p>The words.</p>'
        '<figure><img src="data:image/png;base64,' + 'QUJD' * 30_000 + '"><figcaption>How it flows</figcaption></figure>'
        '</body></html>')
LONG = ''.join(f'## Section {n}\n\n' + 'Words of the plan go here. ' * 20 + '\n\n' for n in range(230))      # about 126 KB


@pytest.fixture
def filed(setup, tmp_path):
    repo, svc, call, remote, checkout = setup
    work = tmp_path / 'work'
    subprocess.run(['git', 'clone', '-q', str(remote), str(work)], check=True)
    home = work / 'initiatives/INIT-2026-0001-existing'
    for name, text in {'documents/PAGE.html': PAGE, 'documents/LONG.md': LONG, 'documents/deep/er/NOTE.md': 'deep\n',
                       'handoffs/HANDOFF.md': 'handed over\n', 'documents/PAPER.pdf': '%PDF', 'documents/shot.png': 'PNG',
                       'documents/latin.md': b'caf\xe9', 'documents/WAVES.md': '\U0001f30a' * 30_000 + '\x01' * 9_000,
                       'documents/odd (name).md': 'odd', 'documents/BIG.md': 'x' * (PS.MAX_BLOB + 1),
                       'EXTRA.md': 'top', 'reviews/R1.md': 'review', 'reviews/R2.md': 'review'}.items():
        path = home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text if isinstance(text, bytes) else text.encode())
    os.symlink('../../../notes.txt', home / 'documents/link.md')
    os.symlink('../../../', home / 'documents/up')
    commit(work)
    git(work, 'push', '-q', 'origin', 'main')
    return repo, svc, call, remote


def read(call, seat='mc', **args):
    return call(seat, 'read', {'initiative_id': IID, **args})


@pytest.mark.parametrize('seat', ['cos', 'mc'])
def test_a_page_opens_as_text_and_says_so(filed, seat):
    answer = read(filed[2], seat, document='documents/PAGE.html').json
    assert answer['content'] == 'Title: Design\n\n# Design\n\nThe words.\n\n[diagram omitted: How it flows]\n\nHow it flows'
    assert answer['extracted_text'] is True and answer['diagrams_omitted'] == 1 and answer['parts'] == 1
    assert 'text extracted' in answer['note'] and '1 diagram' in answer['note']


@pytest.mark.parametrize('seat', ['cos', 'mc'])
def test_a_long_document_reads_whole_in_parts_and_no_reply_nears_the_cap(filed, seat):
    call = filed[2]
    for name, whole in (('LONG.md', LONG), ('WAVES.md', '\U0001f30a' * 30_000 + '\x01' * 9_000)):
        first = read(call, seat, document='documents/' + name).json
        assert first['part'] == 1 and first['parts'] > 1 and first['next_part'] == 2
        assert f"part 1 of {first['parts']}" in first['note'] and 'part 2 for the next' in first['note']
        got, part = '', 1
        while part:
            answer = read(call, seat, document='documents/' + name, part=part).json
            assert len(json.dumps(answer, ensure_ascii=False).encode()) < CAP - 8_000
            assert answer['revision'] == first['revision']
            got, part = got + answer['content'], answer['next_part']
        assert got == whole and 'last part' in answer['note']


@pytest.mark.parametrize('part, code', [(99, 'planning_part_not_found'), (0, 'planning_part_invalid'),
                                        (1001, 'planning_part_invalid'), ('2', 'planning_part_invalid'),
                                        (True, 'planning_part_invalid')])
def test_a_part_that_is_not_there_is_refused(filed, part, code):
    for more in ({'document': 'documents/LONG.md'}, {'list': 'documents'}):
        r = read(filed[2], part=part, **more)
        assert r.status_code == 422 and r.json['error'] == code


def test_the_list_names_what_is_there_with_size_type_and_whether_it_opens(filed):
    answer = read(filed[2], list='documents').json
    rows = {r['document']: r for r in answer['documents']}
    assert answer['total'] == len(rows) and not answer['truncated'] and 'initiative.json' not in rows
    assert rows['documents/PAGE.html'] == {'document': 'documents/PAGE.html', 'type': 'html', 'size': len(PAGE), 'opens': True}
    assert {n for n, r in rows.items() if r['opens']} == {
        'README.md', 'documents/PAGE.html', 'documents/LONG.md', 'documents/WAVES.md', 'documents/latin.md',
        'documents/deep/er/NOTE.md', 'handoffs/HANDOFF.md'}
    assert rows['documents/PAPER.pdf']['why'] == 'this type cannot be opened'
    assert rows['documents/BIG.md']['why'] == 'too large to open' and rows['documents/link.md']['why'].startswith('a link')
    assert rows['EXTRA.md']['why'].startswith('only README.md')
    assert answer['other_folders'] == [{'folder': 'reviews', 'files': 2}]
    # What the list says opens does open, and the rest does not (latin.md is text only by its name).
    for name, row in rows.items():
        if name != 'documents/latin.md':
            assert (read(filed[2], document=name).status_code == 200) is row['opens'], name


def test_a_long_list_comes_in_parts_and_says_so(filed, tmp_path):
    home = tmp_path / 'work/initiatives/INIT-2026-0001-existing/documents/many'
    home.mkdir()
    for n in range(230):
        (home / f'{n:03d}-{"n" * 150}.md').write_text('x')
    commit(tmp_path / 'work')
    git(tmp_path / 'work', 'push', '-q', 'origin', 'main')
    names, part = [], 1
    while part:
        r = read(filed[2], list='documents', part=part)
        assert len(r.data) < CAP and r.json['truncated'] and 'not all of it' in r.json['note']
        names += [row['document'] for row in r.json['documents']]
        part = r.json['next_part']
    assert len(names) == len(set(names)) == r.json['total'] and sum('/many/' in n for n in names) == 230


@pytest.mark.parametrize('document, code', [
    ('documents/PAPER.pdf', 'planning_document_type_unsupported'), ('documents/shot.png', 'planning_document_type_unsupported'),
    ('documents/latin.md', 'planning_document_not_text'), ('documents/BIG.md', 'planning_file_too_large'),
    ('documents/link.md', 'planning_not_regular_file'), ('documents/deep.md/../PAGE.html', 'planning_document_invalid'),
    ('documents/../../../notes.txt', 'planning_document_invalid'), ('../INIT-2026-0011-history/README.md', 'planning_document_invalid'),
    ('/etc/hosts.html', 'planning_document_invalid'), ('documents\\PAGE.html', 'planning_document_invalid'),
    ('documents//PAGE.html', 'planning_document_invalid'), ('./README.md', 'planning_document_invalid'),
    ('reviews/R1.md', 'planning_document_invalid'), ('EXTRA.md', 'planning_document_invalid'),
    ('initiative.json', 'planning_document_invalid'), ('documents.html', 'planning_document_invalid')])
def test_what_does_not_open_is_refused_with_its_own_reason(filed, document, code):
    r = read(filed[2], document=document)
    assert r.status_code == 422 and r.json['error'] == code


def test_nothing_is_read_through_a_linked_folder(filed):
    answer = read(filed[2], document='documents/up/notes.md').json
    assert answer['exists'] is False and answer['content'] is None


@pytest.mark.parametrize('args', [{'list': 'documents'}, {'part': 1}, {'initiative_id': IID, 'list': 'all'},
                                  {'initiative_id': IID, 'list': 'documents', 'document': 'README.md'}])
def test_arguments_that_do_not_fit_together_are_refused(filed, args):
    r = filed[2]('mc', 'read', args)
    assert r.status_code == 422 and r.json['error'] == 'planning_arguments_invalid'


def test_a_missing_document_keeps_the_revision_a_first_save_needs(filed):
    call = filed[2]
    answer = read(call, document='PLAN.md').json
    assert answer['exists'] is False and answer['content'] is None
    r = call('mc', 'update', {'initiative_id': IID, 'document': 'PLAN.md', 'content': 'first',
                              'expected_revision': answer['revision'], 'source_event_id': 'SE-owner-mc'})
    assert r.status_code == 200, r.json


@pytest.mark.parametrize('document', ['documents/NEW.html', 'handoffs/HANDOFF.md', 'documents/PAGE.html'])
def test_what_may_be_written_did_not_widen(filed, document):
    revision = read(filed[2]).json['revision']
    r = filed[2]('mc', 'update', {'initiative_id': IID, 'document': document, 'content': 'x',
                                  'expected_revision': revision, 'source_event_id': 'SE-owner-mc'})
    assert r.status_code == 422 and r.json['error'] == 'planning_document_invalid'


def test_a_large_initiative_record_is_shortened_not_sent_whole(filed):
    meta = {'initiative_id': IID, 'title': 'T' * 900, 'status': 'active', 'custom': 'x' * 90_000}
    assert PS._metadata(meta, 1) == {'initiative_id': IID, 'title': 'T' * 240, 'status': 'active'}
    assert PS._metadata({'initiative_id': IID, 'title': 'T', 'custom': 1}, 2) == {'title': 'T'}


def test_a_snapshot_document_comes_in_parts_with_its_bytes_unchanged(setup, tmp_path, monkeypatch):
    repo = setup[0]
    repo.environment = 'dev'
    data = LONG.encode()
    (tmp_path / '00_START_HERE.md').write_bytes(data)
    (tmp_path / 'manifest.json').write_text(json.dumps({'00_START_HERE.md': hashlib.sha256(data).hexdigest()}))
    monkeypatch.setenv('MINIMOI_DESIGN_SNAPSHOT', str(tmp_path))
    first = repo.read({'initiative_id': PS.COORDINATION_ID})
    assert first['metadata']['source'] == 'staging snapshot' and first['parts'] > 1
    rest = [repo.read({'initiative_id': PS.COORDINATION_ID, 'part': n}) for n in range(2, first['parts'] + 1)]
    assert first['content'] + ''.join(r['content'] for r in rest) == LONG
    assert all(r['metadata']['source'] == 'staging snapshot' for r in rest)


def partial(filed, tmp_path, *, server_gives_files):
    remote, copy = filed[3], tmp_path / 'partial'
    git(remote, 'config', 'uploadpack.allowFilter', 'true')
    git(remote, 'config', 'uploadpack.allowAnySHA1InWant', 'true')
    subprocess.run(['git', 'clone', '-q', '--filter=blob:none', '--no-checkout', 'file://' + str(remote), str(copy)], check=True)
    repo = PS.Repository(copy, principal='p', environment='dev', verify_private=lambda: True)
    if not server_gives_files:
        plain = repo._git
        repo._git = lambda *a, **k: (_ for _ in ()).throw(PS.Unavailable('no')) if '--stdin' in a else plain(*a, **k)
    return repo


def test_a_partial_copy_fetches_the_missing_files_together_for_their_sizes(filed, tmp_path):
    repo = partial(filed, tmp_path, server_gives_files=True)
    rows = {r['document']: r for r in repo.read({'initiative_id': IID, 'list': 'documents'})['documents']}
    assert rows['documents/PAGE.html']['size'] == len(PAGE) and rows['documents/PAPER.pdf']['size'] is None


def test_a_list_is_given_without_sizes_when_they_cannot_be_fetched(filed, tmp_path):
    answer = partial(filed, tmp_path, server_gives_files=False).read({'initiative_id': IID, 'list': 'documents'})
    row = next(r for r in answer['documents'] if r['document'] == 'documents/PAGE.html')
    assert row['size'] is None and row['opens'] and 'null means not known' in answer['note']


# -- the partners' own tools --------------------------------------------------------------------------------------------
@pytest.fixture
def partners(filed, tmp_path, monkeypatch):
    """ask(partner, arguments) through MC's adapter and through CoS's listener, over the same task service."""
    from core.mc_tools import catalogue
    from core.mc_tools.tasks_adapter import TasksAdapter
    from domains.cos.binding import BindingStore
    from domains.cos.history import History
    from domains.cos.store.writer import StoreWriter
    from domains.cos.task_tools import CosTaskTools
    from domains.cos.tool_listener import create_app as listener_app
    from services.partnership_tasks.client import TaskClient
    from services.partnership_tasks.http_api import create_app
    from tests.cos.test_cos_tasks_e2e import TOKEN, Session, owner_turn, call as tool_call
    repo, svc = filed[0], filed[1]
    session = Session(create_app(svc, planning_repository=repo))
    monkeypatch.setattr('core.minimoi_actions.receipts._cursor', lambda _conn: contextmanager(
        lambda: (yield SimpleNamespace(execute=lambda *a: None)))())

    class Host:
        principal, environment = 'p', 'dev'

        @contextmanager
        def _tx(self):
            yield None

        def _bind(self, *a):
            return SimpleNamespace(ledger_id=1, generation=1, conversation_id='c')
        _bind_again = _bind

    mc = TasksAdapter(TaskClient('http://tasks:8772', 'tok-mc', session=session), environment=svc.environment, card_ref='a' * 40)
    history = History(tmp_path / 'conversation', 'dev')
    history.ensure_default()
    bindings = BindingStore(tmp_path / 'bindings.sqlite3', 'dev')
    bindings.start_epoch('e1')
    bindings.register_instance('a' * 32)
    tools = CosTaskTools(platform=TaskClient('http://tasks:8772', 'tok-platform', session=session),
                         cos=TaskClient('http://tasks:8772', 'tok-cos', session=session), history=history,
                         environment=svc.environment)
    client = listener_app(bindings=bindings, writer=StoreWriter(tmp_path / 'cos-store', 'dev'),
                          token_sha256=hashlib.sha256(TOKEN.encode()).hexdigest(), wait_s=0, task_tools=tools).test_client()
    owner_turn(history, bindings, 'Review the page.', n=1)
    count = iter(range(100))

    def ask(partner, *, lookup_in_policy=True, **args):
        if partner == 'mc':
            args = catalogue.validate('minimoi_planning_read', args)
            caller = SimpleNamespace(policy_tools=frozenset({'minimoi_shared_lookup'} if lookup_in_policy else ()))
            return mc.planning_read(Host(), args, caller)
        args = {{'initiative_id': 'planning_id'}.get(k, k): v for k, v in args.items()}
        return tool_call(client, {'operation': 'planning_read', **args}, call_id=f'c{next(count)}')
    return ask


def test_both_partners_get_the_same_list_page_and_parts(partners):
    for args in ({'list': 'documents'}, {'document': 'documents/PAGE.html'}, {'document': 'documents/LONG.md', 'part': 3},
                 {'document': 'documents/WAVES.md', 'part': 2}):
        mc, cos = partners('mc', initiative_id=IID, **args), partners('cos', initiative_id=IID, **args)
        assert mc['status'] == cos['status'] == 'done'
        assert mc['data'] == {k: v for k, v in cos['data'].items() if k != 'message'}
        assert all(len(json.dumps(a, ensure_ascii=False).encode()) < CAP for a in (mc, cos))


@pytest.mark.parametrize('partner, tool', [('mc', 'minimoi_shared_lookup'), ('cos', 'cos_shared_lookup')])
def test_a_refusal_says_why_and_names_the_lookup_only_where_it_works(partners, monkeypatch, partner, tool):
    monkeypatch.setenv('MINIMOI_WORKING_VIEW', '1')
    pdf = partners(partner, initiative_id=IID, document='documents/PAPER.pdf')
    assert pdf['status'] == 'refused' and pdf['code'] == 'planning_document_type_unsupported'
    assert 'PDF' in pdf['message'] and '.html' in pdf['message'] and f'call {tool}' in pdf['message']
    gone = partners(partner, initiative_id=IID, document='documents/GONE.md')
    assert gone['status'] == 'done' and gone['data']['exists'] is False
    assert 'may not be committed' in gone['message'] and 'does not show that it does not exist' in gone['message']
    monkeypatch.setenv('MINIMOI_WORKING_VIEW', '0')
    for document in ('documents/PAPER.pdf', 'documents/GONE.md'):
        assert tool not in partners(partner, initiative_id=IID, document=document)['message']


def test_mc_is_not_sent_to_a_tool_its_policy_does_not_have(partners, monkeypatch):
    monkeypatch.setenv('MINIMOI_WORKING_VIEW', '1')
    for document in ('documents/PAPER.pdf', 'documents/GONE.md'):
        assert 'shared_lookup' not in partners('mc', lookup_in_policy=False, initiative_id=IID, document=document)['message']
