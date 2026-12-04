"""Bounded private control framing and qualified Docker attach transport."""
from contextlib import contextmanager
import json
import math
import os
import re
import socket
import stat
import struct
import time

REQUEST=65536
RESPONSE=3*1024*1024
OUTPUT=2*1024*1024
CID=re.compile('[0-9a-f]{64}')

class Unavailable(RuntimeError):pass

def need(value):
    if not value:raise Unavailable('stream_unavailable')

def remaining(deadline):
    need(type(deadline) in (int,float) and math.isfinite(deadline))
    value=deadline-time.monotonic();need(value>0)
    return min(2,value)

def decode(data):
    def pairs(items):
        result={}
        for k,v in items:need(k not in result);result[k]=v
        return result
    try:return json.loads(data.decode('utf8'),object_pairs_hook=pairs,parse_constant=lambda _:need(False))
    except (ValueError,UnicodeError,RecursionError):raise Unavailable('stream_protocol') from None

def encode(value):return json.dumps(value,allow_nan=False,separators=(',',':')).encode()

def peer(sock):
    need(hasattr(socket,'SO_PEERCRED'))
    return struct.unpack('3i',sock.getsockopt(socket.SOL_SOCKET,socket.SO_PEERCRED,12))

def recv_exact(sock,n,deadline):
    result=bytearray()
    while len(result)<n:
        sock.settimeout(remaining(deadline));part=sock.recv(min(16384,n-len(result)));need(part);result.extend(part)
    return bytes(result)

def receive(sock,cap,deadline):
    size=int.from_bytes(recv_exact(sock,4,deadline),'big');need(0<size<=cap)
    return decode(recv_exact(sock,size,deadline))

def send(sock,value,cap,deadline):
    data=encode(value);need(len(data)<=cap);view=memoryview(len(data).to_bytes(4,'big')+data)
    while view:
        sock.settimeout(remaining(deadline));n=sock.send(view[:16384]);need(n>0);view=view[n:]

def directory(path):
    need(type(path) is str and os.path.isabs(path) and os.path.normpath(path)==path and path!='/')
    fd=os.open('/',os.O_RDONLY|os.O_DIRECTORY)
    try:
        for component in path.strip('/').split('/'):
            child=os.open(component,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd);os.close(fd);fd=child
        return fd
    except BaseException:os.close(fd);raise

def private_directory(path):
    fd=directory(path)
    st=os.fstat(fd)
    if st.st_uid!=os.geteuid() or st.st_mode&0o077:os.close(fd);need(False)
    return fd

class Multiplex:
    """Incremental non-TTY Docker frames, no length-sized allocation."""
    def __init__(self,emit):self.emit=emit;self.header=bytearray();self.left=0;self.channel=None
    def feed(self,data):
        view=memoryview(data)
        while view:
            if not self.left:
                n=min(8-len(self.header),len(view));self.header.extend(view[:n]);view=view[n:]
                if len(self.header)<8:return
                h=self.header;need(h[0] in (1,2) and h[1:4]==b'\0\0\0')
                self.channel=h[0];self.left=int.from_bytes(h[4:],'big');self.header.clear()
                if not self.left:continue
            n=min(self.left,len(view));self.emit(self.channel,bytes(view[:n]));self.left-=n;view=view[n:]
    def eof(self):need(not self.left and not self.header)

class Attach:
    """Exactly one upgraded Unix exchange, original ID only; no control calls."""
    def __init__(self,path,version):
        need(type(path) is str and os.path.isabs(path));need(type(version) is str and re.fullmatch(r'1\.[0-9]{2}',version))
        self.path,self.version=path,version
    def open(self,cid,deadline):
        need(type(cid) is str and CID.fullmatch(cid));st=os.lstat(self.path)
        need(stat.S_ISSOCK(st.st_mode) and st.st_uid==0 and not st.st_mode&0o002)
        sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
        try:
            sock.settimeout(remaining(deadline));sock.connect(self.path);need(peer(sock)[1]==0)
            request=(f'POST /v{self.version}/containers/{cid}/attach?stream=1&stdin=1&stdout=1&stderr=1&logs=0 HTTP/1.1\r\nHost: localhost\r\nConnection: Upgrade\r\nUpgrade: tcp\r\nContent-Length: 0\r\n\r\n').encode()
            sock.settimeout(remaining(deadline));sock.sendall(request)
            header=bytearray()
            while b'\r\n\r\n' not in header:
                sock.settimeout(remaining(deadline));data=sock.recv(1024);need(data);header.extend(data);need(len(header)<=9216)
            raw,tail=bytes(header).split(b'\r\n\r\n',1);need(len(raw)<=8192)
            lines=raw.decode('ascii').split('\r\n');need(lines[0].split(' ',2)[:2]==['HTTP/1.1','101'])
            fields={}
            for line in lines[1:]:
                key,value=line.split(':',1);key=key.lower();need(key not in fields);fields[key]=value.strip().lower()
            need(fields.get('upgrade')=='tcp' and fields.get('connection')=='upgrade')
            need(fields.get('content-type') in ('application/vnd.docker.raw-stream','application/vnd.docker.multiplexed-stream'))
            need('transfer-encoding' not in fields and fields.get('content-length') in (None,'0'))
            remaining(deadline);sock.setblocking(False);return sock,tail
        except BaseException:sock.close();raise

@contextmanager
def guarded(lock,deadline=None):
    timeout=.1 if deadline is None else min(.1,remaining(deadline))
    need(lock.acquire(timeout=timeout))
    try:yield
    finally:lock.release()
