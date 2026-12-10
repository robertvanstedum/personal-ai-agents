"""One connection, bounded queues, exact newline frames; no replay or execution."""
from collections import deque
import json
import os
import select
import socket
import sys
import time

SOCKET_PATH='/run/research/bridge.sock'
CAPACITY=65536
# The operator ends a job at its own cap, 30 minutes at most, after up to a minute of preparation. This is only the
# backstop behind it. Silence is no fault: a model can think for minutes between two calls.
LIFETIME_S=2100


class RelayFailure(Exception):pass


class Direction:
    def __init__(self,limit):
        self.limit=limit;self.partial=bytearray();self.frames=deque();self.size=0;self.partial_since=None
    def feed(self,data,now):
        if self.size+len(data)>CAPACITY:raise RelayFailure()
        if not self.partial:self.partial_since=now
        self.partial.extend(data);self.size+=len(data)
        while b'\n' in self.partial:
            i=self.partial.index(10)+1
            if i>self.limit:raise RelayFailure()
            frame=bytes(self.partial[:i]);del self.partial[:i]
            try:
                value=json.loads(frame.decode('utf-8'),parse_constant=lambda _:(_ for _ in ()).throw(ValueError()))
                if type(value) is not dict or value.get('jsonrpc')!='2.0':raise ValueError()
            except (ValueError,UnicodeError,RecursionError):raise RelayFailure() from None
            self.frames.append([frame,0,now]);self.partial_since=now if self.partial else None
        if len(self.partial)>=self.limit:raise RelayFailure()
    def write(self,fd):
        frame,offset,born=self.frames[0]
        try:count=os.write(fd,frame[offset:offset+4096])
        except BlockingIOError:return False
        if count<=0:raise RelayFailure()
        self.size-=count;offset+=count
        if offset==len(frame):self.frames.popleft()
        else:self.frames[0][1]=offset
        return True
    def check(self,now):
        if (self.partial_since is not None and now-self.partial_since>=5
                or self.frames and now-self.frames[0][2]>=5):raise RelayFailure()
    def eof(self):
        if self.partial:raise RelayFailure()


def pump(peer,input_fd=0,output_fd=1):
    peer.setblocking(False);os.set_blocking(input_fd,False);os.set_blocking(output_fd,False)
    request=Direction(16384);response=Direction(65536)
    source_open=peer_open=True;half_closed=False
    start=time.monotonic()
    while True:
        now=time.monotonic();request.check(now);response.check(now)
        if now-start>=LIFETIME_S:raise RelayFailure()
        if not source_open and peer_open and not request.frames and not half_closed:
            peer.shutdown(socket.SHUT_WR);half_closed=True
        if not peer_open and not response.frames:return
        reads=[];writes=[]
        if source_open and peer_open and request.size<CAPACITY:reads.append(input_fd)
        if peer_open and response.size<CAPACITY:reads.append(peer.fileno())
        if request.frames and peer_open:writes.append(peer.fileno())
        if response.frames:writes.append(output_fd)
        ready_r,ready_w,_=select.select(reads,writes,[],.1)
        now=time.monotonic();request.check(now);response.check(now)
        if now-start>=LIFETIME_S:raise RelayFailure()
        for fd in ready_r:
            channel=request if fd==input_fd else response
            try:data=os.read(fd,min(4096,CAPACITY-channel.size))
            except BlockingIOError:continue
            if data:channel.feed(data,time.monotonic())
            elif fd==input_fd:request.eof();source_open=False
            else:
                response.eof()
                if request.size:raise RelayFailure()
                peer_open=False;source_open=False
        for fd in ready_w:
            channel=request if fd==peer.fileno() else response
            if channel.frames:channel.write(fd)


def main():
    if len(sys.argv)!=1:return 2
    peer=None
    try:
        peer=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
        peer.settimeout(2);peer.connect(SOCKET_PATH);pump(peer);return 0
    except (OSError,RelayFailure):
        print('research relay unavailable',file=sys.stderr);return 1
    finally:
        if peer is not None:peer.close()
