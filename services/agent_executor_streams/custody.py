"""Original stream workers independent of controller connection lifetime."""
import os
import select
import socket
import stat
import threading
import time
from services.agent_executor_relay.relay import Direction,CAPACITY,LIFETIME_S
from .wire import Multiplex,need,remaining,directory,OUTPUT,guarded

# One pass may wait for a peer, an authority and a container's exit (0.8 s together) and write the journal.
HEARTBEAT_S=1.5

class Session:
    def __init__(self,service,state,resolved,sock,tail):
        self.service,self.state,self.resolved,self.sock=service,state,resolved,sock
        self.tail=tail;self.stdout=bytearray();self.stderr=bytearray();self.mu=threading.RLock()
        self.close_requested=False;self.closed=threading.Event();self.ready=threading.Event();self.halt=threading.Event()
        self.listener=None;self.bridge=None;self.cli_binding=None;self.request=Direction(16384);self.response=Direction(65536)
        self.parser=Multiplex(self.emit);self.tick=time.monotonic();self.total_protocol=0
        self.thread=threading.Thread(target=self.run,name='original-stream-'+state['role'],daemon=True)
    def emit(self,channel,data):
        with guarded(self.mu):
            if self.state['role']=='cli':
                need(len(self.stdout)+len(self.stderr)+len(data)<=self.state['cap'])
                (self.stdout if channel==1 else self.stderr).extend(data)
            elif channel==2:
                need(len(self.stderr)+len(data)<=65536);self.stderr.extend(data)
            else:
                self.total_protocol+=len(data);need(self.total_protocol<=16*1024*1024)
                self.response.feed(data,time.monotonic())
    def install_bridge(self,resolved,cid,pin):
        with guarded(self.mu):
            need(self.listener is None and self.bridge is None and self.cli_binding is None and self.state['healthy'] and not self.state['complete'])
            fd=directory(resolved.relay_directory)
            st=os.fstat(fd);need(st.st_uid==os.geteuid() and stat.S_IMODE(st.st_mode)==0o755)
            try:
                # Only the root-owned host directory is writable. Socket is
                # accessible to the registered CLI UID; peer is still verified.
                path=os.path.join(resolved.relay_directory,'bridge.sock');need(not os.path.lexists(path))
                listener=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
                try:
                    listener.bind(path);os.chown(path,os.geteuid(),resolved.plan['uid']);os.chmod(path,0o660);listener.listen(1);listener.setblocking(False)
                except BaseException:listener.close();raise
                self.listener=listener;self.cli_binding=(cid,pin)
            finally:os.close(fd)
    def fail(self):
        with guarded(self.mu):
            self.state.update(healthy=False,complete=False,lost=True,truncated=True)
            try:self.service.journal.save(self.state)
            except Exception:pass
        self.halt.set()
    def request_close(self,deadline):
        remaining(deadline)
        with guarded(self.mu,deadline):
            need(self.state['role']=='tools' and self.state['healthy'])
            if self.state['closed']:return
            if not self.close_requested:
                self.state['close_intent']=True;self.service.journal.save(self.state);self.close_requested=True
        need(self.closed.wait(remaining(deadline)));remaining(deadline)
        with guarded(self.mu,deadline):need(self.state['closed'] and self.state['healthy'])
    def _halfclose(self):
        with guarded(self.mu):
            if self.close_requested and not self.state['closed'] and not self.request.frames:
                self.request.eof();self.sock.shutdown(socket.SHUT_WR)
                self.state['closed']=True;self.service.journal.save(self.state);self.closed.set()
    def run(self):
        born=time.monotonic();eof=False;bridge_read=True
        try:
            self.parser.feed(self.tail);self.tail=b''
            with guarded(self.mu):
                self.state.update(prepared=True,from_start=True);self.service.journal.save(self.state)
            self.ready.set()
            while not self.halt.is_set():
                self.tick=time.monotonic();need(self.tick-born<LIFETIME_S)     # the CLI prints once, at its end
                with guarded(self.mu):
                    self.request.check(self.tick);self.response.check(self.tick)
                    reads=[] if eof else [self.sock]
                    if self.listener:reads.append(self.listener)
                    if self.bridge and bridge_read and not self.close_requested and self.request.size<CAPACITY:reads.append(self.bridge)
                    writes=[]
                    if self.request.frames and not eof and not self.state['closed']:writes.append(self.sock)
                    if self.response.frames and self.bridge:writes.append(self.bridge)
                rr,ww,_=select.select(reads,writes,[],.02)
                for source in rr:
                    if source is self.listener:
                        peer,_=source.accept()
                        try:
                            self.service.authority.bridge_peer(peer,*self.cli_binding,time.monotonic()+.2)
                            peer.setblocking(False)
                        except BaseException:peer.close();raise
                        with guarded(self.mu):self.bridge=peer;self.listener.close();self.listener=None
                    elif source is self.sock:
                        try:data=source.recv(4096)
                        except BlockingIOError:continue
                        if data:self.parser.feed(data)
                        else:
                            self.parser.eof();self.response.eof();need(not self.request.size);eof=True
                            # Socket EOF alone could be daemon/attach loss. Require
                            # actual original exited state before durable complete.
                            self.service.authority.exited(self.state['container_id'],self.resolved,time.monotonic()+.4)
                    else:
                        try:data=source.recv(min(4096,CAPACITY-self.request.size))
                        except BlockingIOError:continue
                        if data:
                            self.request.feed(data,time.monotonic())
                        else:
                            self.request.eof();bridge_read=False
                            with guarded(self.mu):
                                if not self.close_requested:
                                    self.state['close_intent']=True;self.service.journal.save(self.state);self.close_requested=True
                for target in ww:
                    direction=self.request if target is self.sock else self.response
                    if direction.frames:
                        if target is self.sock:
                            need(self.cli_binding is not None)
                            self.service.authority.resolve(*self.cli_binding,time.monotonic()+.2,True)
                        direction.write(target.fileno())
                if not eof:self._halfclose()
                if eof and not self.response.frames:
                    if self.bridge:self.bridge.shutdown(socket.SHUT_WR)
                    with guarded(self.mu):
                        self.service.journal.capture(self.state['container_id'],'stdout',self.stdout)
                        self.service.journal.capture(self.state['container_id'],'stderr',self.stderr)
                        self.state['complete']=True;self.service.journal.save(self.state)
                    return
            need(False)
        except Exception:self.fail()
        finally:
            self.ready.set();self.closed.set()
            for sock in (self.sock,self.listener,self.bridge):
                if sock:
                    try:sock.close()
                    except OSError:pass
    def status(self):
        with guarded(self.mu):
            state=dict(self.state)
            if not state['complete'] and (not self.thread.is_alive() or time.monotonic()-self.tick>HEARTBEAT_S):
                state.update(healthy=False,complete=False)
            return state
