"""Single-supervisor physical custody journal; no execution authority."""
import fcntl
import json
import os
import sqlite3
import stat
import threading
from .wire import private_directory,need,CID,OUTPUT,guarded

class Journal:
    def __init__(self,root,boot):
        self.fd=private_directory(root);self.root=root;self.lock=threading.RLock()
        self.owner=os.open('.owner',os.O_RDWR|os.O_CREAT|os.O_NOFOLLOW,0o600,dir_fd=self.fd)
        st=os.fstat(self.owner);need(stat.S_ISREG(st.st_mode) and st.st_nlink==1 and not st.st_mode&0o077)
        try:fcntl.flock(self.owner,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BaseException:os.close(self.owner);os.close(self.fd);raise
        self.path=os.path.join(root,'streams.sqlite');need(not os.path.islink(self.path))
        c=self.connection()
        try:
            c.execute('CREATE TABLE IF NOT EXISTS streams (id TEXT PRIMARY KEY, body TEXT NOT NULL)')
            rows=c.execute('SELECT id,body FROM streams LIMIT 513').fetchall();need(len(rows)<=512)
            for cid,raw in rows:
                value=json.loads(raw)
                if not value['complete'] or value['boot']!=boot:
                    value.update(healthy=False,complete=False,lost=True)
                    c.execute('UPDATE streams SET body=? WHERE id=?',(json.dumps(value),cid))
            c.commit()
        finally:c.close()
        os.chmod(self.path,0o600);os.fsync(self.fd)
    def connection(self):
        c=sqlite3.connect(self.path,timeout=.05);c.execute('PRAGMA synchronous=FULL');return c
    def load(self,cid):
        need(CID.fullmatch(cid))
        with guarded(self.lock):
            c=self.connection()
            try:
                row=c.execute('SELECT body FROM streams WHERE id=?',(cid,)).fetchone()
                return json.loads(row[0]) if row else None
            finally:c.close()
    def save(self,state,new=False):
        with guarded(self.lock):
            c=self.connection()
            try:
                if new:
                    need(c.execute('SELECT COUNT(*) FROM streams').fetchone()[0]<512)
                    c.execute('INSERT INTO streams VALUES (?,?)',(state['container_id'],json.dumps(state)))
                else:
                    need(c.execute('UPDATE streams SET body=? WHERE id=?',(json.dumps(state),state['container_id'])).rowcount==1)
                c.commit()
            finally:c.close()
    def capture(self,cid,channel,data):
        need(CID.fullmatch(cid) and channel in ('stdout','stderr') and len(data)<=OUTPUT)
        fd=os.open(cid+'.'+channel,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=self.fd)
        try:
            view=memoryview(data)
            while view:
                n=os.write(fd,view[:65536]);need(n>0);view=view[n:]
            os.fsync(fd)
        finally:os.close(fd)
        os.fsync(self.fd)
    def read(self,cid,channel):
        need(CID.fullmatch(cid) and channel in ('stdout','stderr'))
        fd=os.open(cid+'.'+channel,os.O_RDONLY|os.O_NOFOLLOW,dir_fd=self.fd)
        try:
            st=os.fstat(fd);need(stat.S_ISREG(st.st_mode) and st.st_nlink==1 and st.st_uid==os.geteuid() and not st.st_mode&0o077 and st.st_size<=OUTPUT)
            result=bytearray()
            while len(result)<=OUTPUT:
                data=os.read(fd,min(65536,OUTPUT+1-len(result)))
                if not data:break
                result.extend(data)
            need(len(result)==st.st_size);return bytes(result)
        finally:os.close(fd)
    def close(self):
        os.close(self.owner);os.close(self.fd)
