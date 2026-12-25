"""Isolated standby test. No external DSN, credential or live model."""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
from threading import Barrier

import pytest

from minimoi_portal.guild_ui.mc.turn_ledger import TurnLedger, LedgerUnavailable
from minimoi_portal.guild_ui.services import _turn_ledger

SQL = Path(__file__).resolve().parents[3] / "minimoi_portal/guild_ui/sql"


def test_gate(monkeypatch):
    for key in ["MINIMOI_SPLIT_ADMISSION","MC_RELAY_CHAT_PAIR"]:
        monkeypatch.delenv(key, raising=False)
    assert not _turn_ledger(lambda: None, None).pair
    monkeypatch.setenv("MC_RELAY_CHAT_PAIR","1")
    with pytest.raises(RuntimeError):
        _turn_ledger(lambda: None, None)
    monkeypatch.setenv("MINIMOI_SPLIT_ADMISSION","1")
    monkeypatch.setenv("MINIMOI_ENV","production")
    with pytest.raises(RuntimeError):
        _turn_ledger(lambda: None, None)


@pytest.mark.skipif(not os.getenv('PROBE_ROOT'), reason='disposable local cluster required')
def test_pair(monkeypatch):
    import psycopg2
    root = Path(os.environ["PROBE_ROOT"]).resolve()
    assert root.parent == Path('/private/tmp') and root.name.startswith("mm13pair.")
    url = f"host={root} dbname=mc_pair_test"
    conn = psycopg2.connect(url)
    conn.autocommit = True
    def sql(stmt, args=None):
        with conn.cursor() as cur:
            cur.execute(stmt, args)
            return cur.fetchall() if cur.description else None
    assert Path(sql("SHOW data_directory")[0][0]).resolve() == root/'data'
    sql("CREATE SCHEMA guild")
    for name in ['007_mc_turn_ledger.sql','009_mc_lead_review_lane.sql']:
        sql((SQL/name).read_text())
    up = (SQL/'chat_pair_trial.sql').read_text()
    down = (SQL/'chat_pair_trial_down.sql').read_text()
    legacy = TurnLedger(lambda: url)
    owner = "fixture"
    def turn(cid,key):
        return dict(principal=owner,conversation_id=cid,note_request_id=key,turn_request_id='turn-'+key)
    def refused(ddl):
        with pytest.raises(psycopg2.errors.RaiseException):
            sql(ddl)
        sql("ROLLBACK")
    for k,v in dict(MINIMOI_SPLIT_ADMISSION='1',MC_RELAY_CHAT_PAIR='1',MINIMOI_ROLE='standby',
                    MINIMOI_ENV='staging',MC_HELPER_RETURN='1',MINIMOI_MC_TOOLS_ENV='dev',
                    PARTNERSHIP_ENVIRONMENT='dev').items():
        monkeypatch.setenv(k,v)
    def worker():
        return _turn_ledger(lambda: url,None)
    a,b = worker(),worker()
    assert a.pair and b.pair
    with pytest.raises(LedgerUnavailable):
        a.status(owner)
    first = legacy.admit(**turn('a','before'))
    refused(up)
    assert legacy.finish(first.claim,'answered')
    sql(up)
    with pytest.raises(LedgerUnavailable):
        legacy.admit(**turn('b','stale'))
    with pytest.raises(LedgerUnavailable):
        TurnLedger(lambda:url,split=True).status(owner)
    def race(cids):
        start = Barrier(len(cids))
        def run(cid):
            start.wait(timeout=5)
            return worker().admit(**turn(cid,'request-'+cid))
        with ThreadPoolExecutor(len(cids)) as pool:
            return list(pool.map(run,cids))
    outcomes = race(['a','b','c'])
    assert sorted(x.result for x in outcomes)==['busy','claimed','claimed']
    x,y = [x for x in outcomes if x.claim]
    left,right = [r.entry['conversation_id'] for r in (x,y)]
    assert len(worker().status(owner)['running_chats'])==2
    assert b.admit(**turn(left,'request-'+left)).result=='running'
    with pytest.raises(ValueError):
        b.admit(**turn('different','request-'+left))
    refused(down)
    # Even a writer bypassing the application cannot claim a third slot.
    sql("SET minimoi.admission='chat_pair_v1'")
    def raw(cid, kind):
        sql("""INSERT INTO guild.mc_turn_ledger
            (principal,conversation_id,note_request_id,turn_request_id,kind,state,claim_token,lease_until)
            VALUES ('fixture',%s,'raw','rawturn',%s,'claimed','raw',now()+interval '5 minutes')""",(cid,kind))
    with pytest.raises(psycopg2.errors.UniqueViolation):
        raw('other','typed')
    assert a.finish(x.claim,'cancelled',{'status':'stopped','reason':'owner_stop_acknowledged'})
    assert not a.finish(x.claim,'answered')
    assert b.heartbeat(y.claim)
    assert a.admit(**turn(right,'same')).result=='busy'
    assert a.admit(**turn(left,'voice'),kind='voice').result=='busy'
    with pytest.raises(psycopg2.errors.UniqueViolation):
        raw('other','voice')
    with pytest.raises(psycopg2.errors.UniqueViolation):
        raw(right,'typed')
    held = b.enqueue(**turn(right,'held'),send_now=True)
    ready = a.enqueue(**turn(left,'ready'))
    assert a.status(owner)['ready_id']==ready.entry['id']
    assert a.claim_queued(owner,held.entry['id']).result=='busy'
    z = a.claim_queued(owner,ready.entry['id'])
    assert z.result=='claimed' and b.finish(y.claim,'answered')
    assert not b.finish(y.claim,'answered')
    assert a.finish(z.claim,'answered')
    assert b.finish(b.claim_queued(owner,held.entry['id']).claim,'answered')
    assert worker().admit(**turn(left,'request-'+left)).result=='done'
    v = a.admit(**turn(left,'voice'),kind='voice')
    assert v.result=='claimed' and b.admit(**turn(right,'aftervoice')).result=='busy'
    assert a.finish(v.claim,'answered')
    queued = a.enqueue(**turn('queued','priority'))
    assert not b.review_available(owner,'a')
    assert b.admit_service_review(principal=owner, conversation_id='a',
        source_note_request_id='before',operation_id='OB-wake-'+'a'*40).result=='queue_pending'
    assert a.finish(a.claim_queued(owner,queued.entry['id']).claim,'answered')
    sql(down)
    assert legacy.status(owner)['running'] is None
    with pytest.raises(LedgerUnavailable):
        b.status(owner)
    sql(up)
    # A restarted portal must retain both independent uncertain results.
    lost = race(['lost1','lost2'])
    assert all(r.claim for r in lost)
    sql("UPDATE guild.mc_turn_ledger SET lease_until=now()-interval '1 minute' WHERE state='claimed'")
    restarted = worker()
    assert len(restarted.status(owner)['released'])==2
    for r in lost:
        assert not a.finish(r.claim,'answered')
    for pending in (2,1):
        assert sql('SELECT count(*) FROM guild.mc_turn_barrier')==[(pending,)]
        pause = restarted.paused_entry(owner)
        assert restarted.admit(**turn('other','held-back')).result=='paused'
        assert restarted.continue_after(owner,pause['id'])['result']=='continued'
    refused(down)
    for cid in ['lost1','lost2']:
        result = b.admit(**turn(cid,'request-'+cid))
        assert result.result=='done' and result.entry['state']=='unknown'
    assert sql("SELECT count(*) FROM guild.mc_turn_ledger WHERE state='unknown'")==[(2,)]
    conn.close()
