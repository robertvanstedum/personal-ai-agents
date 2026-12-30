"""The writer's copy with a hole in its history (issue 1061), with real Git on local folders; no network, no credential."""
import hashlib
import itertools
import json
import os
import subprocess
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from scripts.jobs import planning_health as host_job
from scripts.operations import provision_team_repositories as provision
from services.partnership_tasks import planning_health as PH
from services.partnership_tasks import planning_studio as PS

OPID = 'a' * 64
FAKE_TOKEN = 'synthetic-value-for-this-test'
WHO = ('-c', 'user.name=Fixture', '-c', 'user.email=fixture@localhost')


HOURS = itertools.count(1)


def git(p, *args, check=True):
    # Each commit an hour after the one before: with equal times, what a server leaves out depends on chance.
    at = f'{1_790_000_000 + 3600 * next(HOURS)} +0000'
    r = subprocess.run(['git', '-C', str(p), *WHO, *args], capture_output=True, text=True,
                       env={**os.environ, 'GIT_AUTHOR_DATE': at, 'GIT_COMMITTER_DATE': at})
    assert r.returncode == 0 or not check, r.stderr
    return r.stdout.strip() if check else r


def commit(p, name, text, message):
    path = p / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    git(p, 'add', '.')
    git(p, 'commit', '-qm', message)


class Copy:
    """A remote, and a writer's copy cut at the remote's fourth commit."""

    def __init__(self, tmp, monkeypatch):
        self.tmp, self.seed, self.remote, self.writer = tmp, tmp / 'seed', tmp / 'remote.git', tmp / 'writer'
        self.now = datetime(2026, 12, 30, tzinfo=timezone.utc)
        self.trace = tmp / 'trace'
        # A server that forgets where the client's copy is cut: it leaves out history it believes the client holds.
        hook = tmp / 'forgetful-server'
        hook.write_text("#!/bin/sh\nsed '/^--shallow /d' | \"$@\"\n")
        hook.chmod(0o755)
        self.config = tmp / 'gitconfig'
        self.config.write_text(f'[uploadpack]\n\tpackObjectsHook = {hook}\n[trace2]\n\teventTarget = {self.trace}\n'
                               '\tconfigParams = http.*\n')
        self.seed.mkdir()
        git(self.seed, 'init', '-q', '-b', 'main')
        commit(self.seed, 'initiatives/INIT-2026-0001-first/initiative.json',
               json.dumps({'initiative_id': 'INIT-2026-0001', 'title': 'First'}), 'one')
        for n in ('two', 'three', 'four'):
            commit(self.seed, 'notes.txt', n, n)
        subprocess.run(['git', 'clone', '-q', '--bare', str(self.seed), str(self.remote)], check=True)
        git(self.remote, 'config', 'uploadpack.allowFilter', 'true')
        git(self.remote, 'config', 'uploadpack.allowAnySHA1InWant', 'true')
        subprocess.run(['git', 'clone', '-q', '--depth', '1', '--filter=blob:none', '--no-checkout', '--branch', 'main',
                        'file://' + str(self.remote), str(self.writer)], check=True)
        monkeypatch.setenv('GIT_CONFIG_GLOBAL', str(self.config))       # from here on: the first copy was cut correctly
        token = tmp / 'token'
        token.write_text(FAKE_TOKEN)
        self.settings = {'checkout': str(self.writer), 'repository': 'example/planning', 'branch': 'main',
                         'principal': 'owner', 'environment': 'dev', 'token_file': str(token)}

    def repo(self):
        repo = PS.from_settings(self.settings, 'dev')
        repo.verify_private, repo.clock = (lambda: True), (lambda: self.now)
        return repo

    def older_line_arrives(self, *, fetched=True):
        """The remote merges a line that left main below the cut. ``fetched``: the writer has already taken it."""
        git(self.seed, 'checkout', '-q', '-b', 'older', 'HEAD~2')
        commit(self.seed, 'side.txt', 'side', f'side\n\nMiniMoi-Operation: {OPID}\nMiniMoi-Receipt: '
               + json.dumps({'status': 'saved', 'content_sha256': {'side.txt': hashlib.sha256(b'side').hexdigest()}}))
        git(self.seed, 'checkout', '-q', 'main')
        git(self.seed, 'merge', '-q', '-m', 'merge', 'older')
        git(self.seed, 'push', '-q', str(self.remote), 'main')
        if fetched:
            # Git's check of old tip against new would refuse here; a Git without that check takes the history.
            git(self.writer, '-c', 'fetch.showForcedUpdates=false', 'fetch', '-q', '--no-tags', 'origin',
                '+refs/heads/main:refs/remotes/origin/main')

    def pending(self, state='saved'):
        (self.writer / '.git/minimoi-planning-outcomes.json').write_text(json.dumps({OPID: {'state': state, 'sequence': 1}}))

    def note(self):
        return json.loads((self.writer / '.git' / PS.REPAIR_FILE).read_text())


@pytest.fixture
def copy(tmp_path, monkeypatch):
    return Copy(tmp_path, monkeypatch)


def counting(repo, answer=None):
    """Count the repairs; ``answer`` replaces the repair fetch."""
    real, repairs = repo._git, []

    def _git(*args, **kw):
        if '--refetch' in args:
            repairs.append(kw.get('timeout'))
            if answer:
                return answer()
        return real(*args, **kw)
    repo._git = _git
    return repairs


def test_the_fault_as_it_was_and_the_repair(copy):
    copy.older_line_arrives()
    copy.pending()
    walk = git(copy.writer, 'log', 'origin/main', '--format=%H', f'--grep=^MiniMoi-Operation: {OPID}$', check=False)
    assert walk.returncode == 128                       # what the writer ran before the fix, and stopped at
    assert 'Could not read' in walk.stderr and 'Failed to traverse parents of commit' in walk.stderr
    repo = copy.repo()
    repairs = counting(repo)
    assert repo.reconcile() == {'writer': 'ok', 'reconciliation': 'ok', 'unresolved': 0}
    assert repairs == [PS.REPAIR_S] and copy.note()['state'] == 'ok'
    assert not (copy.writer / '.git/shallow').exists()
    assert git(copy.writer, 'rev-list', '--count', 'origin/main') == '6'
    assert repo.reconcile()['writer'] == 'ok' and len(repairs) == 1


def test_a_fetch_that_meets_the_hole_is_repaired_too(copy):
    copy.older_line_arrives(fetched=False)
    copy.pending()
    repo = copy.repo()
    repairs = counting(repo)
    assert repo.reconcile()['writer'] == 'ok'           # a Git without that check stops at the walk instead
    assert len(repairs) == 1 and git(copy.writer, 'rev-list', '--count', 'origin/main') == '6'


@pytest.mark.parametrize('answer', ['refused', 'still_missing'])
def test_a_repair_that_does_not_help_runs_once_per_window(copy, answer):
    copy.older_line_arrives()
    copy.pending()

    def refused():
        raise PS.Unavailable('planning_git_failed')
    repo = copy.repo()
    repairs = counting(repo, refused if answer == 'refused' else lambda: b'')
    for _ in range(4):                                  # the five-minute runs
        with pytest.raises(PS.Unavailable) as caught:
            repo.reconcile()
        assert caught.value.args == ('planning_history_repair_failed',)
        copy.now += timedelta(minutes=5)
    assert len(repairs) == 1 and copy.note()['state'] == 'failed'
    assert (copy.writer / '.git/shallow').exists() == (answer == 'refused')     # a fetch that failed changed nothing
    copy.now += timedelta(seconds=PS.REPAIR_EVERY_S)
    with pytest.raises(PS.Unavailable):
        repo.reconcile()
    assert len(repairs) == 2


def test_a_repair_cut_off_by_a_restart_also_waits_for_the_window(copy):
    copy.older_line_arrives()
    copy.pending()
    repo = copy.repo()
    repo._note_repair('running')
    repairs = counting(repo)
    with pytest.raises(PS.Unavailable, match='planning_history_repair_failed'):
        repo.reconcile()
    assert not repairs


def test_the_lock_is_held_during_the_repair_and_others_are_told_at_once(copy):
    copy.older_line_arrives()
    copy.pending()
    repo, other, seen = copy.repo(), copy.repo(), []

    def meanwhile():
        for call in (lambda: other.receipt(OPID), lambda: other.read({}), other.reconcile):
            with pytest.raises(PS.Unavailable) as caught:
                call()
            seen.append(caught.value.args[0])
        raise PS.Unavailable('planning_git_failed')
    counting(repo, meanwhile)
    with pytest.raises(PS.Unavailable):
        repo.reconcile()
    assert seen == ['planning_history_repairing'] * 3


def test_a_request_never_starts_the_long_fetch(copy):
    copy.older_line_arrives()
    repo = copy.repo()
    repairs = counting(repo)
    with pytest.raises(PS.HistoryIncomplete, match='^planning_history_incomplete$'):
        repo.receipt(OPID)
    assert not repairs and not (copy.writer / '.git' / PS.REPAIR_FILE).exists()


def test_other_git_failures_are_not_repaired(copy):
    copy.pending()
    git(copy.writer, 'remote', 'set-url', 'origin', str(copy.tmp / 'nowhere'))
    repo = copy.repo()
    repairs = counting(repo)
    with pytest.raises(PS.Unavailable, match='^planning_git_failed$'):
        repo.reconcile()
    assert not repairs


def test_gits_words_never_leave(copy, capfd):
    copy.older_line_arrives()
    copy.pending()
    repo = copy.repo()
    counting(repo, lambda: b'')
    reply = PH.check(studio_from_config=lambda *a: repo, team_from_config=lambda *a: None, environ={})
    assert reply == {'writer': 'failed', 'reconciliation': 'failed', 'code': 'check_failed',
                     'stage': 'refresh', 'reason': 'repair_failed'}
    out = capfd.readouterr()
    assert 'Could not read' not in out.out + out.err


def test_the_fetch_git_starts_by_itself_carries_the_credential(copy):
    """Reading a file this copy does not hold makes Git start its own fetch; the setting must reach that process."""
    repo = copy.repo()
    head = repo._refresh()
    entry = repo._tree(head)['notes.txt']
    copy.trace.unlink()
    assert repo._blob(entry) == b'four'
    events = [json.loads(line) for line in copy.trace.read_text().splitlines()]
    fetches = {e['sid'] for e in events if e['event'] == 'start' and 'fetch' in e['argv']}
    carried = {e['sid'] for e in events if e['event'] == 'def_param' and e['param'].endswith('extraheader')
               and e['value'].startswith('AUTHORIZATION: basic ')}
    assert fetches and fetches <= carried


@pytest.mark.parametrize('error,reason', [('planning_history_incomplete', 'history_incomplete'),
                                          ('planning_history_repairing', 'repairing'),
                                          ('planning_history_repair_failed', 'repair_failed')])
def test_the_new_reasons_pass_both_sides_and_an_older_host_copy_drops_them(error, reason, monkeypatch):
    stage, said = PH.classify(PS.Unavailable(error))
    assert (stage, said) == ('refresh', reason)
    reply = json.dumps(PH.emit('failed', 'failed', 'check_failed', stage, said))
    probe = lambda: host_job.probe(runner=lambda *a, **k: SimpleNamespace(returncode=0, stdout=reply))  # noqa: E731
    assert probe()['reason'] == reason
    monkeypatch.setattr(host_job, 'REASONS', host_job.REASONS - {reason})
    assert probe() == {'writer': 'failed', 'reconciliation': 'failed', 'code': 'check_failed', 'stage': 'refresh'}


def test_both_sides_hold_the_same_words_and_the_runner_outwaits_a_repair():
    assert (PH.CODES, PH.STAGES, PH.REASONS) == (host_job.CODES, host_job.STAGES, host_job.REASONS)
    assert PH.CODES == {'checked', 'not_configured', 'check_failed'}        # an older host copy refuses any other code
    assert PS.REPAIR_S + PS.GIT_S < host_job.PROBE_S < 600                  # 600: stuck_after_s in the registry


def test_a_new_copy_holds_every_commit(tmp_path, monkeypatch):
    calls = []

    def run(cmd, *, env=None, timeout=180):
        calls.append(cmd)
        return b'synthetic'
    monkeypatch.setattr(provision, 'run', run)
    bindings = tmp_path / 'bindings.json'
    bindings.write_text(json.dumps([{'seat': s, 'origin': 'agent', 'environment': 'dev', 'principal': 'owner'}
                                    for s in ('cos', 'mc')]))
    provision.provision(SimpleNamespace(environment='dev', bindings=bindings, root=tmp_path / 'root',
                                        secrets=tmp_path / 'secrets', token_parameter='x'))
    clones = [c for c in calls if c[:2] == ['git', 'clone']]
    assert len(clones) == len(provision.REPOS)
    assert all('--depth' not in c and '--filter=blob:none' in c for c in clones)
