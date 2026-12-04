"""No network: preserve pending obligations until a compatible route exists."""
from copy import deepcopy
from types import SimpleNamespace
import pytest
from core.lead_wake.transport import Port, configured_ports
from services.partnership_tasks.outbox import drain_once, DestinationUnreachable


def row(kind='task_terminal_status',state='pending'):
    return dict(operation_id='OB-publish-test',operation='publish_return',destination='lead_publication',
                packet=dict(kind=kind,lead='mc'),state=state,attempts=[],revision=1)


class Session:
    def __init__(self): self.calls=[]
    def post(self,url,**kw):
        self.calls.append((url,kw))
        return SimpleNamespace(status_code=200,json=lambda:dict(state='absent'))


def test_unconfigured_terminal_stays_pending_without_attempt_or_network(caplog):
    original=row();writes=[];session=Session()
    svc=SimpleNamespace(get=lambda *args:deepcopy(original),submit=lambda *args:writes.append(args))
    port=Port(read_outbox=lambda _:original,endpoints={'mc':('http://legacy','legacy-token')},
              channel='publication',session=session)
    assert drain_once(svc,'drainer',None,original['operation_id'],publication=port)=='pending'
    assert writes==[] and session.calls==[] and original['attempts']==[]
    assert 'destination_not_configured_for_kind' in caplog.text
    with pytest.raises(DestinationUnreachable):port.lookup(original['operation_id'],attempt=1)
    assert session.calls==[]


def test_kind_routing_uses_authoritative_row_for_send_and_lookup():
    current=row();session=Session()
    port=Port(read_outbox=lambda _:current,endpoints={'mc':('http://legacy','legacy-token')},
        terminal_endpoints={'mc':('http://terminal','terminal-token')},channel='publication',session=session)
    assert port.ready_for(current)
    port.deliver('OB-publish-test','digest',task_id='task',kind='helper_return_committed',attempt=1)
    port.lookup('OB-publish-test',attempt=1)
    assert all(c[0].startswith('http://terminal/') for c in session.calls)
    assert all(c[1]['headers']['Authorization']=='Bearer terminal-token' for c in session.calls)
    current['packet']['kind']='helper_return_committed'
    port.lookup('OB-publish-test',attempt=1)
    assert session.calls[-1][0].startswith('http://legacy/')
    current['packet']['kind']='unsupported'
    assert not port.ready_for(current)
    with pytest.raises(DestinationUnreachable):port.lookup('OB-publish-test',attempt=1)
    assert len(session.calls)==3


def test_wake_keeps_original_endpoint_and_terminal_configuration_is_explicit():
    reader=SimpleNamespace(get=lambda *_:row())
    env=dict(PARTNERSHIP_HELPER_RETURN_TRANSPORT='1',PARTNERSHIP_MC_RETURN_URL='http://mc',
        PARTNERSHIP_COS_RETURN_URL='http://cos',PARTNERSHIP_MC_RETURN_TOKEN_FILE='/mc-token',
        PARTNERSHIP_COS_RETURN_TOKEN_FILE='/cos-token')
    wake,pub=configured_ports(env,reader)
    assert wake.endpoints.keys()==pub.endpoints.keys() and not pub.ready_for(row())
    env['PARTNERSHIP_MC_TERMINAL_RETURN_URL']='http://terminal'
    with pytest.raises(ValueError):configured_ports(env,reader)
    env['PARTNERSHIP_MC_TERMINAL_RETURN_TOKEN_FILE']='/terminal-token'
    wake,pub=configured_ports(env,reader)
    assert wake.terminal_endpoints=={} and pub.ready_for(row())
    assert wake.endpoints['mc'][0]=='http://mc'
    other=row();other['packet']['lead']='cos'
    assert not pub.ready_for(other)


@pytest.mark.parametrize('state',['attempted','unknown'])
def test_removed_terminal_configuration_preserves_uncertainty(state):
    current=row(state=state);current['attempts']=[dict(observation='attempted')]
    recorded=[];session=Session()
    def submit(command,*_):
        observation=command['payload']['observation'];recorded.append(observation)
        current['state']=observation
        return dict(outcome='accepted')
    svc=SimpleNamespace(environment='dev',get=lambda *_:deepcopy(current),submit=submit)
    current['data_scope']='personal'
    port=Port(read_outbox=lambda _:current,endpoints={'mc':('http://legacy','legacy-token')},
        channel='publication',session=session)
    assert drain_once(svc,'drainer',None,current['operation_id'],publication=port)=='unknown'
    assert session.calls==[]
    assert recorded==(['unknown'] if state=='attempted' else [])
