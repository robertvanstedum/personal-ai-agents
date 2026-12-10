"""Passive bounded journal snapshot under the existing writer lock.

Does not call Journal.view/_refresh, construct a Journal, repair a tail, complete
an intent or write caches/files. Pending recovery is a hold for the real writer.
"""
from contextlib import contextmanager
import fcntl
import json
import os
import time
from pathlib import Path

from core.canonical_json import digest
from core.workshop_journal.artifacts import capture_file
from services.partnership_tasks.journal import GENESIS, JOURNAL, LOCK
from services.partnership_tasks.service import DIRS


class Unavailable(RuntimeError):
    pass


def _json(raw):
    def pairs(items):
        d={}
        for k,v in items:
            if k in d:raise ValueError('duplicate key')
            d[k]=v
        return d
    return json.loads(raw,object_pairs_hook=pairs,parse_constant=lambda _:(_ for _ in ()).throw(ValueError('constant')))


class PassiveJournal:
    MAX_BYTES=16*1024*1024
    MAX_ROWS=20000
    MAX_DOCS=2000
    MAX_DOC_BYTES=2*1024*1024
    MAX_SECONDS=3

    def __init__(self, root):
        self.root=Path(root).resolve()

    @contextmanager
    def locked(self):
        fd=os.open(self.root/LOCK,os.O_RDONLY|os.O_NOFOLLOW)
        try:
            end=time.monotonic()+self.MAX_SECONDS
            while True:
                try:fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB);break
                except BlockingIOError:
                    if time.monotonic()>=end:raise Unavailable('journal_busy')
                    time.sleep(.01)
            yield
        finally:os.close(fd)

    def read(self):
        try:
            with self.locked():return self._read()
        except Unavailable:raise
        except Exception as exc:raise Unavailable('journal_unavailable') from exc

    def _read(self):
        end=time.monotonic()+self.MAX_SECONDS
        def check():
            if time.monotonic()>=end:raise Unavailable('journal_limit')
        path=self.root/JOURNAL
        raw=capture_file(str(self.root),JOURNAL,limit=self.MAX_BYTES) if path.exists() else b''
        if raw and not raw.endswith(b'\n'):raise Unavailable('journal_needs_recovery')
        pending={};docs={};events=[];last=GENESIS;seq=0
        lines=raw.splitlines()
        if len(lines)>self.MAX_ROWS:raise Unavailable('journal_limit')
        for line in lines:
            check();row=_json(line);body={k:v for k,v in row.items() if k!='hash'}
            if row.get('seq')!=seq+1 or row.get('prev_hash')!=last or digest(body)!=row.get('hash'):
                raise Unavailable('journal_integrity')
            seq=row['seq'];last=row['hash'];cid=row['command_id']
            if row['t']=='intent':
                if cid in pending:raise Unavailable('journal_integrity')
                pending[cid]=row
            elif row['t']=='completed':
                intent=pending.pop(cid,None)
                if intent is None or any(intent[k]!=row[k] for k in ('payload_digest','kind','receipt_id','revision')):
                    raise Unavailable('journal_integrity')
                for w in intent['writes']:
                    p=Path(w['path'])
                    if len(p.parts)!=2 or p.parts[0] not in DIRS.values() or not p.name.endswith('.json'):
                        raise Unavailable('journal_integrity')
                    docs[w['path']]=w['record']
                events.append(row)
            elif row['t']=='abandoned':pending.pop(cid,None)
            else:raise Unavailable('journal_integrity')
        if pending:raise Unavailable('journal_needs_recovery')
        if len(docs)>self.MAX_DOCS:raise Unavailable('journal_limit')
        paths=[]
        for directory in DIRS.values():
            for p in (self.root/directory).glob('*.json'):
                if p.name.startswith('.'):continue
                paths.append(p.relative_to(self.root).as_posix())
                if len(paths)>self.MAX_DOCS:raise Unavailable('journal_limit')
        if set(paths)!=set(docs):raise Unavailable('journal_integrity')
        for p in paths:
            check()
            actual=_json(capture_file(str(self.root),p,limit=self.MAX_DOC_BYTES))
            if digest(actual)!=digest(docs[p]):raise Unavailable('journal_integrity')
        return docs,events
