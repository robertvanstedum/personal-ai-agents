"""Synthetic CLI protocol only; no Claude binary, credentials or provider calls."""
import hashlib
import json
import sys
from pathlib import Path
import pytest
from core.mc_delegation_runner import cost, subscription, runner
from tests.mc_delegation_runner.test_host_runtime import (
    FakeAuthority, make_rt, mirror, _reap, run_pass,
)

@pytest.mark.parametrize('method',['none','oauth_token','api_key','api_key_helper','third_party',None])
def test_auth_never_switches_billing(method):
    with pytest.raises(ValueError):
        subscription.auth_status(json.dumps({'loggedIn':True,'authMethod':method}).encode())

@pytest.mark.parametrize('raw',[b'{}',b'[]',b'{"x":1,"x":2}',b'{"x":NaN}',b'noise\n{}',b'\xff',b'x'*16385])
def test_auth_protocol_refuses_malformed(raw):
    with pytest.raises((ValueError,UnicodeError)):
        subscription.auth_status(raw)

def test_auth_returns_no_account_data():
    assert subscription.auth_status(b'{"loggedIn":true,"authMethod":"claude.ai","email":"synthetic@example.invalid"}')=={'auth_method':'claude.ai','subscription_only':True}

def test_estimated_dollars_never_settle_subscription():
    out=subscription.terminal(b'{"type":"result","is_error":false,"subtype":"success","result":"answer","total_cost_usd":4.2}',0)
    assert out['usage_amount'] is None and out['children_stopped'] is False
    assert out['usage_unit']=='minutes' and 'total_cost_usd' not in out

@pytest.mark.parametrize('unit,cap',[('usd',1),('minutes',float('nan')),('minutes',31),('minutes',0),('minutes',True)])
def test_unit_adapter_refuses(unit,cap):
    with pytest.raises(ValueError): cost.ClaudeSubscriptionUnits().apply(subscription.argv('/opt/claude','research'),{},cap,unit)

def test_exact_research_argv_no_mutations_or_credentials():
    args=subscription.argv('/opt/claude','research')
    assert cost.ClaudeSubscriptionUnits().apply(args,{'HOME':'/home/executor'},1,'minutes')[0]==args
    for bad in (args+['--dangerously-skip-permissions'],['claude',*args[1:]]):
        with pytest.raises(ValueError): cost.ClaudeSubscriptionUnits().apply(bad,{},1,'minutes')
    with pytest.raises(ValueError): cost.ClaudeSubscriptionUnits().apply(args,{'ANTHROPIC_API_KEY':'synthetic'},1,'minutes')

def script(tmp_path,body):
    p=tmp_path/'synthetic-cli';p.write_text('#!'+sys.executable+'\n'+body);p.chmod(0o700);return p

def test_real_auth_subprocess_protocol(tmp_path):
    p=script(tmp_path,'print(\'{"loggedIn":true,"authMethod":"claude.ai"}\')\n')
    assert subscription.probe_auth(str(p),{})['subscription_only']

def test_real_auth_subprocess_output_bound(tmp_path):
    p=script(tmp_path,'print("x"*20000)\n')
    with pytest.raises(ValueError): subscription.probe_auth(str(p),{})

@pytest.mark.parametrize('body,expected',[
    ('print(\'{"type":"result","is_error":false,"subtype":"success","result":"synthetic answer","total_cost_usd":0.5}\')','interrupted'),
    ('print("not JSON")','failed'),
    ('print("x"*3000000)','output_limit'),
    ('import time;time.sleep(30)','timed_out'),
])
def test_synthetic_host_runtime_preserves_unknown(tmp_path,mirror,monkeypatch,body,expected):
    p=script(tmp_path,'import sys\nif sys.argv[1:]==["auth","status"]:\n print(\'{"loggedIn":true,"authMethod":"claude.ai"}\')\nelse:\n '+body+'\n')
    home=Path(__import__('os').environ['HOME']);home.mkdir(parents=True,exist_ok=True)
    (home/'.claude.json').write_text('{"oauthAccount":{"synthetic":true}}')
    monkeypatch.setattr(subscription,'invocation_qualified',lambda:True) # synthetic CLI only
    monkeypatch.setattr(subscription,'environment_ready',lambda env:None) # explicitly no Linux proof
    fake=FakeAuthority(mirror[1]);rid=fake.add('inspect README',route=subscription.ROUTE,unit='minutes',reserved=1,deadline_s=2 if expected=='timed_out' else 30)
    fake.items[rid]['env'].update(actor='claude-code',scope='research')
    rt=make_rt(tmp_path,mirror[0],fake,roles=['worker'],capabilities=['repo:personal-ai-agents','scope:research','actor:claude-code'],tools={'claude-code':{'path':str(p),'sha256':'sha256:'+hashlib.sha256(p.read_bytes()).hexdigest()}})
    rt.subscription_research=True
    popen=runner.subprocess.Popen
    def checked_spawn(args,*a,**kw):
        if args[1:]==['auth','status']:
            fields=rt.journal(rid+'-g1').notes('usage')[-1]['fields']
            assert fields['phase']=='auth_probe_started' and fields['amount'] is None
        if runner._BARRIER_V2 in args:
            notes=rt.journal(rid+'-g1').notes('usage')
            assert notes[-1]['fields']['phase']=='invocation_started'
            assert notes[-1]['fields']['amount'] is None
        return popen(args,*a,**kw)
    monkeypatch.setattr(runner.subprocess,'Popen',checked_spawn)
    out=run_pass(rt)
    assert out['state']==expected,repr(out)
    notes=rt.journal(rid+'-g1').notes('usage')
    assert any(n['fields'].get('phase')=='invocation_started' for n in notes)
    result=fake.items[rid]['result']
    assert result['usage']=={'amount':None,'unit':'minutes','children_stopped':False}
    # An attempted relaunch of the same owned claim must retain uncertainty.
    again=rt._launch(rt._claim(rid+'-g1'))
    assert again['code']==('envelope_deadline_invalid' if expected=='timed_out' else 'usage_unknown')
    assert rt._launch_usage(rid+'-g1') is None
    assert rt.journal(rid+'-g1').calls()[-1]['args']['usage']['amount'] is None


def test_invocation_gate_cannot_be_opened_by_environment(monkeypatch):
    monkeypatch.setenv("SUBSCRIPTION_QUALIFIED","true")
    assert subscription.invocation_qualified() is False


def test_executor_token_file_scope(tmp_path):
    from core.mc_delegation_runner.cli import _executor_token
    p=tmp_path/'token';p.write_text('x'*32);p.chmod(0o600)
    assert _executor_token(p)=='x'*32
    p.chmod(0o644)
    with pytest.raises(SystemExit): _executor_token(p)
    p.chmod(0o600)
    link=tmp_path/'link';link.symlink_to(p)
    with pytest.raises(OSError): _executor_token(link)
    p.write_text('x'*300)
    with pytest.raises(SystemExit): _executor_token(p)


def test_packaging_does_not_install_or_share_owner_auth():
    root=Path(__file__).resolve().parents[2]/'docker/agent-framework-executor'
    docker=(root/'Dockerfile').read_text()
    assert 'USER 65531:65531' in docker and 'vendor/claude' in docker
    assert all(x not in docker for x in ('pip install','apt-get','curl ','aws ','/root/.'))
    assert json.loads((root/'qualification.json').read_text())['state']=='BLOCKED'


def test_host_closed_gate_precedes_auth_and_model_spawn(tmp_path,mirror,monkeypatch):
    fake=FakeAuthority(mirror[1]);rid=fake.add('inspect',route=subscription.ROUTE,unit='minutes')
    fake.items[rid]['env'].update(actor='claude-code',scope='research')
    rt=make_rt(tmp_path,mirror[0],fake,roles=['worker'],capabilities=['repo:personal-ai-agents','scope:research','actor:claude-code'])
    rt.subscription_research=True
    def forbidden(*args,**kwargs): raise AssertionError('closed gate launched a subprocess')
    monkeypatch.setattr(subscription,'probe_auth',forbidden)
    monkeypatch.setattr(runner.subprocess,'Popen',forbidden)
    out=run_pass(rt)
    assert out['code']=='subscription_isolation_unqualified',out
    assert fake.items[rid]['result']['usage']=={'amount':0.0,'unit':'minutes','children_stopped':True}

@pytest.mark.parametrize('actor,usage,settled', [('claude-code',None,False),('claude-code',0,True),('fakework',None,True)])
def test_result_ack_cannot_settle_unknown_real_usage(actor,usage,settled):
    from types import SimpleNamespace
    rt=SimpleNamespace(_claim=lambda task:{'envelope':{'actor':actor}},
        _launch_usage=lambda task:usage,
        journal=lambda task:SimpleNamespace(calls=lambda:[{'kind':'result','mark':'applied','answer':{'state':'accepted'}}]))
    assert runner.HostRuntime._settled(rt,'task') is settled


@pytest.mark.parametrize('actor,change,code',[('codex',{},'cost_limit_unenforceable'),('codex',{'scope':'build'},'runner_not_capable'),
                                              ('claude-code',{'scope':'build'},'runner_not_capable')])
def test_a_refusal_before_any_start_reports_no_use(tmp_path,mirror,monkeypatch,actor,change,code):
    """Unknown use would hold the whole route until the owner lifts it."""
    fake=FakeAuthority(mirror[1]);rid=fake.add('inspect',route=subscription.ROUTE,unit='minutes')
    fake.items[rid]['env'].update(actor=actor,scope='research')
    rt=make_rt(tmp_path,mirror[0],fake,roles=['worker'],capabilities=['repo:personal-ai-agents','scope:research','scope:build','actor:'+actor])
    monkeypatch.setattr(runner.subprocess,'Popen',lambda *a,**k:(_ for _ in ()).throw(AssertionError('started')))
    if change:monkeypatch.setattr(type(rt.host),'scopes',lambda self:('other',))
    out=run_pass(rt)
    assert out['code']==code,out
    assert fake.items[rid]['result']['usage']=={'amount':0.0,'unit':'minutes','children_stopped':True}
