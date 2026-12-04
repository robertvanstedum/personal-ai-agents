"""Passive CoS canonical view/note writer and read-only settlement snapshot.

The scheduler owns recovery. This code never interrupts turns, quarantines torn
bytes, creates binding schemas, starts epochs, or asserts runtime termination.
"""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import sqlite3
import stat
import threading
import time

from core import durable_files as fsio
from core.workshop_journal.artifacts import capture_file
from domains.cos.history import _CONVERSATION_ID, _fold
from domains.cos.store import contracts


class PassiveHistory:
    MAX_FILE = 16 * 1024 * 1024
    MAX_TOTAL = 64 * 1024 * 1024
    MAX_STREAMS = 4096
    MAX_SCAN_SECONDS = 3.0

    def __init__(self, base, environment):
        self.base=Path(base);self.root=self.base/'history';self.environment=environment
        if environment not in ('dev','prod') or not self.base.is_absolute():
            raise ValueError('explicit canonical history required')
        for path in (self.base,self.root,*(self.root/x for x in ('conversations','turns','notes'))):
            if path.is_symlink() or not path.is_dir():raise ValueError('existing canonical history required')
        self._held=threading.local()
        self._lockfile=self.root/'.lock'
        if self._lockfile.is_symlink() or not self._lockfile.is_file():raise ValueError('existing history lock required')

    def _stream(self,path,deadline=None):
        if path.is_symlink():raise RuntimeError('canonical stream alias refused')
        if not path.exists():return []
        raw=capture_file(str(self.root),str(path.relative_to(self.root)),limit=self.MAX_FILE)
        if raw and not raw.endswith(b'\n'):raise RuntimeError('canonical stream needs scheduler recovery')
        kind='turn' if path.parent.name=='turns' else 'stream_note'
        rows=[]
        for line in raw.splitlines():
            if deadline is not None and time.monotonic()>=deadline:raise RuntimeError('history scan time limit')
            try:row=json.loads(line)
            except (ValueError,UnicodeError) as exc:raise RuntimeError('canonical stream invalid') from exc
            if (not isinstance(row,dict) or contracts.errors('conversation',kind,row)
                    or row.get('conversation_id')!=path.stem):
                raise RuntimeError('canonical stream invalid')
            rows.append(row)
        return rows

    @contextmanager
    def _locked(self):
        fd=os.open(self._lockfile,os.O_RDONLY|os.O_NOFOLLOW)
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):raise ValueError('history lock invalid')
            deadline=time.monotonic()+3
            while True:
                try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB);break
                except BlockingIOError:
                    if time.monotonic()>=deadline:raise RuntimeError('history busy')
                    time.sleep(.01)
            files=[];total=0;scan_deadline=time.monotonic()+self.MAX_SCAN_SECONDS
            for directory in ('turns','notes'):
                for path in (self.root/directory).glob('*.jsonl'):
                    if time.monotonic()>=scan_deadline:raise RuntimeError('history scan time limit')
                    files.append(path);total+=path.lstat().st_size
                    if len(files)>self.MAX_STREAMS or total>self.MAX_TOTAL:raise RuntimeError('history scan limit')
                    self._stream(path,scan_deadline)  # Never let inherited read_stream ignore a torn tail.
            self._held.active=True
            try:yield
            finally:self._held.active=False
        finally:os.close(fd)

    def _check(self):
        if not getattr(self._held,'active',False):raise RuntimeError('canonical history lock required')

    def _path(self,cid,folder,suffix):
        if not isinstance(cid,str) or not _CONVERSATION_ID.fullmatch(cid):raise ValueError('invalid conversation')
        return self.root/folder/(cid+suffix)

    def _notes_path(self,cid):return self._path(cid,'notes','.jsonl')
    def _turns_path(self,cid):return self._path(cid,'turns','.jsonl')

    def conversation(self,cid):
        self._check();path=self._path(cid,'conversations','.json')
        if not path.exists():return None
        try:row=json.loads(capture_file(str(self.root),str(path.relative_to(self.root)),limit=self.MAX_FILE))
        except (ValueError,UnicodeError) as exc:raise RuntimeError('canonical conversation invalid') from exc
        if not isinstance(row,dict) or contracts.errors('conversation','conversation',row) or row.get('conversation_id')!=cid:
            raise RuntimeError('canonical conversation invalid')
        return row

    def _turn_locked(self,cid,tid):
        self._check()
        row=_fold(self._stream(self._turns_path(cid))).get(tid)
        if row is None:raise ValueError('canonical source unavailable')
        return row

    def _append_verified(self,path,row):
        self._check()
        if (path!=self._notes_path(row.get('conversation_id'))
                or contracts.errors('conversation','stream_note',row)):
            raise ValueError('canonical note invalid')
        before=self._stream(path)
        fsio.append_line(path,row)
        if self._stream(path)!=before+[row]:raise OSError('canonical note unconfirmed')


class SettlementSnapshot:
    """Only the transaction interface needed by helper_review_settled's SELECTs."""
    def __init__(self,path):
        self.path=Path(path)
        if not self.path.is_absolute() or self.path.is_symlink() or not self.path.is_file():
            raise ValueError('existing authoritative binding database required')

    @contextmanager
    def _tx(self):
        # No immutable=1: a live SQLite database may have committed WAL records.
        db=sqlite3.connect(self.path.as_uri()+'?mode=ro',uri=True,timeout=3,isolation_level=None)
        db.row_factory=sqlite3.Row
        deadline=time.monotonic()+3
        db.set_progress_handler(lambda:int(time.monotonic()>deadline),1000)
        try:
            db.execute('PRAGMA query_only=ON');db.execute('BEGIN')
            yield db
        finally:
            if db.in_transaction:db.rollback()
            db.close()
