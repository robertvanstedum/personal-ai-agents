"""Synthetic retained tree. Readonly mount attestation mocked ONLY in unit fixtures.

No product bypass flag: real mount/namespace qualification belongs to operator.
"""
import ast
import json
import os
from pathlib import Path
import socket
import stat
import threading
from types import SimpleNamespace

import pytest

from services.agent_executor_tools.files import Checkout,Refused,MAX_FILE,parts
from services.agent_executor_tools.protocol import Session,VERSION,parse
from services.agent_executor_tools.__main__ import serve


@pytest.fixture
def checkout(tmp_path,monkeypatch):
    root=tmp_path/'checkout';root.mkdir();(root/'src').mkdir()
    (root/'src'/'one.py').write_text('alpha\nbeta needle\ngamma\n')
    (root/'note.txt').write_text('A retained note\n')
    monkeypatch.setattr(os,'fstatvfs',lambda fd:SimpleNamespace(f_flag=os.ST_RDONLY))
    c=Checkout(str(root.resolve()))
    try:yield c,root
    finally:c.close()


def ready(c):
    s=Session(c)
    reply=s.handle({'jsonrpc':'2.0','id':1,'method':'initialize','params':{
        'protocolVersion':VERSION,'capabilities':{},'clientInfo':{'name':'synthetic','version':'1'}}})
    assert reply['result']['protocolVersion']==VERSION
    assert s.handle({'jsonrpc':'2.0','method':'notifications/initialized'}) is None
    return s


def test_read_list_literal_search(checkout):
    c,_=checkout
    assert c.call('research_read',{'path':'src/one.py','offset':6,'length':4})['text']=='beta'
    assert c.call('research_list',{'path':'src'})=={'entries':[{'name':'one.py','kind':'file'}]}
    assert c.call('research_search',{'query':'needle'})['matches'][0]['line']==2
    assert c.call('research_search',{'query':'(a+)+$'})['matches']==[]


@pytest.mark.parametrize('path',['/etc/passwd','../secret','src/../../secret','.env','src/.git/config',
    'src//one.py','src/./one.py','src/one.py/','src\\one.py','file:///etc/passwd','a\x00b','a\nb','a/'*14+'z'])
def test_path_refusal(checkout,path):
    with pytest.raises(Refused):checkout[0].call('research_read',{'path':path})


@pytest.mark.parametrize('kind',['symlink','directory_symlink','hardlink','fifo','socket'])
def test_unsafe_entries_never_opened_or_listed(checkout,tmp_path,kind):
    c,root=checkout;outside=tmp_path/'secret';outside.write_text('synthetic secret')
    target=root/'escape';sock=None
    if kind=='symlink':target.symlink_to(outside)
    elif kind=='directory_symlink':target.symlink_to(tmp_path,target_is_directory=True)
    elif kind=='hardlink':os.link(outside,target)
    elif kind=='fifo':os.mkfifo(target)
    else:sock=socket.socket(socket.AF_UNIX);sock.bind(str(target))
    try:
        with pytest.raises(Refused):c.read('escape/secret' if kind=='directory_symlink' else 'escape')
        assert 'escape' not in [e['name'] for e in c.call('research_list',{})['entries']]
    finally:
        if sock:sock.close()


def test_same_file_mutation_and_link_addition_detected(checkout,monkeypatch,tmp_path):
    c,root=checkout;real=os.read;first=True
    def changing(fd,count):
        nonlocal first
        data=real(fd,count)
        if first:
            first=False;os.link(root/'note.txt',tmp_path/'second-link')
        return data
    monkeypatch.setattr(os,'read',changing)
    with pytest.raises(Refused,match='entry_changed'):c.read('note.txt')


def test_pinned_root_survives_path_replacement(checkout,tmp_path):
    c,root=checkout;moved=tmp_path/'old';root.rename(moved)
    root.mkdir();(root/'note.txt').write_text('replacement must not be served')
    assert c.read('note.txt')=='A retained note\n'


def test_parent_swap_cannot_follow_symlink(checkout,monkeypatch,tmp_path):
    c,root=checkout;outside=tmp_path/'outside';outside.mkdir();(outside/'one.py').write_text('synthetic secret')
    real=os.open
    def swapped(path,flags,*args,**kwargs):
        if path=='one.py':
            (root/'src').rename(root/'retained');(root/'src').symlink_to(outside,target_is_directory=True)
        return real(path,flags,*args,**kwargs)
    monkeypatch.setattr(os,'open',swapped)
    assert c.read('src/one.py').startswith('alpha')


def test_content_and_count_limits(checkout):
    c,root=checkout;(root/'huge').write_bytes(b'x'*(MAX_FILE+1))
    with pytest.raises(Refused):c.read('huge')
    (root/'binary').write_bytes(b'\xff\x00')
    with pytest.raises(Refused):c.read('binary')
    for i in range(513):(root/f'f{i}').touch()
    with pytest.raises(Refused,match='entry_limit'):c.call('research_list',{})


def test_readonly_mount_required(tmp_path):
    if os.statvfs(tmp_path).f_flag & os.ST_RDONLY:pytest.fail('fixture unexpectedly read only')
    with pytest.raises(Refused,match='readonly_mount_required'):Checkout(str(tmp_path.resolve()))


def test_protocol_lifecycle_errors_and_tools(checkout):
    s=Session(checkout[0]);request=lambda i,m,**p:{'jsonrpc':'2.0','id':i,'method':m,'params':p}
    assert s.handle(request(9,'tools/list'))['error']
    s=ready(checkout[0])
    tools=s.handle(request(2,'tools/list'))['result']['tools']
    assert {t['name'] for t in tools}=={'research_read','research_list','research_search'}
    assert s.handle(request(3,'tools/call',name='bash',arguments={'command':'id'}))['error']
    assert s.handle(request(4,'tools/call',name=[],arguments={}))['error']
    assert s.handle(request(5,'tools/call',name='research_read',arguments={'path':'/secret'}))['result']['isError']
    assert s.handle(request(6,'tools/call',name='research_read',arguments={'path':'note.txt','command':'id'}))['result']['isError']
    assert s.handle(request(7,'roots/list'))['error']['code']==-32601
    assert s.handle(request(7,'ping'))['error']['code']==-32600
    assert s.handle({'jsonrpc':'2.0','method':'notifications/cancelled','params':{'requestId':7}}) is None


def test_parser_duplicate_nonfinite_batch_and_bad_utf8(checkout):
    for raw in (b'{"a":1,"a":2}',b'{"x":NaN}',b'\xff'):
        with pytest.raises((ValueError,UnicodeError)):parse(raw)
    assert ready(checkout[0]).handle([])['error']['code']==-32600


def test_stdio_real_pipes_handshake_and_read(checkout):
    # serve executes on main thread (request timeout uses Unix signal).
    read_in,write_in=os.pipe();read_out,write_out=os.pipe();results=[]
    messages=[{'jsonrpc':'2.0','id':1,'method':'initialize','params':{'protocolVersion':'unknown',
        'capabilities':{},'clientInfo':{'name':'synthetic','version':'1'}}},
        {'jsonrpc':'2.0','method':'notifications/initialized'},
        {'jsonrpc':'2.0','id':2,'method':'tools/call','params':{'name':'research_read','arguments':{'path':'note.txt'}}}]
    def peer():
        try:
            for m in messages:os.write(write_in,json.dumps(m).encode()+b'\n')
            with os.fdopen(read_out,'rb') as stream:
                results.extend(json.loads(stream.readline()) for _ in range(2))
        finally:os.close(write_in)
    t=threading.Thread(target=peer);t.start()
    try:serve(checkout[0],read_in,write_out)
    finally:os.close(read_in);os.close(write_out);t.join(3)
    assert not t.is_alive()
    assert results[0]['result']['protocolVersion']==VERSION
    assert 'retained note' in results[1]['result']['content'][0]['text']


def test_package_import_closure():
    allowed={'argparse','os','select','sys','time','stat','contextlib','json','signal'}
    root=Path('services/agent_executor_tools')
    for file in root.glob('*.py'):
        tree=ast.parse(file.read_text())
        for node in ast.walk(tree):
            if isinstance(node,ast.Import):assert all(n.name in allowed for n in node.names)
            if isinstance(node,ast.ImportFrom) and not node.level:assert node.module in allowed


def test_coalesced_maximum_frame_then_ping(checkout):
    from services.agent_executor_tools.__main__ import MAX_FRAME
    r,w=os.pipe();out_r,out_w=os.pipe();responses=[]
    base=json.dumps({'jsonrpc':'2.0','id':1,'method':'ping','params':{'padding':''}}).encode()
    frame=base.replace(b'"padding": ""',b'"padding": "'+b'x'*(MAX_FRAME-len(base))+b'"')
    assert len(frame)==MAX_FRAME
    def peer():
        try:
            data=frame+b'\n'+b'{"jsonrpc":"2.0","id":2,"method":"ping"}\n'
            while data:data=data[os.write(w,data):]
            with os.fdopen(out_r,'rb') as stream:
                responses.extend(json.loads(stream.readline()) for _ in range(2))
        finally:os.close(w)
    t=threading.Thread(target=peer);t.start()
    try:serve(checkout[0],r,out_w)
    finally:os.close(r);os.close(out_w);t.join(3)
    assert [x['id'] for x in responses]==[1,2]


def test_output_cap_is_tool_error(checkout):
    c,root=checkout
    for i in range(200):(root/(str(i)+'a'*200)).touch()
    result=ready(c).handle({'jsonrpc':'2.0','id':2,'method':'tools/call',
        'params':{'name':'research_list','arguments':{}}})['result']
    assert result['isError'] and result['content'][0]['text']=='output_limit'


def test_actual_request_deadline(checkout,monkeypatch):
    import time
    c,_=checkout
    monkeypatch.setattr(c,'call',lambda *args:time.sleep(4))
    start=time.monotonic()
    result=ready(c).handle({'jsonrpc':'2.0','id':2,'method':'tools/call','params':{'name':'research_list'}})['result']
    assert result['isError'] and result['content'][0]['text']=='time_limit'
    assert time.monotonic()-start<3


def test_search_truncation_and_byte_budget(checkout):
    c,root=checkout;(root/'matches').write_text('literal\n'*45)
    result=c.call('research_search',{'query':'literal'})
    assert result['truncated'] and len(result['matches'])==40
    (root/'matches').unlink()
    for i in range(5):(root/('big'+str(i))).write_text('a'*MAX_FILE)
    with pytest.raises(Refused,match='search_byte_limit'):c.call('research_search',{'query':'absent'})


def test_standalone_package_has_no_repository_or_external_import_dependency(tmp_path):
    import shutil,subprocess,sys
    package=tmp_path/'modules'/'agent_executor_tools'
    shutil.copytree('services/agent_executor_tools',package,ignore=shutil.ignore_patterns('__pycache__'))
    retained=tmp_path/'retained';retained.mkdir()
    # Real product entrypoint refuses writable fixtures; no mount bypass exists.
    result=subprocess.run([sys.executable,'-P','-m','agent_executor_tools','--checkout',str(retained.resolve())],
        cwd=tmp_path,env={'PATH':os.environ['PATH'],'PYTHONPATH':str(package.parent),'PYTHONDONTWRITEBYTECODE':'1'},
        input=b'',capture_output=True,timeout=3)
    assert result.returncode==1 and result.stdout==b''
    assert result.stderr==b'research tool server unavailable\n'


def test_foreign_device_refusal_and_skipped_file_reporting(checkout):
    c,root=checkout;(root/'binary').write_bytes(b'\xff')
    assert c.call('research_search',{'query':'absent'})['skipped_files']==1
    c.device=-1
    with pytest.raises(Refused):c.read('note.txt')
    assert c.call('research_list',{})['entries']==[]


def test_overlong_frame_closes_without_echo(checkout):
    r,w=os.pipe();out_r,out_w=os.pipe()
    def peer():
        try:
            data=b'x'*17000
            while data:data=data[os.write(w,data):]
        except BrokenPipeError:pass
        finally:os.close(w)
    t=threading.Thread(target=peer);t.start()
    try:serve(checkout[0],r,out_w)
    finally:os.close(r);os.close(out_w);t.join(3)
    assert os.read(out_r,10)==b'';os.close(out_r)


def test_search_does_not_swallow_deadline_during_file_read(checkout,monkeypatch):
    import time
    c,_=checkout
    monkeypatch.setattr(c,'read',lambda *args:time.sleep(4))
    start=time.monotonic()
    result=ready(c).handle({'jsonrpc':'2.0','id':2,'method':'tools/call',
        'params':{'name':'research_search','arguments':{'query':'absent'}}})['result']
    assert result['isError'] and result['content'][0]['text']=='time_limit'
    assert time.monotonic()-start<3


@pytest.mark.parametrize('kind',['research','build'])
def test_the_tools_wait_while_the_model_thinks(kind,monkeypatch):
    """Between two calls only the lifetime counts; a started frame still has 5 seconds. The clock moves by what is waited."""
    import importlib
    from types import SimpleNamespace
    server=importlib.import_module('services.agent_executor_tools.__main__' if kind=='research' else 'services.agent_executor_build.server')
    now=[0.];take,give=os.pipe();out,answer=os.pipe();os.set_blocking(out,False)
    script=[(1800,b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n'),(1900,b'{"half')]
    def select(r,w,x,timeout):
        if w:return r,w,[]
        if script and now[0]+timeout>=script[0][0]:
            now[0],data=script.pop(0);os.write(give,data);return r,[],[]
        now[0]+=timeout;return [],[],[]
    monkeypatch.setattr(server,'time',SimpleNamespace(monotonic=lambda:now[0]));monkeypatch.setattr(server,'select',SimpleNamespace(select=select))
    monkeypatch.setattr(server,'Session',lambda c:SimpleNamespace(handle=lambda m:{'jsonrpc':'2.0','id':m['id'],'result':{}}))
    try:
        server.serve(SimpleNamespace(tests=SimpleNamespace(tick=lambda:None)),take,answer)
        assert now[0]>=1800,'ended while the model was thinking'
        assert json.loads(os.read(out,4096))['id']==1 and 1904.9<now[0]<1905.2
    finally:
        for fd in (take,give,out,answer):os.close(fd)
