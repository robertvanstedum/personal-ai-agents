"""Sealed-directory Planning snapshots. Synthetic Harbor initiative only."""
import json
from pathlib import Path

import pytest

from core.shared_files.planning_host import load_dir, reader
from core.shared_files.planning_sources import demo
from core.shared_files.turn_lookup import PlanningHit, PrivateTurn, bind_lookup
from tests.shared_files.test_resolver import case


def _write(root, views):
    root.mkdir(parents=True, exist_ok=True)
    for source, snap in views.items():
        payload = {
            'source': snap.source,
            'version': snap.version,
            'checked': snap.checked,
            'rows': [{'id': row.id, 'topic': row.topic, 'revision': row.revision} for row in snap.rows],
        }
        (root / f'{source}.json').write_text(json.dumps(payload))


def test_load_dir_round_trips_demo(tmp_path):
    root = tmp_path / 'sealed'
    views = demo()
    _write(root, views)
    loaded = load_dir(root)
    assert loaded['working'].rows[0].revision == '7'
    assert loaded['branch'].rows[0].revision == '4'
    assert loaded['published'].rows[0].id == 'kepler-recital'


def test_missing_published_is_unavailable_not_substituted(tmp_path):
    root = tmp_path / 'sealed'
    views = demo()
    _write(root, {'working': views['working'], 'branch': views['branch']})
    loaded = load_dir(root)
    assert loaded['published'] is None
    assert loaded['working'].rows[0].id == 'harbor-01'


def test_source_substitution_in_file_is_rejected(tmp_path):
    root = tmp_path / 'sealed'
    views = demo()
    _write(root, views)
    payload = json.loads((root / 'branch.json').read_text())
    payload['source'] = 'working'
    (root / 'branch.json').write_text(json.dumps(payload))
    with pytest.raises(ValueError):
        load_dir(root)


def test_symlink_escape_is_refused(tmp_path):
    root = (tmp_path / 'sealed').resolve()
    outside = tmp_path / 'outside.json'
    views = demo()
    _write(root, views)
    outside.write_text((root / 'working.json').read_text())
    (root / 'working.json').unlink()
    (root / 'working.json').symlink_to(outside)
    with pytest.raises(PermissionError):
        load_dir(root)


def test_relative_root_is_refused(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / 'sealed').mkdir()
    with pytest.raises(PermissionError):
        load_dir('sealed')


def test_host_reader_feeds_both_leads(case, tmp_path):
    adapter, _, _, contexts, restart, _ = case
    root = tmp_path / 'sealed'
    _write(root, demo())
    snaps = reader(root)
    mc_turn = PrivateTurn(contexts['MC'])
    lookup = bind_lookup(
        adapter, mc_turn, lambda: mc_turn, snapshots=snaps, clock=lambda: 2500.0, max_age=2000,
    )
    working, = lookup(planning='harbor-01', view='working')
    assert working == PlanningHit('working', 'harbor-working-5', '7', 2500.0, 'Harbor initiative pier ledger')
    cos_turn = PrivateTurn(contexts['CoS'])
    peer = bind_lookup(
        restart(), cos_turn, lambda: cos_turn, snapshots=snaps, clock=lambda: 2500.0, max_age=2000,
    )
    assert peer(planning='PIER LEDGER', view='working') == (working,)
    assert lookup(planning='harbor-01', view='published') == ()


def test_missing_view_is_unavailable_through_lookup(case, tmp_path):
    adapter, _, _, contexts, *_ = case
    root = tmp_path / 'sealed'
    views = demo()
    _write(root, {'working': views['working'], 'branch': views['branch']})
    snaps = reader(root)
    turn = PrivateTurn(contexts['MC'])
    lookup = bind_lookup(
        adapter, turn, lambda: turn, snapshots=snaps, clock=lambda: 2500.0, max_age=2000,
    )
    with pytest.raises(LookupError):
        lookup(planning='harbor-01', view='published')
    working, = lookup(planning='harbor-01', view='working')
    assert working.revision == '7'
