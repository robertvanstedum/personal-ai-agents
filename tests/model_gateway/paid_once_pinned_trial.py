"""Parent-operated offline trial, inside exact pinned image with --network=none.

Run from a disposable directory containing paid_once_guard.py and this file.
No live gateway config, keys, DB or provider are used. Synthetic custom auth
exercises guard isolation, not production virtual-key database qualification.
"""
import asyncio
from dataclasses import replace
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.metadata
import json
import os
from pathlib import Path
import sys
import tempfile
import threading


async def synthetic_auth(request, api_key):
    from fastapi import HTTPException
    from litellm.proxy._types import UserAPIKeyAuth
    key=request.headers.get('x-api-key')
    if key not in ('sk-synthetic-paid-trial','sk-synthetic-ordinary-trial'):
        raise HTTPException(401,'synthetic fixture key required')
    import paid_once_guard as guard
    paid=key=='sk-synthetic-paid-trial'
    return UserAPIKeyAuth(api_key='4'*64 if paid else '5'*64,
        models=[guard.ROUTE] if paid else ['ordinary'],
        allowed_routes=['/v1/messages'],request_route=request.url.path)


async def trial():
    import httpx
    import litellm
    from litellm.proxy import proxy_server as proxy
    import paid_once_guard as guard
    assert importlib.metadata.version('litellm')=='1.106.6'
    # Fail before doing anything on a host with non-loopback networking.
    names=set(os.listdir('/sys/class/net'))
    assert names=={'lo'},'requires isolated disposable container --network=none'
    state={'requests':[], 'mode':'ok'}
    class Upstream(BaseHTTPRequestHandler):
        def do_POST(self):
            length=int(self.headers.get('content-length','0'))
            assert 0<length<=guard.MAX_BODY
            body=json.loads(self.rfile.read(length))
            state['requests'].append(body)
            mode=state['mode']
            if mode=='drop':self.close_connection=True;return
            if mode=='signature':
                raw=json.dumps({'type':'error','error':{'type':'invalid_request_error',
                    'message':'Invalid signature in thinking block'}}).encode();status=400
            else:
                status=int(mode) if mode in ('429','500') else 302 if mode=='redirect' else 200
                raw=json.dumps({'id':'msg_synthetic','type':'message','role':'assistant',
                    'model':guard.MODEL,'content':[{'type':'text','text':'synthetic answer'}],
                    'stop_reason':'end_turn','stop_sequence':None,'usage':{
                    'input_tokens':100,'output_tokens':5,'cache_creation_input_tokens':0,
                    'cache_read_input_tokens':0,'service_tier':'standard'}}).encode()
            self.send_response(status)
            self.send_header('content-type','application/json')
            self.send_header('content-length',str(len(raw)))
            self.send_header('request-id','req-synthetic')
            if mode=='redirect':self.send_header('location','http://127.0.0.1:1/forbidden')
            self.end_headers()
            self.wfile.write(raw[:5] if mode=='torn' else raw)
            if mode=='torn':self.close_connection=True
        def log_message(self,*args):pass
    server=ThreadingHTTPServer(('127.0.0.1',0),Upstream)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    results=[]
    try:
        with tempfile.TemporaryDirectory(prefix='paid-once-trial-') as temp:
            config=Path(temp)/'config.yaml'
            config.write_text(f'''
model_list:
  - model_name: {guard.ROUTE}
    litellm_params:
      model: anthropic/{guard.MODEL}
      api_key: synthetic-not-a-provider-key
      api_base: http://127.0.0.1:{server.server_port}
      timeout: 3
    model_info:
      id: paid-once-trial
  - model_name: ordinary
    litellm_params:
      model: anthropic/{guard.MODEL}
      api_key: synthetic-not-a-provider-key
      api_base: http://127.0.0.1:{server.server_port}
      timeout: 3
router_settings:
  num_retries: 0
  timeout: 3
litellm_settings:
  drop_params: true
  callbacks:
    - paid_once_guard.paid_once_guard
general_settings:
  custom_auth: paid_once_pinned_trial.synthetic_auth
  disable_spend_logs: true
''')
            await proxy.initialize(config=str(config),request_timeout=3)
            policy=guard.Policy('1'*64,'2'*64,
                guard.fingerprint(guard.runtime_projection(proxy.llm_router,litellm.callbacks)),
                '4'*64,hashlib.sha256(Path(guard.__file__).read_bytes()).hexdigest(),
                upstream=f'http://127.0.0.1:{server.server_port}/v1/messages',mode='isolated-qualification')
            policy=replace(policy,config_digest=policy.measured_config())
            guard.paid_once_guard.policy=policy
            body={'model':guard.ROUTE,'messages':[{'role':'user','content':'synthetic test'}],
                  'max_tokens':64,**guard.OPTIONS}
            headers={'x-api-key':'sk-synthetic-paid-trial','anthropic-version':'2023-06-01',
                'x-minimoi-paid-operation':'op-trial','x-minimoi-paid-profile':'a'*64,
                'x-minimoi-paid-request':'b'*64,'x-minimoi-paid-config':policy.config_digest}
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=proxy.app),
                                         base_url='http://fixture',timeout=5) as client:
                for mode in ('ok','429','500','redirect','drop','torn','signature'):
                    state['mode']=mode;start=len(state['requests'])
                    response=await asyncio.wait_for(client.post('/v1/messages',json=body,headers=headers),10)
                    count=len(state['requests'])-start
                    row={'case':mode,'status':response.status_code,'upstream_requests':count}
                    if mode=='ok':
                        row['native_model']=response.json().get('model')
                        row['usage_keys']=sorted(response.json().get('usage',{}))
                        row['identity_complete']=all(response.headers.get(k)==v for k,v in headers.items()
                            if k.startswith('x-minimoi-paid-')) and response.headers.get('request-id')=='req-synthetic'
                        row['wire_exact']=count==1 and state['requests'][-1]=={**body,'model':guard.MODEL}
                        row['passed']=response.status_code==200 and row['wire_exact'] and row['identity_complete'] and row['native_model']==guard.MODEL
                    else:row['passed']=count==1 and response.status_code!=200
                    results.append(row)
                state['mode']='ok'
                for name, changed_body, changed_headers in (
                    ('wrong_key',body,{**headers,'x-api-key':'sk-synthetic-ordinary-trial'}),
                    ('wrong_config',body,{**headers,'x-minimoi-paid-config':'0'*64}),
                    ('wrong_route',{**body,'model':'ordinary'},headers),
                    ('tools',{**body,'tools':[]},headers)):
                    start=len(state['requests'])
                    response=await asyncio.wait_for(client.post('/v1/messages',json=changed_body,headers=changed_headers),10)
                    count=len(state['requests'])-start
                    results.append({'case':name,'status':response.status_code,'upstream_requests':count,
                                    'passed':count==0 and response.status_code!=200})
            return {'version':'1.106.6','network':'loopback-only',
                'guard_sha256':policy.guard_digest,'mode':'isolated-qualification',
                'production_virtual_key_qualification':False,'provider_qualification':False,
                'cases':results,'passed':all(r['passed'] for r in results)}
    finally:
        server.shutdown();server.server_close();thread.join(timeout=2)


if __name__=='__main__':
    result=asyncio.run(trial())
    Path('paid-once-trial-result.json').write_text(json.dumps(result,indent=2)+'\n')
    print('PAID_ONCE_RESULT='+json.dumps(result,separators=(',',':')))
    raise SystemExit(0 if result['passed'] else 1)
