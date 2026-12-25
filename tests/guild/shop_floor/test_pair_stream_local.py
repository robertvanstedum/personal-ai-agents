"""API -> disposable ledger -> real relay -> synthetic upstream. No external access."""
from pathlib import Path
import os
import json
import subprocess

import pytest
from floor_helpers import load_portal, write_headers
from floor_db_helpers import floor_db, floored
from test_mc_streaming import (streaming, _fresh_dispatch_state, _no_busy_wait_by_default,
    _stream, _events, _wait_idle, API)
from test_mc_turns import _keep, RELAY_TOKEN
from test_mc_turn_ledger_routes import _ledger_on
from test_mc_routes import _new_conv
from minimoi_portal.guild_ui.mc.turn_ledger import TurnLedger

@pytest.mark.skipif(not os.getenv("PROBE_ROOT"), reason="local PostgreSQL only")
def test_stream_pair(streaming):
    import requests
    root = Path(os.environ["PROBE_ROOT"]).resolve()
    assert root.parent == Path('/private/tmp') and root.name.startswith('mm13pair.')
    url = f"host={root} dbname=mc_pair_test"
    ledger = TurnLedger(lambda:url, split=True, pair=True)
    _ledger_on(streaming,ledger)
    runtime = streaming.extra['services'].mc
    client = streaming.owner()
    token = streaming.csrf(client)
    a,b = [_new_conv(client,token) for _ in range(2)]
    assert a!=b
    def ask(cid,i):
        note = _keep(client,token,'synthetic question '+str(i),conversation_id=cid)
        return _stream(client,token,note['request_id'],request_id='chatpair-'+str(i)*20,conversation_id=cid)
    env = dict(PATH=os.environ['PATH'],MC_RELAY_TOKEN=RELAY_TOKEN,MC_RELAY_CHAT_PAIR='1',
               MINIMOI_SPLIT_ADMISSION='1',MINIMOI_ENV='staging',MINIMOI_ROLE='standby',
               MC_RELAY_DEADLINE_MS='16000',MC_RELAY_IDLE_MS='12000')
    with subprocess.Popen(['node','relay_fixture.mjs'],env=env,stdout=subprocess.PIPE,text=True) as proc:
        try:
            port = int(proc.stdout.readline())
            runtime.url = f'http://127.0.0.1:{port}/v1'
            session = requests.Session()
            session.trust_env = False
            runtime._post = session.post
            runtime.chat_model = 'openclaw/mc-chat'
            first = ask(a,1)
            assert first.status_code==200, first.get_json()
            stream = iter(first.response)
            turn_id = json.loads(next(stream))['turn_id']
            delta = json.loads(next(stream))
            assert delta['t']=='delta',delta
            for i in (2,3):
                other = ask(b,i)
                assert other.status_code==200,other.get_json()
                result = _events(other)
                assert result[-1]['t']=='done',result
                assert 'REPLY_'+str(i) in str(result) and 'REPLY_1' not in str(result)
            still_running = client.get(f'{API}/mc/turns/ledger').get_json()['running_chats']
            assert [row['conversation_id'] for row in still_running]==[a]
            assert 'turn_request_id' not in still_running[0]
            second = ask(b,4)
            assert second.status_code==200
            other_stream = iter(second.response)
            assert json.loads(next(other_stream))['t']=='ack'
            assert json.loads(next(other_stream))['text']=='REPLY_4'
            active = client.get(f'{API}/mc/turns/ledger').get_json()['running_chats']
            assert {row['conversation_id'] for row in active}=={a,b}
            assert ask(b,5).status_code==409
            stop = client.post(f'{API}/mc/turns/{turn_id}/stop',json={},headers=write_headers(token))
            assert stop.status_code==200
            stopped = json.loads(list(stream)[-1])
            assert stopped['status']=='stopped' and stopped['stop_acknowledged'] is True
            completed = json.loads(list(other_stream)[-1])
            assert completed['status']=='answered' and completed['reply_note']['text']=='REPLY_4'
            _wait_idle()
            assert not client.get(f'{API}/mc/turns/ledger').get_json()['running_chats']
        finally:
            proc.terminate()
