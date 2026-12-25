from dataclasses import replace
from math import inf, nan

import pytest

from core.shared_files.planning_sources import demo
from tests.shared_files.test_resolver import case
from core.shared_files.turn_lookup import PlanningHit, PrivateTurn, bind_lookup


def test_shared_reference_independent_turns(case):
    adapter, _, _, contexts, restart, clock = case
    turns = {lead: PrivateTurn(ctx) for lead, ctx in contexts.items()}
    mc = bind_lookup(adapter, turns['MC'], lambda: turns['MC'])
    cos = bind_lookup(restart(), turns['CoS'], lambda: turns['CoS'])
    hit, = mc(query='9001')
    assert cos(query='brief') == (hit,)
    assert hit.checked_utc_epoch == clock[0] and 'Synthetic' in hit.source
    assert mc(reference=hit.reference) == b'one'
    turns['MC'] = None
    with pytest.raises(PermissionError):
        mc(reference=hit.reference)
    assert cos(reference=hit.reference) == b'one'


@pytest.mark.parametrize('lead', ['MC', 'CoS'])
@pytest.mark.parametrize('during', [False, True])
def test_same_chat_successor_cannot_inherit_lookup(case, lead, during):
    adapter, _, _, contexts, *_ = case
    turn = PrivateTurn(contexts[lead])
    lookup = bind_lookup(adapter, turn, lambda: turn)
    hit, = lookup(query='brief')

    def advance(_):
        nonlocal turn
        turn = PrivateTurn(contexts[lead])

    if during:
        adapter.transport.on_download = advance
    else:
        advance(None)
    with pytest.raises(PermissionError):
        lookup(reference=hit.reference)
    adapter.transport.on_download = None
    assert bind_lookup(adapter, turn, lambda: turn)(query='brief') == (hit,)


def test_no_authority_or_mutation_arguments(case):
    adapter, _, _, contexts, *_ = case
    turn = PrivateTurn(contexts['MC'])
    lookup = bind_lookup(adapter, turn, lambda: turn)
    for key in ('actor', 'chat', 'owner', 'turn', 'workspace', 'write', 'purpose'):
        with pytest.raises(TypeError):
            lookup(query='brief', **{key: 'forged'})
    with pytest.raises(ValueError):
        lookup(query='brief', reference='ref')
    with pytest.raises(ValueError):
        lookup()
    for ctx in (replace(turn.context, private=False), replace(turn.context, chat=' ')):
        bad = PrivateTurn(ctx)
        with pytest.raises(PermissionError):
            bind_lookup(adapter, bad, lambda: bad)


def _reader(views=None):
    return (views if views is not None else demo()).get


def _planning_bind(adapter, context, snapshots=None, now=2500.0, max_age=2000):
    turn = PrivateTurn(context)
    return bind_lookup(
        adapter, turn, lambda: turn,
        snapshots=_reader() if snapshots is None else snapshots,
        clock=lambda: now, max_age=max_age,
    ), turn


@pytest.mark.parametrize('lead', ['MC', 'CoS'])
def test_planning_both_leads_deterministic_match(case, lead):
    adapter, _, _, contexts, restart, _ = case
    other = 'CoS' if lead == 'MC' else 'MC'
    lookup, _ = _planning_bind(adapter, contexts[lead])
    peer, _ = _planning_bind(restart(), contexts[other])
    working, = lookup(planning='harbor-01', view='working')
    assert working == PlanningHit('working', 'harbor-working-5', '7', 2500.0, 'Harbor initiative pier ledger')
    assert peer(planning='PIER LEDGER', view='working') == (working,)
    branch, = lookup(planning='harbor-01', view='branch')
    assert branch == PlanningHit('branch', 'harbor-branch-2', '4', 2000.0, 'Harbor initiative pier ledger')
    assert lookup(planning='harbor-01', view='published') == ()
    hits = lookup(planning='Harbor initiative', view='branch')
    assert tuple(hit.revision for hit in hits) == ('4',) + ('1',) * 34
    assert all(hit.source == 'branch' and hit.version == 'harbor-branch-2' and hit.checked == 2000.0
               for hit in hits)
    assert lookup(query='brief')[0].relative_path.endswith('Brief.md')


@pytest.mark.parametrize('lead', ['MC', 'CoS'])
def test_planning_fail_closed_changes(case, lead):
    adapter, _, _, contexts, *_ = case
    views = demo()
    seen = [0]

    def snapshots(source):
        seen[0] += 1
        snap = views[source]
        if seen[0] > 1:
            return replace(snap, version='mutated')
        return snap

    lookup, _ = _planning_bind(adapter, contexts[lead], snapshots=snapshots)
    with pytest.raises(LookupError) as caught:
        lookup(planning='harbor-01', view='working')
    assert 'harbor' not in str(caught.value).lower()
    assert 'mutated' not in str(caught.value).lower()

    turn = PrivateTurn(contexts[lead])

    def revoke(_source):
        nonlocal turn
        turn = None
        return views['working']

    live = bind_lookup(
        adapter, turn, lambda: turn, snapshots=revoke, clock=lambda: 2500.0, max_age=2000,
    )
    with pytest.raises(PermissionError):
        live(planning='harbor-01', view='working')


def test_planning_fail_closed_stale_future_and_unconfigured(case):
    adapter, _, _, contexts, *_ = case
    with pytest.raises(LookupError):
        _planning_bind(adapter, contexts['CoS'], now=2800.0, max_age=300)[0](
            planning='harbor-01', view='working')
    with pytest.raises(LookupError):
        _planning_bind(adapter, contexts['CoS'], now=2499.0, max_age=2000)[0](
            planning='harbor-01', view='working')
    turn = PrivateTurn(contexts['MC'])
    lookup = bind_lookup(adapter, turn, lambda: turn)
    with pytest.raises(PermissionError):
        lookup(planning='harbor-01', view='working')


def test_planning_rejects_invalid_ambiguous_and_public(case):
    adapter, _, _, contexts, *_ = case
    lookup, _ = _planning_bind(adapter, contexts['MC'])
    with pytest.raises(ValueError):
        lookup(planning='harbor-01')
    with pytest.raises(ValueError):
        lookup(view='working')
    with pytest.raises(ValueError):
        lookup(query='brief', planning='harbor-01', view='working')
    with pytest.raises(ValueError):
        lookup(planning='harbor-01', view='archive')
    with pytest.raises(ValueError):
        lookup(planning='harbor-01', view='Working')
    with pytest.raises(ValueError):
        lookup(planning='  ', view='working')
    assert lookup(planning='harbor-01', view='published') == ()
    public = PrivateTurn(replace(contexts['MC'], private=False))
    with pytest.raises(PermissionError):
        bind_lookup(
            adapter, public, lambda: public,
            snapshots=_reader(), clock=lambda: 2500.0, max_age=2000,
        )
    lookup, _ = _planning_bind(adapter, contexts['CoS'], snapshots=lambda _source: demo()['working'])
    with pytest.raises(ValueError):
        lookup(planning='harbor-01', view='branch')
    for bad_age in (0, -1, nan, inf, True):
        with pytest.raises(PermissionError):
            _planning_bind(adapter, contexts['MC'], max_age=bad_age)[0](
                planning='harbor-01', view='working')
    with pytest.raises(LookupError) as caught:
        _planning_bind(adapter, contexts['MC'], snapshots=lambda _source: None)[0](
            planning='harbor-01', view='working')
    assert 'harbor' not in str(caught.value).lower()
