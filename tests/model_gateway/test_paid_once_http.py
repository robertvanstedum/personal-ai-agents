"""Actual HTTPX against loopback only; no installed proxy/provider qualification."""
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
import time

import pytest

from services.model_gateway import paid_once_guard as g
from tests.model_gateway.test_paid_once_guard import setup,prepare,send


@pytest.fixture
def upstream():
    state={'mode':'ok','requests':[],'headers':[],'release':threading.Event()}
    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            try:
                body=json.loads(self.rfile.read(int(self.headers['content-length'])))
                state['requests'].append(body);state['headers'].append(dict(self.headers))
                mode=state['mode']
                if mode=='drop':self.close_connection=True;return
                status=int(mode) if mode in ('429','500') else 302 if mode=='redirect' else 200
                raw=b'{"fixture":true}'
                self.send_response(status)
                self.send_header('content-type','application/json')
                self.send_header('content-length',str(len(raw)))
                self.send_header('request-id','req-local')
                if mode=='gzip':self.send_header('content-encoding','gzip')
                if mode=='redirect':self.send_header('location','http://127.0.0.1:1/forbidden')
                self.end_headers()
                if mode=='slow':state['release'].wait(2)
                self.wfile.write(raw[:3] if mode=='torn' else raw)
                if mode=='torn':self.close_connection=True
            except (OSError,ValueError):pass
        def log_message(self,*args):pass
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    server.daemon_threads=True
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:yield server,state
    finally:
        state['release'].set();server.shutdown();server.server_close();thread.join(2)


def local_attempt(setup,server):
    guard,auth,data,_=setup
    p=replace(guard.policy,upstream=f'http://127.0.0.1:{server.server_port}/v1/messages',
              mode='isolated-qualification')
    guard.policy=replace(p,config_digest=p.measured_config())
    data['proxy_server_request']['headers']['x-minimoi-paid-config']=guard.policy.config_digest
    return prepare(guard,auth,data)


def test_real_httpx_sends_exact_native_body_and_identity_encoding(setup,upstream,monkeypatch):
    server,observed=upstream
    monkeypatch.setenv('HTTP_PROXY','http://127.0.0.1:1/forbidden')
    (client,state),context=local_attempt(setup,server)
    response=send(client,state,context)
    assert response.status_code==200 and response.json()=={'fixture':True}
    assert observed['requests']==[state.native_body]
    assert observed['headers'][0]['Accept-Encoding']=='identity'
    with pytest.raises(g.GuardRefused):send(client,state,context)
    assert len(observed['requests'])==1


@pytest.mark.parametrize('mode',['429','500','redirect','drop','torn','gzip','slow'])
def test_real_httpx_failure_or_redirect_never_resends(setup,upstream,mode):
    server,observed=upstream;observed['mode']=mode
    (client,state),context=local_attempt(setup,server)
    if mode=='slow':state.deadline=time.monotonic()+.1
    if mode in ('429','500','redirect'):
        response=send(client,state,context)
        assert response.status_code==({'redirect':302}.get(mode) or int(mode))
    else:
        with pytest.raises(g.GuardRefused):send(client,state,context)
    assert state.attempted and len(observed['requests'])==1
    with pytest.raises(g.GuardRefused):send(client,state,context)
    assert len(observed['requests'])==1
