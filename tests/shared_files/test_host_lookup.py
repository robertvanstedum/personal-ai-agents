from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest
from tests.cos.test_cos_binding import INST, RUN, USER, NotBound, clock, store
from tests.shared_files.test_resolver import case
import sqlite3
from functools import partial
import core.shared_files.host_lookup as host
from core.shared_files.host_lookup import mc
from core.shared_files.planning_sources import demo
from core.shared_files.turn_lookup import PlanningHit


@pytest.fixture(autouse=True)
def journal(tmp_path, monkeypatch):
    with_db = sqlite3.connect(tmp_path/'calls.db')
    calls = host.Calls(with_db)
    for fn in (host.cos_lookup, host.mc_lookup):
        monkeypatch.setitem(globals(),fn.__name__,partial(fn,calls=calls,deliver=lambda _, result:result))
    yield
    with_db.close()



def prepare(store, origin='owner', audience='chat', run=1):
    turn = f't{run}'
    assert store.record(turn, principal='fixture', origin=origin, scope='owner',
                        audience=audience, agent_entry='cos-agent-a', session_user=USER,
                        lifetime_s=60, owner_request_id='request', supersession_key='owner:chat',
                        source_ref={'conversation_id':'chat', 'turn_id':turn})
    assert store.attach_run(turn, RUN.format(run))
    return dict(run_id=RUN.format(run),tool_call_id='find',instance_id=INST,
                agent_id='cos-agent-a',session_user=USER)


def test_both(case, store, monkeypatch):
    adapter, _, _, _, restart, _ = case
    headers = prepare(store)
    args = dict(query='brief')
    hit, = cos_lookup(adapter, store, headers, lambda _: True, 1, args)
    with pytest.raises(PermissionError):
        cos_lookup(adapter,store,headers,lambda _:True,1,dict(reference=hit.reference))
    with pytest.raises(NotBound):
        cos_lookup(adapter, store, dict(headers,tool_call_id='extra'),lambda _:True,1,args)
    bound = mc.TurnBinding('fixture','dev','private-mc','note',3,4,
                           datetime.now(timezone.utc)+timedelta(seconds=90))
    live = Mock(return_value=bound)
    admit = Mock()
    monkeypatch.setattr(mc,'resolve',live)
    monkeypatch.setattr(mc,'admit',admit)
    seal = dict(agent_id='mc-chat',tool_call_id='find',session_key='agent:mc-chat:openai-user:guild-mc:'+'a'*32,
                allowed_agents={'mc-chat'},principal='fixture',environment='dev',run_id=RUN.format(2),instance_id=INST)
    assert mc_lookup(restart(),nullcontext,seal,lambda _:True,2,args)==(hit,)
    admit.assert_called_once()
    adapter.transport.on_download=lambda _: setattr(live,'return_value',replace(bound,generation=5))
    with pytest.raises(PermissionError):
        mc_lookup(adapter,nullcontext,dict(seal,tool_call_id='read'),lambda _:True,2,
                  dict(reference=hit.reference))


@pytest.mark.parametrize('change',['stop','successor','expired','policy','scheduler'])
def test_cos_delivery(case, store, clock, change):
    adapter = case[0]
    headers = prepare(store)
    permitted = [True]
    def policy(_):
        return permitted[0]
    hit, = cos_lookup(adapter,store,headers,policy,2,dict(query='brief'))
    def interrupt(_):
        if change=='stop': store.revoke('t1')
        if change=='successor': prepare(store,run=2)
        if change=='expired': clock.t+=61
        if change=='policy': permitted[0]=False
        if change=='scheduler': store.start_epoch('epoch-2')
    adapter.transport.on_download=interrupt
    with pytest.raises((PermissionError,NotBound)):
        cos_lookup(adapter,store,dict(headers,tool_call_id='read'),policy,2,
                   dict(reference=hit.reference))


@pytest.mark.parametrize('origin,audience',[('service:mc','chat'),('service:telegram','chat'),('owner','other')])
def test_private_origin(case, store, origin, audience):
    headers = prepare(store,origin,audience)
    with pytest.raises(PermissionError):
        cos_lookup(case[0],store,headers,lambda _:True,2,dict(query='brief'))


@pytest.mark.parametrize('limit',[0, True, float('nan'), 1.5])
def test_limits(case,store,limit):
    with pytest.raises(PermissionError):
        cos_lookup(case[0],store,prepare(store),lambda _:True,limit,dict(query='brief'))


def test_stop_before_handoff(case,store,monkeypatch):
    headers=prepare(store)
    original=store.hold_live
    delivery=Mock()
    def stop(*args,**kwargs):
        store.revoke('t1')
        return original(*args,**kwargs)
    monkeypatch.setattr(store,'hold_live',stop)
    with pytest.raises(NotBound):
        cos_lookup(case[0],store,headers,lambda _:True,1,dict(query='brief'),deliver=delivery)
    delivery.assert_not_called()


def _plan_host(views=None, now=2500.0, max_age=2000):
    snaps = views if views is not None else demo()
    return dict(snapshots=snaps.get, clock=lambda: now, max_age=max_age)


def test_planning_both_leads_host(case, store, monkeypatch):
    adapter, _, _, _, restart, _ = case
    headers = prepare(store)
    host = _plan_host()
    hit, = cos_lookup(adapter, store, headers, lambda _: True, 1,
                      dict(planning='harbor-01', view='working'), **host)
    assert hit == PlanningHit('working', 'harbor-working-5', '7', 2500.0, 'Harbor initiative pier ledger')
    with pytest.raises(PermissionError):
        cos_lookup(adapter, store, headers, lambda _: True, 1,
                   dict(planning='harbor-01', view='working'), **host)
    bound = mc.TurnBinding('fixture','dev','private-mc','note',3,4,
                           datetime.now(timezone.utc)+timedelta(seconds=90))
    live = Mock(return_value=bound)
    admit = Mock()
    monkeypatch.setattr(mc,'resolve',live)
    monkeypatch.setattr(mc,'admit',admit)
    seal = dict(agent_id='mc-chat',tool_call_id='find',session_key='agent:mc-chat:openai-user:guild-mc:'+'a'*32,
                allowed_agents={'mc-chat'},principal='fixture',environment='dev',run_id=RUN.format(2),instance_id=INST)
    found = mc_lookup(restart(), nullcontext, seal, lambda _: True, 2,
                      dict(planning='PIER LEDGER', view='working'), **host)
    assert found == (hit,)
    admit.assert_called_once()
    hits = mc_lookup(adapter, nullcontext, dict(seal, tool_call_id='branch'), lambda _: True, 2,
                     dict(planning='Harbor initiative', view='branch'), **host)
    assert tuple(item.revision for item in hits) == ('4',) + ('1',) * 34
    assert mc_lookup(adapter, nullcontext, dict(seal, tool_call_id='published'), lambda _: True, 2,
                     dict(planning='harbor-01', view='published'), **host) == ()


def test_planning_host_fail_closed_change_and_stop(case, store, monkeypatch):
    adapter = case[0]
    views = demo()
    headers = prepare(store)
    original = store.hold_live
    delivery = Mock()

    def mutate(*args, **kwargs):
        views['working'] = replace(views['working'], version='mutated')
        return original(*args, **kwargs)

    monkeypatch.setattr(store, 'hold_live', mutate)
    with pytest.raises(LookupError) as caught:
        cos_lookup(adapter, store, headers, lambda _: True, 1,
                   dict(planning='harbor-01', view='working'),
                   deliver=delivery, **_plan_host(views))
    assert 'harbor' not in str(caught.value).lower()
    assert 'mutated' not in str(caught.value).lower()
    delivery.assert_not_called()

    headers = prepare(store, run=2)
    monkeypatch.setattr(store, 'hold_live', original)
    delivery = Mock()

    def stop(*args, **kwargs):
        store.revoke('t2')
        return original(*args, **kwargs)

    monkeypatch.setattr(store, 'hold_live', stop)
    with pytest.raises(NotBound):
        cos_lookup(adapter, store, headers, lambda _: True, 1,
                   dict(planning='harbor-01', view='working'),
                   deliver=delivery, **_plan_host())
    delivery.assert_not_called()


@pytest.mark.parametrize('change', ['policy', 'public-origin'])
def test_planning_host_fail_closed_permission(case, store, change):
    adapter = case[0]
    if change == 'public-origin':
        headers = prepare(store, 'service:mc', 'chat')
        with pytest.raises(PermissionError):
            cos_lookup(adapter, store, headers, lambda _: True, 2,
                       dict(planning='harbor-01', view='working'), **_plan_host())
        return
    headers = prepare(store)
    permitted = [True]

    def policy(_):
        return permitted[0]

    cos_lookup(adapter, store, headers, policy, 2,
               dict(planning='kepler-recital', view='published'), **_plan_host())
    permitted[0] = False
    with pytest.raises(PermissionError):
        cos_lookup(adapter, store, dict(headers, tool_call_id='again'), policy, 2,
                   dict(planning='kepler-recital', view='published'), **_plan_host())



def test_lookups_at_the_same_moment_each_get_their_claim(tmp_path):
    # Production, 29 December: one lookup failed as "dedicated journal required" (hypothesis: it met another
    # lookup's open transaction on the one connection the host's worker threads share).
    import threading
    calls = host.Calls(sqlite3.connect(tmp_path / 'shared.sqlite', check_same_thread=False))
    failed, start = [], threading.Barrier(8)

    def worker(n):
        start.wait()
        for i in range(150):
            try:
                calls.claim('CoS', 'turn', f'{n}-{i}')
            except Exception as exc:                                   # noqa: BLE001 - any failure is the finding
                failed.append(repr(exc))
    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not failed, failed[:3]
    assert calls.db.execute('SELECT count(*) FROM lookup_calls').fetchone()[0] == 8 * 150
    with pytest.raises(PermissionError):                               # a replay is still refused
        calls.claim('CoS', 'turn', '0-0')
