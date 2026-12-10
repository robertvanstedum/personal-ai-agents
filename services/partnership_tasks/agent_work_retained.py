"""Passive bounded retained bytes. No constructor recovery, writes or discovery scan."""
import hashlib
import json
import re
from pathlib import Path
from core.agent_publisher.retained import encoded
from core.workshop_journal.artifacts import capture_file
from .agent_work_journal import Unavailable


def strict(raw):
    def unique(pairs):
        out={}
        for key,value in pairs:
            if key in out:raise Unavailable('retained_json')
            out[key]=value
        return out
    try:return json.loads(raw,object_pairs_hook=unique,parse_constant=lambda _:(_ for _ in ()).throw(ValueError()))
    except Exception:raise Unavailable('retained_json') from None


class PassiveRetained:
    def __init__(self,root,*,max_bytes=32*1024*1024,max_objects=512):
        self.root=Path(root);self.remaining=max_bytes;self.objects=max_objects
    def _read(self,path,limit):
        if self.objects<=0 or self.remaining<=0:raise Unavailable('retained_bounds')
        raw=capture_file(str(self.root),path,limit=min(limit,self.remaining))
        self.objects-=1;self.remaining-=len(raw)
        return raw
    def get(self,sha):
        if not isinstance(sha,str) or not re.fullmatch('[0-9a-f]{64}',sha):raise Unavailable('retained_digest')
        raw=self._read('objects/'+sha,16*1024*1024)
        if hashlib.sha256(raw).hexdigest()!=sha:raise Unavailable('retained_digest')
        return raw
    def resolve(self,scope,kind,reference):
        key=hashlib.sha256(encoded([scope,kind,reference])).hexdigest()
        sha=self._read('references/'+key,64).decode('ascii')
        return self.get(sha)
