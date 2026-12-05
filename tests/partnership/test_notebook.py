"""Shared working notebook (INIT-2026-0019). Local synthetic Git; no credentials, personal documents or network."""
from dataclasses import replace
import subprocess
import pytest
from services.partnership_tasks import team_repositories as TR, planning_studio as PS
from services.partnership_tasks.http_api import create_app
from tests.partnership.test_planning_studio import setup, git  # noqa: F401  (fixture)


@pytest.fixture
def nb(setup, tmp_path):
    repo, svc, _, remote, checkout = setup
    svc.bindings._by_hash = {k: replace(b, team_repositories=frozenset({'read', 'write'}) if b.seat in ('cos', 'mc') else frozenset(),
                                        planning_initiatives=frozenset({'read', 'write'}) if b.seat in ('cos', 'mc') else frozenset())
                             for k, b in svc.bindings._by_hash.items()}
    entries = {name: {'repository': 'fixture/' + name, 'purpose': 'synthetic ' + name, 'private': True, 'write_mode': mode,
                      'transport': repo} for name, mode in [('planning', 'planning'), ('studio', 'documents'), ('notebook', 'notebook')]}
    cat = TR.Catalogue(entries, principal=repo.principal, environment=repo.environment)
    client = create_app(svc, team_repositories=cat, planning_repository=repo).test_client()

    def call(seat, action, args, scope='personal'):
        return client.post('/v1/team-repositories', json={'operation': action, 'scope': scope, 'arguments': args},
                           headers={'Authorization': 'Bearer tok-' + seat})

    def planning(seat, action, args):
        return client.post('/v1/planning-initiatives', json={'operation': action, 'scope': 'personal', 'arguments': args},
                           headers={'Authorization': 'Bearer tok-' + seat})

    owner = tmp_path / 'owner'
    subprocess.run(['git', 'clone', '-q', str(remote), str(owner)], check=True)

    def owner_edit(path, text):
        """The owner's own clone: an ordinary commit and push, as he would make it."""
        git(owner, 'pull', '-q', '--ff-only')
        f = owner / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
        git(owner, 'add', '.')
        git(owner, '-c', 'user.name=Owner', '-c', 'user.email=owner@localhost', 'commit', '-qm', 'owner edit')
        git(owner, 'push', '-q', 'origin', 'main')

    return call, planning, owner_edit, remote, checkout, repo


def save(call, seat, path, content, revision='new'):
    return call(seat, 'save', {'repository': 'notebook', 'path': path, 'revision': revision, 'content': content,
                               'source_event_id': 'SE-owner-' + seat})


def count(remote):
    return int(git(remote, 'rev-list', '--count', 'main'))


@pytest.mark.parametrize('first,second', [('cos', 'mc'), ('mc', 'cos')])
def test_come_back_to_this_is_shared_by_both_partners(nb, first, second):
    """Acceptance 1, 2 and 4: a sentence is enough; the other partner continues it later."""
    call, _, _, remote, checkout, _ = nb
    before = git(checkout, 'write-tree')
    made = save(call, first, 'voice-latency.md', 'Come back to this: try streaming the first sentence.')
    assert made.status_code == 200, made.json
    assert made.json['path'] == 'voice-latency.md' and made.json['repository_path'] == 'notebook/voice-latency.md'
    assert made.json['conflict_copy'] is False and made.json['written_by'] == first
    assert git(remote, 'show', 'main:notebook/voice-latency.md') == 'Come back to this: try streaming the first sentence.'
    # A later conversation: the other partner finds it and continues it.
    listed = call(second, 'list', {'repository': 'notebook'}).json
    assert [e['path'] for e in listed['entries']] == ['voice-latency.md']
    read = call(second, 'read', {'repository': 'notebook', 'path': 'voice-latency.md'}).json
    cont = save(call, second, 'voice-latency.md', read['content'] + '\n\nResearch: measured 1.8 s to first audio.', read['revision'])
    assert cont.status_code == 200 and cont.json['conflict_copy'] is False, cont.json
    # Supporting files beside the note; originals kept apart under sources/.
    assert save(call, second, 'voice-latency/measurements.md', '# Measurements\n1.8 s').status_code == 200
    assert save(call, first, 'voice-latency/sources/vendor-notes.txt', 'verbatim source text').status_code == 200
    paths = {e['path'] for e in call(first, 'list', {'repository': 'notebook'}).json['entries']}
    assert paths == {'voice-latency.md', 'voice-latency/measurements.md', 'voice-latency/sources/vendor-notes.txt'}
    # The writer's checkout and index are untouched; receipts replay from commit history.
    assert git(checkout, 'write-tree') == before
    assert call(first, 'receipt', {'repository': 'notebook', 'receipt_id': made.json['operation_id']}).json['path'] == 'voice-latency.md'


def test_owner_edit_is_seen_and_never_silently_overwritten(nb):
    """Acceptance 3 and 8 (review B2): the owner's edit races a partner's save; a conflict copy, not an overwrite."""
    call, _, owner_edit, remote, _, _ = nb
    assert save(call, 'cos', 'pricing.md', 'Idea: flat price.').status_code == 200
    stale = call('mc', 'read', {'repository': 'notebook', 'path': 'pricing.md'}).json
    owner_edit('notebook/pricing.md', 'Idea: flat price.\nOwner: no, usage based.')
    seen = call('cos', 'read', {'repository': 'notebook', 'path': 'pricing.md'}).json
    assert 'usage based' in seen['content']                                   # partners see his change
    r = save(call, 'mc', 'pricing.md', 'Idea: flat price.\nMC: add a free tier.', stale['revision'])
    assert r.status_code == 200, r.json
    assert r.json['conflict_copy'] is True and r.json['intended_path'] == 'pricing.md'
    assert r.json['current_revision'] == seen['revision'] and 'Not overwritten' in r.json['notice']
    assert r.json['path'].startswith('pricing.conflict-mc-') and r.json['path'].endswith('.md')
    assert git(remote, 'show', 'main:notebook/pricing.md') == 'Idea: flat price.\nOwner: no, usage based.'
    assert git(remote, 'show', 'main:notebook/' + r.json['path']) == 'Idea: flat price.\nMC: add a free tier.'
    flagged = {e['path']: e['conflict_copy'] for e in call('cos', 'list', {'repository': 'notebook'}).json['entries']}
    assert flagged[r.json['path']] is True and flagged['pricing.md'] is False


def test_two_partners_racing_and_new_on_existing_file(nb):
    call, *_ = nb
    assert save(call, 'cos', 'idea.md', 'one').status_code == 200
    rev = call('cos', 'read', {'repository': 'notebook', 'path': 'idea.md'}).json['revision']
    assert save(call, 'cos', 'idea.md', 'cos two', rev).json['conflict_copy'] is False
    late = save(call, 'mc', 'idea.md', 'mc two', rev)
    assert late.json['conflict_copy'] is True and late.json['path'].startswith('idea.conflict-mc-')
    again = save(call, 'mc', 'idea.md', 'mc fresh start')                     # "new" but the file exists
    assert again.json['conflict_copy'] is True and again.json['your_revision'] == 'new'


def test_push_race_on_another_file_retries_on_the_new_head(nb, monkeypatch):
    call, _, owner_edit, remote, _, repo = nb
    original, raced = repo._git, []

    def racing(*args, **kwargs):
        if args[0] == 'push' and not raced:
            raced.append(1)
            owner_edit('notebook/unrelated.md', 'owner pushed first')         # the remote moves under the save
        return original(*args, **kwargs)
    monkeypatch.setattr(repo, '_git', racing)
    r = save(call, 'cos', 'race.md', 'partner words')
    assert r.status_code == 200 and r.json['conflict_copy'] is False, r.json
    assert git(remote, 'show', 'main:notebook/race.md') == 'partner words'
    assert git(remote, 'show', 'main:notebook/unrelated.md') == 'owner pushed first'


def test_lost_push_response_is_reconciled_not_repeated(nb, monkeypatch):
    call, _, _, remote, _, repo = nb
    original = repo._git

    def lost(*args, **kwargs):
        out = original(*args, **kwargs)
        if args[0] == 'push':
            raise PS.Unavailable('simulated_lost_response')
        return out
    monkeypatch.setattr(repo, '_git', lost)
    a = save(call, 'mc', 'lost.md', 'body')
    assert a.status_code == 200 and a.json['status'] == 'saved', a.json
    b = save(call, 'mc', 'lost.md', 'body')
    assert b.status_code == 200 and b.json['replayed'] is True
    assert count(remote) == 2


def test_unconfirmed_write_is_not_called_saved(nb, monkeypatch):
    call, _, _, remote, _, repo = nb
    original = repo._git

    def down(*args, **kwargs):
        if args[0] == 'push':
            raise PS.Unavailable('simulated_network_down')
        return original(*args, **kwargs)
    monkeypatch.setattr(repo, '_git', down)
    r = save(call, 'cos', 'offline.md', 'body')
    assert r.status_code == 503 and r.json['error'] == 'repository_outcome_unconfirmed' and r.json['operation_id']
    assert count(remote) == 1


@pytest.mark.parametrize('path', ['idea.md', 'idea/research.md', 'idea/sources/article.txt', 'idea/data.json', 'active.md'])
def test_filename_rule_allows(nb, path):
    call, *_ = nb
    assert save(call, 'cos', path, 'x').status_code == 200


@pytest.mark.parametrize('path', ['Idea.md', 'my idea.md', 'idea.txt', 'idea', 'a/b/c.md', 'a/sources/b/c.md', '../x.md',
                                  '/notebook/x.md', 'a//b.md', '.env', 'x.pem', 'INIT-2026-0001-x/README.md',
                                  'idea/initiative.json', 'idea.v2.md', '-idea.md'])
def test_filename_rule_refuses(nb, path):
    """Review B4: the writer, not the model, decides where files go."""
    call, _, _, remote, _, _ = nb
    r = save(call, 'cos', path, 'x')
    assert r.status_code == 422, (path, r.json)
    assert count(remote) == 1


def test_owner_named_files_can_be_continued(nb):
    call, _, owner_edit, remote, _, _ = nb
    owner_edit('notebook/Owner Draft.md', '# Owner draft\nfirst')
    read = call('mc', 'read', {'repository': 'notebook', 'path': 'Owner Draft.md'}).json
    assert read['exists'] and read['content'].startswith('# Owner draft')
    r = save(call, 'mc', 'Owner Draft.md', read['content'] + '\nMC adds', read['revision'])
    assert r.status_code == 200 and r.json['conflict_copy'] is False
    assert git(remote, 'show', 'main:notebook/Owner Draft.md').endswith('MC adds')


def test_list_is_newest_first_with_titles_and_the_optional_index(nb):
    """Acceptance 5: an optional index; nothing is imposed on other files."""
    call, *_ = nb
    assert call('cos', 'list', {'repository': 'notebook'}).json['index'] is None
    save(call, 'cos', 'older.md', '# Older thought\nbody')
    save(call, 'mc', 'newer.md', 'no heading at all')
    save(call, 'cos', 'active.md', '# Active\n- [Newer](newer.md)')
    listed = call('mc', 'list', {'repository': 'notebook'}).json
    assert [e['path'] for e in listed['entries']] == ['active.md', 'newer.md', 'older.md']
    titles = {e['path']: e['title'] for e in listed['entries']}
    assert titles == {'active.md': 'Active', 'newer.md': None, 'older.md': 'Older thought'}
    assert listed['index']['path'] == 'active.md' and all(e['changed_by'] for e in listed['entries'])
    assert call('mc', 'list', {'repository': 'notebook', 'query': 'old'}).json['total'] == 1


def test_notebook_stays_in_its_folder(nb):
    call, _, _, remote, _, _ = nb
    save(call, 'cos', 'idea.md', 'x')
    names = git(remote, 'ls-tree', '-r', '--name-only', 'main').splitlines()
    assert 'notebook/idea.md' in names and 'idea.md' not in names
    assert call('cos', 'read', {'repository': 'notebook', 'path': '../notes.txt'}).status_code == 422
    # The studio alias in the same repository keeps its own generic behaviour.
    assert call('cos', 'save', {'repository': 'studio', 'path': 'inbox/x.md', 'revision': 'new', 'content': 'x',
                                'source_event_id': 'SE-owner-cos'}).status_code == 200


def test_make_it_official_links_only_a_real_init(nb):
    """Acceptance 6: an INIT link must name an initiative Path A actually registered."""
    call, planning, owner_edit, remote, _, _ = nb
    assert save(call, 'cos', 'trip-planner.md', 'Idea: a trip planner.').status_code == 200
    rev = call('cos', 'read', {'repository': 'notebook', 'path': 'trip-planner.md'}).json['revision']
    early = save(call, 'cos', 'trip-planner.md', 'Idea: a trip planner.\nOfficial: INIT-2026-0012', rev)
    assert early.status_code == 422 and early.json['error'] == 'notebook_init_not_registered'
    # INIT-2026-0011 exists only as a folder with a draft README (no initiative.json): reserved, not registered.
    shaped = save(call, 'cos', 'trip-planner.md', 'Idea: a trip planner.\nOfficial: INIT-2026-0011', rev)
    assert shaped.status_code == 422 and shaped.json['error'] == 'notebook_init_not_registered'
    pending = save(call, 'cos', 'trip-planner.md', 'Idea: a trip planner.\nOfficial: requested, pending.', rev)
    assert pending.status_code == 200
    # Only on the owner's explicit ask: the Path A write, then the link.
    made = planning('cos', 'create', {'title': 'Trip planner', 'content': '# Trip planner\nFrom notebook/trip-planner.md',
                                      'source_event_id': 'SE-owner-cos'})
    assert made.status_code == 200, made.json
    iid = made.json['initiative_id']
    rev = call('cos', 'read', {'repository': 'notebook', 'path': 'trip-planner.md'}).json['revision']
    linked = save(call, 'cos', 'trip-planner.md', 'Idea: a trip planner.\nOfficial: ' + iid, rev)
    assert linked.status_code == 200 and linked.json['build_started'] is False, linked.json
    # An INIT reference the owner wrote himself never blocks a partner continuing his note.
    owner_edit('notebook/owner-links.md', 'See INIT-2026-0777 (owner typo).')
    read = call('mc', 'read', {'repository': 'notebook', 'path': 'owner-links.md'}).json
    assert save(call, 'mc', 'owner-links.md', read['content'] + '\nMC note.', read['revision']).status_code == 200


def test_init_link_unverifiable_without_planning(nb):
    _, _, _, _, _, repo = nb
    cat = TR.Catalogue({'notebook': {'repository': 'fixture/nb', 'purpose': 'x', 'private': True, 'write_mode': 'notebook',
                                     'transport': repo}}, principal=repo.principal, environment=repo.environment)
    with pytest.raises(PS.Refused, match='notebook_init_unverifiable'):
        cat.save({'repository': 'notebook', 'path': 'x.md', 'revision': 'new', 'content': 'INIT-2026-0001'},
                 opid='0' * 64, seat='cos', source={}, validate=lambda: None)


def test_notebook_must_be_private(nb):
    *_, repo = nb
    with pytest.raises(ValueError):
        TR.Catalogue({'notebook': {'repository': 'x/y', 'purpose': 'x', 'private': False, 'write_mode': 'notebook',
                                   'transport': repo}}, principal=repo.principal, environment=repo.environment)


@pytest.mark.parametrize('seat,source,scope', [('worker', 'SE-owner-cos', 'personal'), ('mc', 'SE-owner-cos', 'personal'),
                                               ('cos', 'SE-owner-cos', 'shared:build')])
def test_owner_request_seat_and_scope_still_gate(nb, seat, source, scope):
    call, _, _, remote, _, _ = nb
    r = call(seat, 'save', {'repository': 'notebook', 'path': 'x.md', 'revision': 'new', 'content': 'x',
                            'source_event_id': source}, scope)
    assert r.status_code == 403
    assert count(remote) == 1


def test_writer_checkout_refuses_a_plain_commit_but_writes_still_work(nb):
    """The writer's checkout shows every file as deleted by design; a plain commit there is refused."""
    call, _, _, remote, checkout, _ = nb
    hook = checkout / '.git' / 'hooks' / 'pre-commit'
    assert 'minimoi-writer-guard' in hook.read_text()
    r = subprocess.run(['git', '-C', str(checkout), '-c', 'user.name=x', '-c', 'user.email=x@localhost',
                        'commit', '--allow-empty', '-qm', 'oops'], capture_output=True, text=True)
    assert r.returncode != 0 and 'writer checkout' in r.stderr
    assert save(call, 'cos', 'after-guard.md', 'still saves').status_code == 200


@pytest.mark.parametrize('later', ['delete', 'edit'])
def test_committed_save_replays_its_receipt_after_the_owner_changes_the_file(nb, monkeypatch, tmp_path, later):
    """A lost reply, then the owner deletes or edits the file: the retry replays the original receipt."""
    call, _, owner_edit, remote, _, repo = nb
    owner_edit('notebook/Owner Draft.md', '# Owner draft')          # a name only the owner may create
    read = call('mc', 'read', {'repository': 'notebook', 'path': 'Owner Draft.md'}).json
    original = repo._git

    def lost(*args, **kwargs):
        out = original(*args, **kwargs)
        if args[0] == 'push':
            raise PS.Unavailable('simulated_lost_response')
        return out
    monkeypatch.setattr(repo, '_git', lost)
    args = ('mc', 'Owner Draft.md', '# Owner draft\nMC adds', read['revision'])
    first = save(call, *args)
    assert first.status_code == 200 and first.json['conflict_copy'] is False, first.json
    monkeypatch.setattr(repo, '_git', original)
    owner = tmp_path / 'owner'
    if later == 'delete':
        git(owner, 'pull', '-q', '--ff-only')
        git(owner, 'rm', '-q', 'notebook/Owner Draft.md')
        git(owner, '-c', 'user.name=Owner', '-c', 'user.email=owner@localhost', 'commit', '-qm', 'owner deletes')
        git(owner, 'push', '-q', 'origin', 'main')
    else:
        owner_edit('notebook/Owner Draft.md', '# Owner draft\nOwner rewrote it')
    commits = count(remote)
    retry = save(call, *args)
    assert retry.status_code == 200, retry.json
    assert retry.json['replayed'] is True and retry.json['operation_id'] == first.json['operation_id']
    assert retry.json['path'] == 'Owner Draft.md' and retry.json['conflict_copy'] is False
    assert count(remote) == commits                                 # nothing written again
