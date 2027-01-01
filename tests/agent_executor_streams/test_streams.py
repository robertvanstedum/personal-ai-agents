import base64
import json
import os
from pathlib import Path
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
from types import SimpleNamespace

import pytest
from services.agent_executor_streams import wire,rpc
from services.agent_executor_streams.authority import digest
from services.agent_executor_streams.journal import Journal
from services.agent_executor_streams.service import Service

CLI='a'*64;TOOLS='b'*64

def frame(channel,data):return bytes([channel,0,0,0])+len(data).to_bytes(4,'big')+data

def wait_for(fn,timeout=2):
    end=time.monotonic()+timeout
    while time.monotonic()<end:
        if fn():return
        time.sleep(.005)
    raise AssertionError('bounded fixture timeout')

class FakeAuthority:
    """Synthetic only, never an installed composition."""
    def __init__(self,root):
        self.stopped=False;self.exited_ok=True;self.peer_ok=True;self.calls=[]
        self.plans={cid:dict(role=role,uid=os.getuid()) for cid,role in ((CLI,'cli'),(TOOLS,'tools'))}
        relay=root/'bridge';relay.mkdir(mode=0o755,exist_ok=True)
        brief=root/'brief'
        if not brief.exists():brief.write_text('');brief.chmod(0o444)
        self.resolved={cid:SimpleNamespace(plan=p,relay_directory=str(relay),brief_file=str(brief)) for cid,p in self.plans.items()}
        self.row={'intent':{'output_limit_bytes':wire.OUTPUT,'brief':'synthetic brief'},'roles':{'tools':{'id':TOOLS}}}
    def pin(self,cid,deadline):return digest(self.plans[cid])
    def resolve(self,cid,pin,deadline,execute=False):
        wire.remaining(deadline);wire.need(cid in self.plans and pin==self.pin(cid,deadline))
        wire.need(not (execute and self.stopped));return self.row,{'start':True,'started':False},self.resolved[cid]
    def created(self,*args):pass
    def exited(self,*args):wire.need(self.exited_ok)
    def bridge_peer(self,*args):wire.need(self.peer_ok and not self.stopped)

class FakeAttach:
    def __init__(self):self.calls=[];self.peers={};self.fail=False
    def open(self,cid,deadline):
        self.calls.append(cid)
        if self.fail:raise OSError('synthetic lost handshake')
        a,b=socket.socketpair();a.setblocking(False);b.settimeout(2);self.peers[cid]=b;return a,b''

@pytest.fixture
def tmp_path():
    """A short private directory in place of pytest's own, for this file only.

    A Unix socket path may be about 104 bytes on macOS and 108 on Linux, and pytest's directory on a Mac is longer
    than that before the socket's name is added. Resolved, because the custodian opens every path component without
    following links and /tmp is a link on a Mac. Created 0700 and removed after the test, as pytest's is."""
    path=Path(os.path.realpath(tempfile.mkdtemp(prefix='aes-',dir='/tmp')))
    try:yield path
    finally:shutil.rmtree(path,ignore_errors=True)

@pytest.fixture
def service(tmp_path,monkeypatch):
    root=tmp_path/'physical';root.mkdir(mode=0o700)
    auth=FakeAuthority(tmp_path);attach=FakeAttach();journal=Journal(str(root),'boot')
    svc=Service(authority=auth,attach=attach,journal=journal,boot='boot')
    # Native macOS runner is not root. Retain a fixture-only writable descriptor
    # to simulate root opening its 0444 placeholder, without changing mode/inode.
    path=Path(auth.resolved[CLI].brief_file);path.chmod(0o600)
    writable=os.open(path,os.O_WRONLY);path.chmod(0o444)
    from services.agent_executor_streams import service as module
    real=os.open
    def opened(name,flags,*args,**kwargs):
        if name=='brief' and flags & os.O_WRONLY:return os.dup(writable)
        return real(name,flags,*args,**kwargs)
    monkeypatch.setattr(module,'os',SimpleNamespace(**{**vars(os),'open':opened}))
    from services.agent_executor_streams import custody
    monkeypatch.setattr(custody,'os',SimpleNamespace(**{**vars(os),'chown':lambda path,uid,gid:None}))
    yield svc
    svc.close();os.close(writable)
    for sock in attach.peers.values():sock.close()

def call(svc,method,cid=TOOLS,**args):
    return svc.dispatch(method,cid,svc.authority.pin(cid,0),args,time.monotonic()+2)

def wait_status(svc,want,cid=TOOLS):
    """Poll status until one that was answered satisfies `want`, inside wait_for's own bound.

    The custodian refuses a status call that cannot take the session's lock within 0.1 s (RUNTIME_CONTRACT.md: lock
    loss denies health), and the worker holds that lock while it writes the journal durably. A poll that lands on a
    slow write is therefore refused. A refusal is no answer yet and is never taken for the state waited for, so the
    wait still fails unless the custodian itself reports that state in time."""
    def answered():
        try:return want(call(svc,'status',cid))
        except wire.Unavailable:return False
    wait_for(answered)

def prepared_pair(svc):
    call(svc,'prepare');call(svc,'submit_brief',CLI,brief='synthetic brief');call(svc,'prepare',CLI)

@pytest.mark.parametrize('split',range(1,9))
def test_multiplex_every_header_split(split):
    out=[];p=wire.Multiplex(lambda c,b:out.append((c,b)));data=frame(1,b'abc')+frame(2,b'def')
    for i in range(0,len(data),split):p.feed(data[i:i+split])
    p.eof();assert b''.join(b for c,b in out if c==1)==b'abc';assert b''.join(b for c,b in out if c==2)==b'def'

@pytest.mark.parametrize('data',[frame(0,b'a'),b'\x01\x01'+b'\0'*6,b'\x03'+b'\0'*7])
def test_invalid_multiplex_header(data):
    with pytest.raises(wire.Unavailable):wire.Multiplex(lambda *_:None).feed(data)

def test_huge_frame_incremental_and_partial_eof():
    out=[];p=wire.Multiplex(lambda c,b:out.append(b));p.feed(b'\x01\0\0\0\xff\xff\xff\xff'+b'x')
    assert out==[b'x'] and len(p.header)==0
    with pytest.raises(wire.Unavailable):p.eof()

@pytest.mark.parametrize('raw',[b'{"x":1,"x":2}',b'{"x":NaN}',b'\xff'])
def test_strict_control_json(raw):
    with pytest.raises(wire.Unavailable):wire.decode(raw)

def test_wire_bounds_and_partial_deadline():
    a,b=socket.socketpair()
    try:
        b.sendall((wire.REQUEST+1).to_bytes(4,'big'))
        with pytest.raises(wire.Unavailable):wire.receive(a,wire.REQUEST,time.monotonic()+.1)
        b.sendall(b'\0')
        start=time.monotonic()
        with pytest.raises((TimeoutError,wire.Unavailable)):wire.receive(a,wire.REQUEST,start+.04)
        assert time.monotonic()-start<.2
    finally:a.close();b.close()

def test_prepare_once_no_reattach_and_capture_before_ack(service):
    call(service,'prepare');s=call(service,'status')
    assert s['prepared'] and s['from_start'] and s['healthy']
    with pytest.raises(wire.Unavailable):call(service,'prepare')
    assert service.attach.calls==[TOOLS]

def test_lost_attach_is_irreversible(service):
    service.attach.fail=True
    with pytest.raises(OSError):call(service,'prepare')
    service.attach.fail=False
    with pytest.raises(wire.Unavailable):call(service,'prepare')
    assert not call(service,'status')['healthy'] and service.attach.calls==[TOOLS]

def test_spool_existing_exact_immutable_identity(service):
    call(service,'submit_brief',CLI,brief='synthetic brief');call(service,'submit_brief',CLI,brief='synthetic brief')
    original=service.journal.load(CLI)['spool']
    with pytest.raises(wire.Unavailable):call(service,'submit_brief',CLI,brief='different')
    path=Path(service.authority.resolved[CLI].brief_file);path.unlink();path.write_text('synthetic brief');path.chmod(0o444)
    with pytest.raises(wire.Unavailable):call(service,'submit_brief',CLI,brief='synthetic brief')
    assert service.journal.load(CLI)['spool']==original

def test_symlink_spool_refused(service,tmp_path):
    path=Path(service.authority.resolved[CLI].brief_file);path.unlink();other=tmp_path/'other';other.write_text('synthetic brief');path.symlink_to(other)
    with pytest.raises(OSError):call(service,'submit_brief',CLI,brief='synthetic brief')

def test_full_two_mebibyte_capture_and_separate_tools_stderr(service):
    prepared_pair(service);peer=service.attach.peers[CLI];out=b'x'*(wire.OUTPUT-3);peer.sendall(frame(1,out)+frame(2,b'err'));peer.shutdown(socket.SHUT_WR)
    wait_status(service,lambda s:s['complete'],CLI)
    result=call(service,'snapshot',CLI,limit=wire.OUTPUT)
    assert base64.b64decode(result['stdout_b64'])==out and base64.b64decode(result['stderr_b64'])==b'err'
    assert len(wire.encode(dict(v=1,ok=True,result=result)))<wire.RESPONSE
    service.attach.peers[TOOLS].sendall(frame(2,b'tools-only'))
    wait_for(lambda:service.sessions[TOOLS].stderr==b'tools-only')
    assert base64.b64decode(call(service,'snapshot',CLI,limit=wire.OUTPUT)['stderr_b64'])==b'err'

class Clock:
    """The real clock, moved on by a jump: minutes of a job without waiting for them."""
    def __init__(self,monkeypatch,*modules):
        self.ahead=0
        for m in modules:monkeypatch.setattr(m,'time',SimpleNamespace(**{**vars(time),'monotonic':lambda:time.monotonic()+self.ahead}))

def test_a_worker_silent_for_half_an_hour_keeps_its_output(service,monkeypatch):
    """The CLI prints one document at its end; the tools wait while the model thinks."""
    from services.agent_executor_streams import custody
    clock=Clock(monkeypatch,custody);prepared_pair(service);path=service.authority.resolved[CLI].relay_directory+'/bridge.sock'
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as client:
        client.settimeout(2);client.connect(path);wait_for(lambda:service.sessions[TOOLS].bridge is not None)
        for minutes in (1,10,30):
            clock.ahead=60*minutes;time.sleep(.1)
            for cid in (CLI,TOOLS):wait_status(service,lambda s:s['healthy'],cid)
            data=b'{"jsonrpc":"2.0","id":1}\n';client.sendall(data);assert service.attach.peers[TOOLS].recv(4096)==data
        peer=service.attach.peers[CLI];peer.sendall(frame(1,b'answer'));peer.shutdown(socket.SHUT_WR)
        wait_status(service,lambda s:s['complete'],CLI)
        assert base64.b64decode(call(service,'snapshot',CLI,limit=wire.OUTPUT)['stdout_b64'])==b'answer'
    clock.ahead=custody.LIFETIME_S;wait_for(lambda:not service.sessions[TOOLS].thread.is_alive())
    assert not call(service,'status')['complete']

def test_overflow_permanently_invalidates_capture(service):
    service.authority.row['intent']['output_limit_bytes']=4;prepared_pair(service)
    service.attach.peers[CLI].sendall(frame(1,b'12345'))
    wait_status(service,lambda s:not s['healthy'],CLI)
    assert not call(service,'status',CLI)['complete']

def test_detach_eof_without_actual_exit_never_complete(service):
    call(service,'prepare');service.authority.exited_ok=False;service.attach.peers[TOOLS].shutdown(socket.SHUT_WR)
    wait_status(service,lambda s:not s['healthy']);assert not call(service,'status')['complete']

def test_close_halfcloses_original_and_retains_stderr_drain(service):
    call(service,'prepare');call(service,'close_input');peer=service.attach.peers[TOOLS]
    assert peer.recv(1)==b'';peer.sendall(frame(2,b'after-eof'));peer.shutdown(socket.SHUT_WR)
    wait_status(service,lambda s:s['complete']);assert service.sessions[TOOLS].stderr==b'after-eof'
    call(service,'close_input');assert service.attach.calls==[TOOLS]

def test_bridge_frames_halfclose_and_no_reconnect(service):
    prepared_pair(service);path=service.authority.resolved[CLI].relay_directory+'/bridge.sock'
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as client:
        client.settimeout(2);client.connect(path);data=b'{"jsonrpc":"2.0","id":1}\n';client.sendall(data)
        assert service.attach.peers[TOOLS].recv(4096)==data
        response=b'{"jsonrpc":"2.0","id":1,"result":{}}\n';service.attach.peers[TOOLS].sendall(frame(1,response))
        assert client.recv(4096)==response
        client.shutdown(socket.SHUT_WR);assert service.attach.peers[TOOLS].recv(1)==b''
        service.attach.peers[TOOLS].shutdown(socket.SHUT_WR);assert client.recv(1)==b''
    wait_status(service,lambda s:s['complete'])
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as again:
        with pytest.raises(OSError):again.connect(path)

def test_wrong_bridge_identity_fails_pair(service):
    prepared_pair(service);service.authority.peer_ok=False
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as client:client.connect(service.authority.resolved[CLI].relay_directory+'/bridge.sock')
    wait_status(service,lambda s:not s['healthy'],CLI)

def test_stop_after_bridge_accept_blocks_later_request(service):
    prepared_pair(service)
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as client:
        client.connect(service.authority.resolved[CLI].relay_directory+'/bridge.sock')
        wait_for(lambda:service.sessions[TOOLS].bridge is not None);service.authority.stopped=True
        client.sendall(b'{"jsonrpc":"2.0","id":2}\n')
        wait_status(service,lambda s:not s['healthy'])
        assert service.attach.peers[TOOLS].recv(4096)==b''

def test_journal_exclusive_restart_unknown_no_reconnect(service):
    call(service,'prepare');root=service.journal.root
    with pytest.raises(BlockingIOError):Journal(root,'boot')
    service.sessions[TOOLS].halt.set();service.sessions[TOOLS].thread.join(1)
    service.journal.close();service.journal=Journal(root,'boot')
    assert service.journal.load(TOOLS)['lost']
    with pytest.raises(wire.Unavailable):call(service,'prepare')
    assert len(service.attach.calls)==1

def test_method_path_and_cap_substitution_denied(service):
    for method,args in [('launch',{}),('status',{'path':'/tmp'}),('snapshot',{'limit':wire.OUTPUT-1})]:
        with pytest.raises(wire.Unavailable):call(service,method,CLI,**args)

def rpc_call(path,method,cid=TOOLS,args=None,budget=1000):
    pin=digest({'role':'cli' if cid==CLI else 'tools','uid':os.getuid()})
    with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as client:
        client.settimeout(2);client.connect(str(path));deadline=time.monotonic()+2
        wire.send(client,dict(v=1,method=method,container_id=cid,plan_digest=pin,budget_ms=budget,args=args or {}),wire.REQUEST,deadline)
        return wire.receive(client,wire.RESPONSE,deadline)

def test_control_peer_refusal_and_four_connection_bound(service,tmp_path,monkeypatch):
    monkeypatch.setattr(rpc,'peer',lambda sock:(1,os.getuid()+1000,0))
    path=tmp_path/'control.sock';server=rpc.Server(service,str(path),os.getuid());ready=threading.Event()
    thread=threading.Thread(target=server.serve,args=(ready,));thread.start();assert ready.wait(1)
    try:
        response=rpc_call(path,'status');assert response['ok'] is False
        monkeypatch.setattr(rpc,'peer',lambda sock:(1,os.getuid(),0))
        clients=[]
        for _ in range(4):
            s=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM);s.connect(str(path));clients.append(s)
        wait_for(lambda:len(server.workers)==4)
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as fifth:
            fifth.settimeout(.2);fifth.connect(str(path));assert fifth.recv(1)==b''
        for client in clients:client.close()
        wait_for(lambda:not server.workers)
    finally:server.close();thread.join(1);server.drain()

def test_shutdown_during_pending_attach_retains_owner_lock(service):
    entered=threading.Event();release=threading.Event();old=service.attach.open;errors=[]
    def pending(*args):entered.set();assert release.wait(4);return old(*args)
    service.attach.open=pending
    def prepare():
        try:call(service,'prepare')
        except Exception as exc:errors.append(exc)
    worker=threading.Thread(target=prepare);worker.start();assert entered.wait(1)
    with pytest.raises(wire.Unavailable):service.close()
    with pytest.raises(BlockingIOError):Journal(service.journal.root,'boot')
    release.set();worker.join(2);assert errors
    assert not any(s.thread.is_alive() for s in service.sessions.values())

def test_supervisor_survives_controller_exit_and_restart_marks_unknown(tmp_path):
    # Controller and custodian are distinct subprocesses; no live Docker.
    root=Path(__file__).resolve().parents[2]
    env={**os.environ,'PYTHONDONTWRITEBYTECODE':'1'}
    command=[sys.executable,'-m','tests.agent_executor_streams.process_fixture',str(tmp_path)]
    log=(tmp_path/'fixture.log').open('w');server=subprocess.Popen(command,cwd=root,env=env,stdout=log,stderr=log,start_new_session=True)
    path=tmp_path/'control.sock'
    try:
        wait_for(path.exists)
        code="from tests.agent_executor_streams.test_streams import rpc_call;import sys;assert rpc_call(sys.argv[1],'prepare')['ok']"
        controller=subprocess.run([sys.executable,'-c',code,str(path)],cwd=root,env=env,timeout=4,capture_output=True)
        assert controller.returncode==0,controller.stderr
        assert server.poll() is None and rpc_call(path,'status')['result']['healthy']
        # Kill original supervisor while capture is still unfinished. New one
        # cannot recover or reattach original streams, even on the same boot.
        server.kill();server.wait(timeout=2);path.unlink()
        server=subprocess.Popen(command,cwd=root,env=env,stdout=log,stderr=log,start_new_session=True)
        wait_for(path.exists)
        assert rpc_call(path,'status')['result']['healthy'] is False
        assert rpc_call(path,'prepare')['ok'] is False
    finally:
        if server.poll() is None:server.terminate();server.wait(timeout=4)
        log.close()

def test_controller_exit_then_original_capture_completes(tmp_path):
    root=Path(__file__).resolve().parents[2];env={**os.environ,'PYTHONDONTWRITEBYTECODE':'1'}
    log=(tmp_path/'fixture.log').open('w');server=subprocess.Popen([sys.executable,'-m','tests.agent_executor_streams.process_fixture',str(tmp_path)],cwd=root,env=env,stdout=log,stderr=log,start_new_session=True)
    path=tmp_path/'control.sock'
    try:
        wait_for(path.exists)
        code="from tests.agent_executor_streams.test_streams import rpc_call;import sys;assert rpc_call(sys.argv[1],'prepare')['ok']"
        subprocess.run([sys.executable,'-c',code,str(path)],cwd=root,env=env,check=True,timeout=4,capture_output=True)
        (tmp_path/'finish').touch()
        wait_for(lambda:(rpc_call(path,'status').get('result') or {}).get('complete'))   # a refused poll is no answer yet
        assert server.poll() is None
        assert (tmp_path/'state'/(TOOLS+'.stderr')).read_bytes()==b'captured after controller exit'
    finally:
        if server.poll() is None:server.terminate();server.wait(timeout=4)
        log.close()

@pytest.mark.parametrize('bad',[False,True])
def test_actual_attach_http_fixed_path_tail_and_bad_upgrade(tmp_path,monkeypatch,bad):
    path=tmp_path/'fake-docker';listener=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM);listener.bind(str(path));listener.listen(1)
    seen=[];errors=[]
    def daemon():
        try:
            with listener.accept()[0] as conn:
                request=bytearray()
                while b'\r\n\r\n' not in request:request.extend(conn.recv(4096))
                seen.append(bytes(request))
                response=(b'HTTP/1.1 101 UPGRADED\r\nConnection: Upgrade\r\nUpgrade: '+(b'wrong' if bad else b'tcp')+b'\r\nContent-Type: application/vnd.docker.multiplexed-stream\r\n\r\n')+frame(1,b'first')
                conn.sendall(response[:13]);conn.sendall(response[13:])
        except Exception as exc:errors.append(exc)
    thread=threading.Thread(target=daemon);thread.start()
    # Synthetic root-daemon credential/stat adapter; no actual Linux claim.
    actual=os.lstat(path)
    monkeypatch.setattr(wire,'os',SimpleNamespace(**{**vars(os),'lstat':lambda p:SimpleNamespace(st_mode=actual.st_mode,st_uid=0)}))
    monkeypatch.setattr(wire,'peer',lambda s:(1,0,0))
    try:
        if bad:
            with pytest.raises(wire.Unavailable):wire.Attach(str(path),'1.44').open(TOOLS,time.monotonic()+1)
        else:
            sock,tail=wire.Attach(str(path),'1.44').open(TOOLS,time.monotonic()+1)
            try:
                output=[];parser=wire.Multiplex(lambda c,b:output.append(b));parser.feed(tail)
                sock.settimeout(1)
                while True:
                    data=sock.recv(4096)
                    if not data:break
                    parser.feed(data)
                parser.eof();assert b''.join(output)==b'first'
            finally:sock.close()
    finally:thread.join(1);listener.close()
    assert not errors and len(seen)==1
    assert seen[0].startswith(('POST /v1.44/containers/'+TOOLS+'/attach?stream=1&stdin=1&stdout=1&stderr=1&logs=0 HTTP/1.1\r\n').encode())

def test_close_lost_ack_does_not_repeat_halfclose(service,monkeypatch):
    call(service,'prepare');session=service.sessions[TOOLS]
    # Close intent may settle after the requesting control deadline. Later
    # readback uses the original closure, never a second attached stream.
    old=session.closed.wait
    monkeypatch.setattr(session.closed,'wait',lambda timeout:False)
    with pytest.raises(wire.Unavailable):session.request_close(time.monotonic()+.25)
    monkeypatch.setattr(session.closed,'wait',old)
    wait_for(lambda:session.state['closed']);call(service,'close_input')
    assert service.attach.peers[TOOLS].recv(1)==b'' and len(service.attach.calls)==1

def test_disk_failure_never_completes(service,monkeypatch):
    call(service,'prepare')
    monkeypatch.setattr(service.journal,'capture',lambda *args:(_ for _ in ()).throw(OSError('synthetic full disk')))
    service.attach.peers[TOOLS].shutdown(socket.SHUT_WR)
    wait_status(service,lambda s:not s['healthy']);assert not call(service,'status')['complete']

def test_spool_lost_write_ack_never_rewrites(service,monkeypatch):
    from services.agent_executor_streams import service as module
    old=module.os;calls=[]
    def lost(fd,data):calls.append(bytes(data));os.write(fd,data[:3]);raise OSError('synthetic partial write')
    monkeypatch.setattr(module,'os',SimpleNamespace(**{**vars(old),'write':lost}))
    with pytest.raises(OSError):call(service,'submit_brief',CLI,brief='synthetic brief')
    with pytest.raises(wire.Unavailable):call(service,'submit_brief',CLI,brief='synthetic brief')
    assert len(calls)==1 and service.journal.load(CLI)['spool'] is None

def test_full_brief_control_characters_fit_fixed_request_bound(service,tmp_path,monkeypatch):
    monkeypatch.setattr(rpc,'peer',lambda s:(1,os.getuid(),os.getgid()))
    path=tmp_path/'control.sock';server=rpc.Server(service,str(path),os.getuid());ready=threading.Event()
    thread=threading.Thread(target=server.serve,args=(ready,));thread.start();assert ready.wait(1)
    brief='\n'*32768;service.authority.row['intent']['brief']=brief
    try:
        client=rpc.Client(str(path),os.getuid(),service.authority)
        client.submit_brief(service.authority.resolved[CLI],CLI,brief,deadline=time.monotonic()+1)
        assert Path(service.authority.resolved[CLI].brief_file).read_bytes()==brief.encode()
    finally:server.close();thread.join(1);server.drain()

def test_prepared_spool_content_substitution_is_refused(service):
    call(service,'prepare');call(service,'submit_brief',CLI,brief='synthetic brief')
    path=Path(service.authority.resolved[CLI].brief_file);path.chmod(0o600);path.write_text('substitution');path.chmod(0o444)
    with pytest.raises(wire.Unavailable):call(service,'prepare',CLI)
    assert service.attach.calls==[TOOLS]

def test_lost_prepare_response_status_only_no_second_attach(service,tmp_path,monkeypatch):
    monkeypatch.setattr(rpc,'peer',lambda s:(1,os.getuid(),os.getgid()))
    path=tmp_path/'control.sock';server=rpc.Server(service,str(path),os.getuid());ready=threading.Event()
    thread=threading.Thread(target=server.serve,args=(ready,));thread.start();assert ready.wait(1)
    try:
        with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as client:
            client.connect(str(path));wire.send(client,dict(v=1,method='prepare',container_id=TOOLS,plan_digest=service.authority.pin(TOOLS,0),budget_ms=1000,args={}),wire.REQUEST,time.monotonic()+1)
        wait_for(lambda:TOOLS in service.sessions);wait_status(service,lambda s:s['prepared'])
        assert rpc_call(path,'status')['result']['healthy']
        assert rpc_call(path,'prepare')['ok'] is False
        assert service.attach.calls==[TOOLS]
    finally:server.close();thread.join(1);server.drain()

@pytest.mark.parametrize('channel,payload',[(1,b'x'*65537),(2,b'x'*65537)])
def test_tools_protocol_and_stderr_caps_fail_closed(service,channel,payload):
    call(service,'prepare')
    try:service.attach.peers[TOOLS].sendall(frame(channel,payload))
    except (BrokenPipeError,ConnectionResetError):pass
    wait_status(service,lambda s:not s['healthy'])
    assert not call(service,'status')['complete']

def test_fixed_operator_config_missing_unknown_and_writable_denied(tmp_path):
    from services.agent_executor_streams.__main__ import configuration
    path=tmp_path/'config.json';values={}
    for name in ('ownership','registry','evidence','state'):
        d=tmp_path/name;d.mkdir(mode=0o700);values[name+'_directory']=str(d)
    values.update(docker_socket='/not-used/docker.sock',docker_api_version='1.44')
    path.write_text(json.dumps(values));path.chmod(0o400)
    assert configuration(str(path))==values
    path.chmod(0o600)
    with pytest.raises(wire.Unavailable):configuration(str(path))
    values['model_path']='/not-authorized';path.write_text(json.dumps(values));path.chmod(0o400)
    with pytest.raises(wire.Unavailable):configuration(str(path))
