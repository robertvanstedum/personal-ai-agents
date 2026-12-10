"""Trusted in-process host gate. Durable authorization belongs to Operator Store."""
import threading
import time
from .common import Handles,UIDS,READY,GO,ACK,CAP,need,remaining,read_record,write_once

class Gate:
    @classmethod
    def open(cls,resolved,*,deadline):
        remaining(deadline);plan=resolved.plan;role=plan['role'];need(role in UIDS and type(plan['uid']) is int and plan['uid']==UIDS[role])
        expected={}
        for key in ('directory','ready','release'):
            raw=getattr(resolved,'gate_'+key+'_identity')
            fields=('device','inode','uid','gid','mode')
            need(type(raw) is tuple and len(raw)==(5 if key=='directory' else 6) and all(type(v) is int for v in raw))
            if key!='directory':need(raw[5]==1)
            expected[key]=dict(zip(fields,raw[:5]),type='directory' if key=='directory' else 'fifo')
        value=cls();value.deadline=min(deadline,time.monotonic()+CAP);value.phase='armed';value.lock=threading.Lock()
        value.handles=Handles(resolved.gate_directory,plan['uid'],expected,True,value.deadline)
        return value
    def _deadline(self,deadline):
        remaining(deadline);return min(self.deadline,deadline)
    def _enter(self):need(self.lock.acquire(blocking=False))
    def wait_ready(self,*,deadline):
        self._enter()
        try:
            need(self.phase=='armed');end=self._deadline(deadline)
            self.handles.validate(end);read_record(self.handles.ready,READY,end);self.handles.validate(end);self.phase='ready'
        except BaseException:self.phase='failed';raise
        finally:self.lock.release()
    def release_once(self):
        """Caller holds existing Store CAS after durable release intent.

        No filesystem/registry/Docker waits. This local phase is NOT authority.
        Every attempted write permanently consumes this object, even EAGAIN or
        unknown result; durable role markers prevent another process retrying.
        """
        self._enter()
        try:
            need(self.phase=='ready');self.phase='attempted'
            write_once(self.handles.release,GO,self.deadline);self.phase='sent'
        except BaseException:self.phase='failed';raise
        finally:self.lock.release()
    def wait_ack(self,*,deadline):
        self._enter()
        try:
            need(self.phase=='sent');end=self._deadline(deadline)
            self.handles.validate(end);read_record(self.handles.ready,ACK,end);self.handles.validate(end);self.phase='acknowledged'
        except BaseException:self.phase='failed';raise
        finally:self.lock.release()
    def close(self):
        self._enter()
        try:self.handles.close();self.phase='closed'
        finally:self.lock.release()
    def __enter__(self):return self
    def __exit__(self,*_):self.close()
