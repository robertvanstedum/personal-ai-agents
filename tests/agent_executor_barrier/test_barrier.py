import ast
from contextlib import contextmanager
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest
from services.agent_executor_barrier import common,helper
from services.agent_executor_barrier.host import Gate
from services.agent_executor_operator.store import Store
from tests.agent_executor_barrier.fixture import observations,resolved,create

@pytest.fixture
def setup(tmp_path,monkeypatch):
    path=tmp_path/'gate';create(path);monkeypatch.setattr(common,'os',observations(65532))
    return resolved(path),path

@contextmanager
def child(path,marker):
    proc=subprocess.Popen([sys.executable,'-m','tests.agent_executor_barrier.helper_process',str(path),str(marker),'tools'],
        stdout=subprocess.PIPE,stderr=subprocess.PIPE,env={'PATH':os.environ['PATH'],'PYTHONDONTWRITEBYTECODE':'1'},start_new_session=True)
    try:yield proc
    finally:
        if proc.poll() is None:proc.kill()
        proc.wait(timeout=3)

@contextmanager
def ready_gate(r):
    with Gate.open(r,deadline=time.monotonic()+2) as gate:
        ready=os.open(Path(r.gate_directory)/'ready.fifo',os.O_WRONLY|os.O_NONBLOCK)
        release=os.open(Path(r.gate_directory)/'release.fifo',os.O_RDONLY|os.O_NONBLOCK)
        try:
            os.write(ready,common.READY);gate.wait_ready(deadline=time.monotonic()+2)
            yield gate,ready,release
        finally:os.close(ready);os.close(release)

def test_real_helper_never_executes_before_go_and_pid_survives_exec(setup,tmp_path):
    r,path=setup;marker=tmp_path/'workload'
    with Gate.open(r,deadline=time.monotonic()+2) as gate,child(path,marker) as proc:
        gate.wait_ready(deadline=time.monotonic()+2)
        assert not marker.exists() and proc.poll() is None
        # This boundary represents durable original witness retain. No timer or
        # sleep is used to infer readiness or authorization.
        witness={'pid':proc.pid,'retained':True};assert witness['retained']
        gate.release_once();gate.wait_ack(deadline=time.monotonic()+2)
        out,err=proc.communicate(timeout=2)
        assert proc.returncode==0 and marker.read_text()==str(witness['pid']) and out==b'' and err==b''

def test_controller_descriptor_loss_before_go_never_executes(setup,tmp_path):
    r,path=setup;marker=tmp_path/'workload';gate=Gate.open(r,deadline=time.monotonic()+2)
    with child(path,marker) as proc:
        gate.wait_ready(deadline=time.monotonic()+2);gate.close()
        out,err=proc.communicate(timeout=2)
        assert proc.returncode==1 and not marker.exists() and out==b'' and b'startup gate unavailable' in err

def test_deadline_cannot_extend_or_release_after_wait_timeout(setup):
    r,path=setup
    with Gate.open(r,deadline=time.monotonic()+.04) as gate:
        begin=time.monotonic()
        with pytest.raises(common.GateUnavailable):gate.wait_ready(deadline=time.monotonic()+100)
        assert time.monotonic()-begin<.3
        with pytest.raises(common.GateUnavailable):gate.release_once()

def test_host_clips_long_caller_deadline_to_two_seconds(setup):
    r,_=setup;begin=time.monotonic()
    with Gate.open(r,deadline=begin+100) as gate:assert begin<gate.deadline<=time.monotonic()+2

@pytest.mark.parametrize('record',[b'WRONG\n',common.GO+b'X',common.GO[:2]])
def test_bad_partial_extra_grant_never_executes(setup,tmp_path,record):
    r,path=setup;marker=tmp_path/'workload'
    with Gate.open(r,deadline=time.monotonic()+2) as gate,child(path,marker) as proc:
        gate.wait_ready(deadline=time.monotonic()+2);os.write(gate.handles.release,record);gate.close()
        out,err=proc.communicate(timeout=2)
        assert proc.returncode==1 and not marker.exists() and out==b''

@pytest.mark.parametrize('record',[b'bad',common.READY+b'X'])
def test_bad_or_extra_ready_is_not_admission(setup,record):
    r,_=setup
    with Gate.open(r,deadline=time.monotonic()+.04) as gate:
        os.write(gate.handles.ready,record)
        with pytest.raises(common.GateUnavailable):gate.wait_ready(deadline=time.monotonic()+1)
        with pytest.raises(common.GateUnavailable):gate.release_once()

def test_release_once_and_lost_ack_never_releases_again(setup,monkeypatch):
    r,_=setup
    with ready_gate(r) as (gate,ready,release):
        gate.release_once();assert os.read(release,100)==common.GO
        with pytest.raises(common.GateUnavailable):gate.wait_ack(deadline=time.monotonic()+.025)
        with pytest.raises(common.GateUnavailable):gate.release_once()
        with pytest.raises(BlockingIOError):os.read(release,1)

@pytest.mark.parametrize('kind',['eagain','partial','delivered_then_error'])
def test_any_write_ambiguity_permanently_consumes_gate(setup,monkeypatch,kind):
    r,_=setup
    with ready_gate(r) as (gate,ready,release):
        original=common.os;calls=[]
        def write(fd,data):
            calls.append((fd,data))
            if kind=='eagain':raise BlockingIOError()
            if kind=='partial':return os.write(fd,data[:1])
            os.write(fd,data);raise OSError('synthetic acknowledgement loss')
        monkeypatch.setattr(common,'os',SimpleNamespace(**{**vars(original),'write':write}))
        with pytest.raises((OSError,common.GateUnavailable)):gate.release_once()
        with pytest.raises(common.GateUnavailable):gate.release_once()
        assert len(calls)==1 and calls[0][1]==common.GO

@pytest.mark.parametrize('part,key,value',[
    ('ready','inode',123),('release','device',123),('release','gid',65531),
    ('directory','mode',0o777),('ready','nlink',2),('release','uid',65532),('ready','mode',True)])
def test_original_identity_schema_and_substitution_fail(setup,part,key,value):
    r,_=setup;name='gate_'+part+'_identity';raw=list(getattr(r,name))
    raw[('device','inode','uid','gid','mode','nlink').index(key)]=value;setattr(r,name,tuple(raw))
    with pytest.raises(common.GateUnavailable):Gate.open(r,deadline=time.monotonic()+1)

def test_fifo_replacement_after_open_refused(setup):
    r,path=setup
    with Gate.open(r,deadline=time.monotonic()+1) as gate:
        os.unlink(path/'ready.fifo');os.mkfifo(path/'ready.fifo',0o620);os.chmod(path/'ready.fifo',0o620)
        with pytest.raises(common.GateUnavailable):gate.wait_ready(deadline=time.monotonic()+.1)

@pytest.mark.parametrize('kind',['symlink','hardlink','regular','extra'])
def test_symlink_hardlink_regular_and_extra_objects_refused(setup,kind,tmp_path):
    r,path=setup
    if kind=='hardlink':os.link(path/'ready.fifo',tmp_path/'second-link')
    elif kind=='extra':(path/'unexpected').write_text('x')
    else:
        (path/'ready.fifo').unlink()
        if kind=='symlink':(path/'ready.fifo').symlink_to(path/'release.fifo')
        else:(path/'ready.fifo').write_text('x')
    with pytest.raises((OSError,common.GateUnavailable)):Gate.open(r,deadline=time.monotonic()+.1)

def test_helper_rejects_wrong_uid_and_arguments(monkeypatch):
    monkeypatch.setattr(helper,'os',SimpleNamespace(**{**vars(os),'geteuid':lambda:0,'getegid':lambda:0}))
    with pytest.raises(common.GateUnavailable):helper.wait('tools')
    monkeypatch.setattr(sys,'argv',['helper','model-command']);assert helper.main('tools')==2

def test_fixed_commands_and_minimal_image_closure():
    from services.agent_executor_operator.engine import TOOLS_ARGV
    assert helper.COMMANDS['tools']==TOOLS_ARGV
    assert helper.COMMANDS['cli']==('/opt/executor-tools/cli-entrypoint',)
    root=Path(__file__).resolve().parents[2]
    for role in ('cli','tools'):
        text=(root/'docker/agent-framework-pair'/('Dockerfile.'+role)).read_text()
        assert f'ENTRYPOINT ["/opt/executor-tools/{role}-gated-entrypoint"]' in text and 'CMD []' in text
        assert 'host.py' not in text and 'COPY . ' not in text
    for name in ('common.py','helper.py'):
        tree=ast.parse((root/'services/agent_executor_barrier'/name).read_text())
        imports={n.names[0].name for n in ast.walk(tree) if isinstance(n,ast.Import)}
        assert not imports & {'subprocess','socket','requests','boto3'}

# These callbacks model the APPROVED existing Store integration contract. They
# are test-only; Linux owner implements actual adapter subphase CAS separately.
def intent(store):
    def mark(row):
        common.need(not row['stop'] and not row['release_intent']);row['release_intent']=True
    store.update('allocation',mark)

def release(store,gate):
    def mark(row):
        common.need(not row['stop'] and row['release_intent'] and not row['release_sent'] and time.monotonic()<row['deadline'])
        gate.release_once();row['release_sent']=True
    store.update('allocation',mark)

def owned(tmp_path):
    store=Store(tmp_path/'owner');store.insert('allocation',{'terminal':None,'stop':False,'release_intent':False,'release_sent':False,'ack':False,'deadline':time.monotonic()+2})
    return store

def test_existing_store_stop_before_release_sends_no_go(setup,tmp_path):
    r,_=setup;store=owned(tmp_path)
    with ready_gate(r) as (gate,ready,reader):
        intent(store);store.update('allocation',lambda row:row.update(stop=True))
        with pytest.raises(common.GateUnavailable):release(store,gate)
        with pytest.raises(BlockingIOError):os.read(reader,5)
        assert not store.get('allocation')['release_sent']

def test_existing_store_serializes_concurrent_stop_after_nonblocking_write(setup,tmp_path,monkeypatch):
    r,_=setup;store=owned(tmp_path);entered=threading.Event();proceed=threading.Event();stopping=threading.Event();stopped=threading.Event();errors=[]
    with ready_gate(r) as (gate,ready,reader):
        intent(store);original=common.os
        def paused_write(fd,data):
            # Test-only suspension at the exact syscall boundary. Production
            # release_once never waits inside the Store transaction.
            entered.set();assert proceed.wait(.4);return os.write(fd,data)
        monkeypatch.setattr(common,'os',SimpleNamespace(**{**vars(original),'write':paused_write}))
        def releasing():
            try:release(store,gate)
            except Exception as exc:errors.append(exc)
        def stop():
            stopping.set();store.update('allocation',lambda row:row.update(stop=True));stopped.set()
        a=threading.Thread(target=releasing);a.start();assert entered.wait(.2)
        b=threading.Thread(target=stop);b.start();assert stopping.wait(.2);assert not stopped.is_set()
        proceed.set();a.join(1);b.join(1)
        assert not errors and stopped.is_set() and os.read(reader,100)==common.GO
        row=store.get('allocation');assert row['release_sent'] and row['stop']
        with pytest.raises(common.GateUnavailable):release(store,gate)

@pytest.mark.parametrize('reason',['stop','expiry'])
def test_ack_cas_after_stop_or_expiry_cannot_claim_start(setup,tmp_path,reason):
    r,_=setup;store=owned(tmp_path)
    with ready_gate(r) as (gate,ready,reader):
        intent(store);release(store,gate);assert os.read(reader,5)==common.GO
        os.write(ready,common.ACK);gate.wait_ack(deadline=time.monotonic()+1)
        store.update('allocation',lambda row:row.update({'stop':True} if reason=='stop' else {'deadline':0}))
        def ack(row):
            common.need(not row['stop'] and time.monotonic()<row['deadline'] and row['release_sent']);row['ack']=True
        with pytest.raises(common.GateUnavailable):store.update('allocation',ack)
        assert not store.get('allocation')['ack']

def test_commit_loss_after_delivered_go_cannot_repeat_under_durable_intent(setup,tmp_path):
    r,_=setup;store=owned(tmp_path)
    with ready_gate(r) as (gate,ready,reader):
        intent(store)
        def lost(row):gate.release_once();raise OSError('synthetic lost commit')
        with pytest.raises(OSError):store.update('allocation',lost)
        assert os.read(reader,5)==common.GO
        assert store.get('allocation')['release_intent'] and not store.get('allocation')['release_sent']
        with pytest.raises(common.GateUnavailable):intent(store)
        with pytest.raises(common.GateUnavailable):release(store,gate)

def test_minimal_assembled_pair_contains_gate_not_host_controller(tmp_path):
    root=Path(__file__).resolve().parents[2];path=root/'docker/agent-framework-pair/assemble.py'
    spec=importlib.util.spec_from_file_location('barrier_assembler',path);module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    binary=tmp_path/'retained';binary.write_bytes(b'synthetic retained artifact')
    pins={key:'1'*64 for key in module.KEYS};pins.update(cli_base='example/cli@sha256:'+'2'*64,tools_base='example/tools@sha256:'+'3'*64,claude_sha256=hashlib.sha256(binary.read_bytes()).hexdigest())
    config=tmp_path/'pins.json';config.write_text(json.dumps(pins));out=tmp_path/'contexts'
    result=module.assemble(root,path.parent,config,binary,out)
    assert len(result['files'])==22 and not result['built'] and not result['qualified']
    assert not any('host.py' in p or 'operator' in p or 'credentials' in p for p in result['files'])
    for role in ('cli','tools'):
        assert (out/role/'barrier/helper.py').is_file()
        assert f'ENTRYPOINT ["/opt/executor-tools/{role}-gated-entrypoint"]' in (out/role/'Dockerfile').read_text()

def test_helper_independent_deadline_expires_even_with_host_writer_open(setup,tmp_path):
    r,path=setup;marker=tmp_path/'workload';start=time.monotonic()
    with Gate.open(r,deadline=time.monotonic()+2) as gate,child(path,marker) as proc:
        gate.wait_ready(deadline=time.monotonic()+2)
        out,err=proc.communicate(timeout=3)
        assert proc.returncode==1 and not marker.exists() and out==b''
        assert time.monotonic()-start<3
        with pytest.raises(common.GateUnavailable):gate.release_once()

def test_confirmed_tuple_interface_has_no_dictionary_or_list_fallback(setup):
    r,_=setup
    for value in (list(r.gate_ready_identity),dict(zip(('dev','ino','uid','gid','mode','nlink'),r.gate_ready_identity))):
        r.gate_ready_identity=value
        with pytest.raises(common.GateUnavailable):Gate.open(r,deadline=time.monotonic()+1)

def test_release_critical_section_has_only_nonblocking_write(setup,monkeypatch):
    r,_=setup
    with ready_gate(r) as (gate,ready,reader):
        original=common.os;writes=[]
        def write(fd,data):writes.append(data);return os.write(fd,data)
        def forbidden(*args,**kwargs):raise AssertionError('filesystem lookup inside release critical section')
        monkeypatch.setattr(common,'os',SimpleNamespace(**{**vars(original),'write':write,'stat':forbidden,'fstat':forbidden,'open':forbidden,'listdir':forbidden,'scandir':forbidden}))
        gate.release_once();assert writes==[common.GO] and os.read(reader,5)==common.GO
