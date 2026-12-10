"""Synthetic HTTP peer, NOT a LiteLLM binary or provider qualification."""
from contextlib import contextmanager
from datetime import datetime,timedelta,timezone
import json
import socketserver
import threading

from core.canonical_json import canonical_bytes,digest
from core.mc_delegation_dispatcher.paid_invocation import DispatchPermit
from services.agent_provider_broker.profile import Profile,GatewayBinding


def profile(port=12345,**kwargs):
    from services.agent_provider_broker.qualification import measured_transport_digest
    return Profile('synthetic-gateway','claude-haiku-5-5','synthetic-qualified','a'*64,
        datetime.now(timezone.utc)+timedelta(minutes=5),1000000,4096,'0.50','2.50',
        gateway=GatewayBinding('127.0.0.1',port,'1'*64,'2'*64,'3'*64,measured_transport_digest(),'0.10','0.50'),**kwargs)


def request(p):
    return {'model':p.model,'max_tokens':64,'messages':[{'role':'user','content':'Synthetic test only'}]}


def response(p,**changes):
    body={'id':'msg_fixture','type':'message','role':'assistant','model':p.model,
        'content':[{'type':'text','text':'Synthetic answer','citations':None}],
        'container':None,'stop_details':None,'stop_reason':'end_turn','stop_sequence':None,
        'usage':{'input_tokens':100,'output_tokens':5,'total_tokens':105,'cache_creation_input_tokens':0,
                 'cache_read_input_tokens':0,'service_tier':'standard','inference_geo':'global','speed':'standard',
                 'cache_creation':{'ephemeral_1h_input_tokens':0,'ephemeral_5m_input_tokens':0},
                 'server_tool_use':{'web_fetch_requests':0,'web_search_requests':0},
                 'output_tokens_details':{'thinking_tokens':0}}}
    body.update(changes)
    return json.dumps(body).encode()


def permit(p,ms=5000):
    from uuid import uuid4
    body=request(p)
    return DispatchPermit(str(uuid4()),p.fingerprint,digest(body),canonical_bytes(body),
        p.maximum_usd,datetime.now(timezone.utc)+timedelta(seconds=30),valid_for_ms=ms)


@contextmanager
def gateway(mode='ok',*,payload=None):
    class Peer(socketserver.ThreadingTCPServer):
        allow_reuse_address=True
        daemon_threads=True
    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            self.connection.settimeout(3)
            try:
                line=self.rfile.readline(16385)
                if not line:return
                fields={}
                while True:
                    line=self.rfile.readline(16385)
                    if line==b'\r\n':break
                    if not line:return
                    k,v=line.decode().split(':',1);fields[k.lower()]=v.strip()
                body=self.rfile.read(int(fields['content-length']))
                peer.requests.append((fields,json.loads(body)))
                if mode=='drop':return
                raw=payload if payload is not None else response(peer.profile)
                status='302 Found' if mode=='redirect' else ('429 Too Many Requests' if mode=='429' else ('500 Error' if mode=='500' else '200 OK'))
                headers={'Content-Type':'application/json','Content-Length':str(len(raw)),
                    'request-id':'req_fixture','x-minimoi-paid-image':peer.profile.gateway.image_digest}
                for name in ('operation','profile','request','config'):
                    headers['x-minimoi-paid-'+name]=fields['x-minimoi-paid-'+name]
                if mode=='wrong_identity':headers['x-minimoi-paid-config']='0'*64
                if mode=='chunked':headers['Transfer-Encoding']='chunked'
                if mode=='compressed':headers['Content-Encoding']='gzip'
                if mode=='oversized':headers['Content-Length']='1048577'
                if mode=='redirect':headers['Location']='http://127.0.0.1:1/forbidden'
                if mode=='missing_length':del headers['Content-Length']
                head='HTTP/1.1 '+status+'\r\n'+''.join(k+': '+v+'\r\n' for k,v in headers.items())
                if mode=='duplicate':head+='Content-Length: 0\r\n'
                self.wfile.write((head+'\r\n').encode());self.wfile.flush()
                if mode=='torn':self.wfile.write(raw[:5]);return
                if mode=='slow':peer.release.wait(2)
                self.wfile.write(raw);self.wfile.flush()
            except (OSError,ValueError,KeyError):pass
    peer=Peer(('127.0.0.1',0),Handler)
    peer.profile=profile(peer.server_address[1]);peer.requests=[];peer.release=threading.Event()
    thread=threading.Thread(target=peer.serve_forever,kwargs={'poll_interval':.01},daemon=True);thread.start()
    try:yield peer
    finally:
        peer.release.set();peer.shutdown();peer.server_close();thread.join(2)
