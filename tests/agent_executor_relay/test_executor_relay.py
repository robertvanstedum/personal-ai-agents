"""Synthetic local IPC/brief/image contexts only; no provider/Docker/build."""
import ast
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import socket
import sys
import threading
from types import SimpleNamespace

import pytest

from services.agent_executor_relay import relay,entrypoint
from services.agent_executor_relay.command import CLI_ARGV
from services.agent_executor_operator.engine import CLI_ARGV as EXPECTED_ARGV


def frame(identifier=1):return json.dumps({'jsonrpc':'2.0','id':identifier,'method':'ping'}).encode()+b'\n'


def test_exact_frame_bytes_and_wire_boundaries():
    for limit in (16384,65536):
        base=b'{"jsonrpc":"2.0","x":""}\n'
        wire=base.replace(b'"x":""',b'"x":"'+b'a'*(limit-len(base))+b'"')
        d=relay.Direction(limit)
        for offset in range(0,len(wire),4096):d.feed(wire[offset:offset+4096],0)
        assert d.frames[0][0]==wire and d.size==limit
        with pytest.raises(relay.RelayFailure):relay.Direction(limit).feed(wire[:-2]+b'a"\n',0)


@pytest.mark.parametrize('wire',[b'{}\n',b'[]\n',b'\xff\n',b'{"jsonrpc":"2.0","x":NaN}\n',b'not json\n'])
def test_bad_frames_refused(wire):
    with pytest.raises(relay.RelayFailure):relay.Direction(16384).feed(wire,0)


def test_deadlines_partial_eof_and_backpressure_bound():
    d=relay.Direction(16384);d.feed(b'{',0)
    with pytest.raises(relay.RelayFailure):d.check(5)
    with pytest.raises(relay.RelayFailure):d.eof()
    d=relay.Direction(16384);d.feed(frame(),0)
    with pytest.raises(relay.RelayFailure):d.check(5)
    with pytest.raises(relay.RelayFailure):d.feed(b'x'*65536,1)


def test_real_socketpair_half_close_preserves_response_drain():
    helper,host=socket.socketpair();stdin_r,stdin_w=os.pipe();stdout_r,stdout_w=os.pipe();answer=[];errors=[]
    def remote():
        try:
            data=b''
            while not data.endswith(b'\n'):data+=host.recv(4096)
            assert data==frame(1)
            assert host.recv(1)==b'' # request drained before half-close
            host.sendall(b'{"jsonrpc":"2.0","id":1,"result":{}}\n');host.shutdown(socket.SHUT_WR)
        except BaseException as exc:errors.append(exc)
        finally:host.close()
    thread=threading.Thread(target=remote);thread.start()
    os.write(stdin_w,frame(1));os.close(stdin_w)
    try:relay.pump(helper,stdin_r,stdout_w)
    finally:helper.close();os.close(stdin_r);os.close(stdout_w);thread.join(3)
    answer=os.read(stdout_r,65536);os.close(stdout_r)
    assert not thread.is_alive() and not errors
    assert json.loads(answer)['result']=={}


def test_a_silent_half_hour_does_not_end_the_relay_and_its_lifetime_does(monkeypatch):
    import time
    ahead=[0];monkeypatch.setattr(relay,'time',SimpleNamespace(monotonic=lambda:time.monotonic()+ahead[0]))
    helper,host=socket.socketpair();stdin_r,stdin_w=os.pipe();stdout_r,stdout_w=os.pipe();ended=[];host.settimeout(3)
    def run():
        try:relay.pump(helper,stdin_r,stdout_w);ended.append('closed')
        except relay.RelayFailure:ended.append('failed')
    thread=threading.Thread(target=run);thread.start()
    try:
        # One frame through before the clock moves: the relay has then read its start time. Without this a slow thread
        # starts its lifetime a minute or more into the pretended half hour and is still alive at the end (issue 912).
        os.write(stdin_w,frame(0));assert host.recv(4096)==frame(0)
        for minutes in (1,10,30):
            ahead[0]=60*minutes;time.sleep(.25);assert not ended
            os.write(stdin_w,frame(minutes));assert host.recv(4096)==frame(minutes)
        ahead[0]=relay.LIFETIME_S;thread.join(3);assert ended==['failed']
    finally:
        host.close();thread.join(3);helper.close()
        for fd in (stdin_r,stdin_w,stdout_r,stdout_w):os.close(fd)


def test_unix_path_single_connection_no_reconnect(tmp_path,monkeypatch,capsys):
    path=str(tmp_path/'bridge.sock');server=socket.socket(socket.AF_UNIX);server.bind(path);server.listen(1)
    calls=[]
    def fail(peer,*args):calls.append(peer);raise relay.RelayFailure()
    monkeypatch.setattr(relay,'SOCKET_PATH',path);monkeypatch.setattr(relay,'pump',fail);monkeypatch.setattr(sys,'argv',['stdio-relay'])
    try:
        assert relay.main()==1;connection,_=server.accept();connection.close()
        server.settimeout(.05)
        with pytest.raises(socket.timeout):server.accept()
    finally:server.close()
    assert len(calls)==1 and capsys.readouterr().out==''


def test_relay_ignores_environment_and_rejects_arguments(monkeypatch):
    monkeypatch.setenv('RELAY_SOCKET','/evil');monkeypatch.setattr(sys,'argv',['stdio-relay','/evil'])
    assert relay.main()==2 and relay.SOCKET_PATH=='/run/research/bridge.sock'


def test_peer_eof_with_partial_response_fails():
    helper,host=socket.socketpair();r,w=os.pipe();out_r,out_w=os.pipe();os.close(w)
    host.sendall(b'{"jsonrpc":');host.shutdown(socket.SHUT_WR)
    try:
        with pytest.raises(relay.RelayFailure):relay.pump(helper,r,out_w)
    finally:helper.close();host.close();os.close(r);os.close(out_r);os.close(out_w)


@pytest.fixture
def spool(tmp_path,monkeypatch):
    path=tmp_path/'brief.txt';path.write_text('Synthetic brief: $(never_execute)\nUnicode π')
    monkeypatch.setattr(entrypoint,'SPOOL',str(path.resolve()))
    monkeypatch.setattr(os,'fstatvfs',lambda fd:SimpleNamespace(f_flag=os.ST_RDONLY))
    return path


def test_bounded_spool_exact_text(spool):assert entrypoint.read_brief()==spool.read_bytes()


@pytest.mark.parametrize('kind',['symlink','parent_symlink','hardlink','fifo','large','invalid_utf8'])
def test_spool_escape_and_type_denial(spool,tmp_path,monkeypatch,kind):
    if kind=='symlink':
        other=tmp_path/'other';spool.rename(other);spool.symlink_to(other)
    elif kind=='parent_symlink':
        alias=tmp_path/'alias';alias.symlink_to(tmp_path,target_is_directory=True);monkeypatch.setattr(entrypoint,'SPOOL',str(alias/'brief.txt'))
    elif kind=='hardlink':os.link(spool,tmp_path/'second')
    elif kind=='fifo':spool.unlink();os.mkfifo(spool)
    elif kind=='large':spool.write_bytes(b'x'*32769)
    else:spool.write_bytes(b'\xff')
    with pytest.raises((OSError,ValueError,UnicodeError)):entrypoint.read_brief()


def test_writable_mount_denied(spool,monkeypatch):
    monkeypatch.setattr(os,'fstatvfs',lambda fd:SimpleNamespace(f_flag=0))
    with pytest.raises(ValueError):entrypoint.read_brief()


def test_spool_mutation_during_read_denied(spool,monkeypatch):
    real=os.read;changed=False
    def read(fd,count):
        nonlocal changed
        data=real(fd,count)
        if not changed:changed=True;spool.write_text('changed')
        return data
    monkeypatch.setattr(os,'read',read)
    with pytest.raises(ValueError):entrypoint.read_brief()


def test_exec_has_fixed_argv_environment_and_stdin(monkeypatch):
    data=b'--dangerous-option $(command)';seen={}
    class ExecObserved(BaseException):pass
    monkeypatch.setattr(sys,'argv',['cli-entrypoint']);monkeypatch.setenv('FAKE_AUTH_SECRET','do-not-copy')
    monkeypatch.setattr(entrypoint,'read_brief',lambda:data)
    monkeypatch.setattr(entrypoint,'sealed_stdin',lambda value:seen.update(stdin=value))
    def execute(path,argv,env):seen.update(path=path,argv=argv,env=env);raise ExecObserved()
    monkeypatch.setattr(os,'execve',execute)
    with pytest.raises(ExecObserved):entrypoint.main()
    assert tuple(seen['argv'])==EXPECTED_ARGV==CLI_ARGV
    assert seen['stdin']==data and data.decode() not in seen['argv']
    assert seen['env']==entrypoint.ENV and 'FAKE_AUTH_SECRET' not in seen['env']


def test_memfd_sealing_and_stdin_only_simulated_on_native_host(tmp_path,monkeypatch):
    # No Linux qualification claim: exercise exact calls/bytes using a temp FD.
    p=tmp_path/'anonymous';seen={}
    fake_os=SimpleNamespace(memfd_create=lambda name,flags:os.open(p,os.O_CREAT|os.O_RDWR,0o600),
        MFD_CLOEXEC=1,MFD_ALLOW_SEALING=2,write=os.write,lseek=os.lseek,SEEK_SET=os.SEEK_SET,close=os.close)
    fake_fcntl=SimpleNamespace(F_ADD_SEALS=100,F_SEAL_WRITE=1,F_SEAL_GROW=2,F_SEAL_SHRINK=4,F_SEAL_SEAL=8,
        fcntl=lambda fd,op,value:seen.update(seals=(op,value)))
    def dup(fd,target,inheritable):seen.update(data=os.read(fd,32769),target=target,inheritable=inheritable)
    fake_os.dup2=dup
    monkeypatch.setattr(entrypoint,'os',fake_os);monkeypatch.setattr(entrypoint,'fcntl',fake_fcntl)
    entrypoint.sealed_stdin(b'synthetic stdin only')
    assert seen=={'seals':(100,15),'data':b'synthetic stdin only','target':0,'inheritable':True}


def test_source_import_closure_and_no_extra_command_features():
    allowed={'collections','json','os','select','socket','sys','time','fcntl','stat'}
    for path in Path('services/agent_executor_relay').glob('*.py'):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node,ast.Import):assert all(x.name in allowed for x in node.names)
            if isinstance(node,ast.ImportFrom) and not node.level:assert node.module in allowed
    assert 'AF_INET' not in Path('services/agent_executor_relay/relay.py').read_text()
    assert '--permission-mode' in CLI_ARGV and 'dontAsk' in CLI_ARGV


def assembler():
    path=Path('docker/agent-framework-pair/assemble.py');spec=importlib.util.spec_from_file_location('synthetic_assembler',path)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module);return module


def test_external_pins_required_and_minimal_copy_manifest(tmp_path):
    module=assembler()
    with pytest.raises(ValueError):module.pins('docker/agent-framework-pair/pins.required.json')
    binary=tmp_path/'claude';binary.write_bytes(b'SYNTHETIC RETAINED ARTIFACT; NOT EXECUTABLE')
    values={'cli_base':'retained/cli@sha256:'+'1'*64,'tools_base':'retained/tools@sha256:'+'2'*64,
        'claude_sha256':hashlib.sha256(binary.read_bytes()).hexdigest(),'cli_python_sha256':'3'*64,'tools_python_sha256':'4'*64}
    config=tmp_path/'pins.json';config.write_text(json.dumps(values));out=tmp_path/'contexts'
    manifest=module.assemble(Path.cwd(),Path('docker/agent-framework-pair'),config,binary,out)
    assert not manifest['built'] and not manifest['qualified']
    assert len(manifest['files'])==22
    for role in ('cli','tools'):
        dockerfile=(out/role/'Dockerfile').read_text()
        assert 'ARG BASE_IMAGE' not in dockerfile and 'FROM '+values[role+'_base'] in dockerfile
        assert 'CMD []' in dockerfile
    assert all('core/' not in p and 'auth' not in p and 'operator' not in p for p in manifest['files'])
    assert set((out/'cli/relay').iterdir())=={out/'cli/relay'/x for x in module.RELAY}
    with pytest.raises(FileExistsError):module.assemble(Path.cwd(),Path('docker/agent-framework-pair'),config,binary,out)
    bad=dict(values,claude_sha256='f'*64);config.write_text(json.dumps(bad));badout=tmp_path/'wrong'
    with pytest.raises(ValueError):module.assemble(Path.cwd(),Path('docker/agent-framework-pair'),config,binary,badout)
    assert not badout.exists()


def test_short_writes_never_replay_completed_bytes(monkeypatch):
    wire=frame(11);d=relay.Direction(16384);d.feed(wire,0);sent=bytearray();calls=0
    def write(fd,data):
        nonlocal calls
        calls+=1
        if calls==1:raise BlockingIOError()
        count=min(3,len(data));sent.extend(data[:count]);return count
    monkeypatch.setattr(relay,'os',SimpleNamespace(write=write))
    assert d.write(9) is False
    while d.frames:d.write(9)
    assert bytes(sent)==wire and d.size==0


def test_partial_request_eof_never_forwarded():
    helper,host=socket.socketpair();r,w=os.pipe();out_r,out_w=os.pipe()
    os.write(w,b'{"jsonrpc":"2.0"');os.close(w)
    try:
        with pytest.raises(relay.RelayFailure):relay.pump(helper,r,out_w)
        host.setblocking(False)
        with pytest.raises(BlockingIOError):host.recv(1)
    finally:helper.close();host.close();os.close(r);os.close(out_r);os.close(out_w)


def test_actual_stalled_output_has_bounded_write_deadline():
    import time
    helper,host=socket.socketpair();r,w=os.pipe();out_r,out_w=os.pipe()
    os.set_blocking(out_w,False)
    try:
        while True:os.write(out_w,b'x'*4096)
    except BlockingIOError:pass
    os.write(w,frame());os.close(w)
    errors=[]
    def remote():
        try:
            data=b''
            while not data.endswith(b'\n'):data+=host.recv(4096)
            host.sendall(b'{"jsonrpc":"2.0","id":1,"result":{}}\n');host.shutdown(socket.SHUT_WR)
        except BaseException as exc:errors.append(exc)
        finally:host.close()
    thread=threading.Thread(target=remote);thread.start();start=time.monotonic()
    try:
        with pytest.raises(relay.RelayFailure):relay.pump(helper,r,out_w)
        assert time.monotonic()-start<7
    finally:helper.close();os.close(r);os.close(out_r);os.close(out_w);thread.join(3)
    assert not thread.is_alive() and not errors
