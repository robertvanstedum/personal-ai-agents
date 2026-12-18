from unittest.mock import Mock
import pytest
from core.agent_requests import ledger
from core.supervision.relay import Relay, ORIGIN
from minimoi_portal.guild_ui import work_threads as w,agent_ask


def test_staging_routes(tmp_path,monkeypatch):
    root=str(tmp_path)
    monkeypatch.setenv('MINIMOI_ENV','dev')
    def send(agent,seed):
        rid=ledger.request_id_for(seed)
        ledger.create_request(root,request_id=rid,frm='mc',to=agent,action='Review sample',origin=ORIGIN,conversation_id='c-123456789abc')
        return rid
    g=send('grok','old')
    assert Relay(root).pull()[0]['to']=='grok'
    ledger.arm(root,'grok')
    (tmp_path/'merge-runner.seen').touch()
    assert w.runner_ready(root)
    monkeypatch.setenv('MINIMOI_ENV','staging')
    monkeypatch.setenv('MINIMOI_WORK_THREADS','staging')
    assert not w.runner_ready(root)
    assert w.effect_claim(root) is None and w.lookup_next(root) is None
    assert not w.effect_start('work',1,2,'run','target')
    assert not Relay(root).pull()
    with pytest.raises(ledger.Refused):
        send('grok','new')
    svc=agent_ask.AskService(root)
    assert not svc.listening('grok')
    fail=svc.ask({'id':'c-123456789abc'},{'text':'Review'},'note',['grok'])[0]
    assert not fail['ok'] and 'disabled' in fail['error']
    send('codex','other')
    assert [d['to'] for d in Relay(root).pull()]==['codex']
    ledger.receipt(root,g,'grok')
    ledger.result(root,g,'grok','existing work')
    assert ledger.load(root,g)['closed']
    store=Mock()
    monkeypatch.setattr(w,'client',lambda:store)
    monkeypatch.setattr(w,'find',lambda *a:'work')
    monkeypatch.setattr(w,'_effects',lambda *a:[])
    assert 'refused' in w.decide(svc,'c','cmd',1,'digest',True)
    store.decide.assert_not_called()
    w.decide(svc,'c','cmd',1,'digest',False)
    store.decide.assert_called_once()
    w.effect_result('work',1,'attempt','held','late')
    store.finish.assert_called_once()
