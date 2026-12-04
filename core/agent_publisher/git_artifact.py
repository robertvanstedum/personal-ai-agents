"""Bounded complete Git object graph; no Git execution or filesystem writes."""
from dataclasses import dataclass
import base64
import hashlib
import json
import re
import unicodedata
from .contracts import require,uuid
from .retained import encoded

SCHEMA='minimoi.git-artifact/1'
OID=re.compile(r'[0-9a-f]{40}')
MAX_BYTES=16*1024*1024
MAX_RAW=8*1024*1024
MAX_OBJECTS=4096
MAX_OBJECT=1024*1024


def object_id(kind,raw):return hashlib.sha1(kind.encode()+b' '+str(len(raw)).encode()+b'\0'+raw).hexdigest()


def _json(raw):
    def pairs(items):
        out={}
        for k,v in items:
            require(k not in out,'git_duplicate_key');out[k]=v
        return out
    return json.loads(raw,object_pairs_hook=pairs,parse_constant=lambda _:require(False,'git_json_constant'))


@dataclass(frozen=True)
class GitArtifact:
    base: str
    result: str
    effect: dict
    objects: dict

    @property
    def effect_sha256(self):return hashlib.sha256(encoded(self.effect)).hexdigest()

    @classmethod
    def parse(cls,raw):
        require(type(raw) is bytes and 0<len(raw)<=MAX_BYTES,'git_artifact_size')
        d=_json(raw)
        require(type(d) is dict and set(d)=={'schema','base_commit','result_commit','effect','objects'}
                and d['schema']==SCHEMA and encoded(d)==raw,'git_artifact_canonical')
        base,result=d['base_commit'],d['result_commit']
        require(type(base) is str and type(result) is str and OID.fullmatch(base) and OID.fullmatch(result) and base!=result,'git_commits')
        e=d['effect'];require(type(e) is dict and set(e)=={'repository_id','operation_id','branch','marker','expected_branch','expected_marker','atomic','marker_format'},'git_effect')
        require(type(e['repository_id']) is str and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}',e['repository_id'])
                and uuid(e['operation_id']) and e['branch']=='refs/heads/publisher/'+e['operation_id']
                and e['marker']=='refs/minimoi-effects/'+e['operation_id']
                and e['expected_branch']==e['expected_marker']=='absent' and e['atomic'] is True
                and e['marker_format']=='minimoi.git-effect/1','git_effect_binding')
        require(type(d['objects']) is list and 1<=len(d['objects'])<=MAX_OBJECTS,'git_object_count')
        objects={};total=0
        for item in d['objects']:
            require(type(item) is dict and set(item)=={'oid','type','data_base64'} and item['type'] in ('commit','tree','blob')
                    and type(item['oid']) is str and OID.fullmatch(item['oid']) and type(item['data_base64']) is str
                    and len(item['data_base64'])<=4*((MAX_OBJECT+2)//3),'git_object')
            data=base64.b64decode(item['data_base64'],validate=True);total+=len(data)
            require(len(data)<=MAX_OBJECT and total<=MAX_RAW and base64.b64encode(data).decode()==item['data_base64'],'git_object_size')
            require(object_id(item['type'],data)==item['oid'] and item['oid'] not in objects,'git_object_digest')
            objects[item['oid']]=(item['type'],data)
        require([x['oid'] for x in d['objects']]==sorted(objects),'git_object_order')
        visited=set();active=set();commits={};trees={};walks=0;entries=0
        def get(oid,kind):
            require(oid in objects and objects[oid][0]==kind,'git_object_missing');visited.add(oid);return objects[oid][1]
        def tree(oid,path,depth):
            nonlocal walks,entries
            walks+=1;require(depth<=32 and walks<=32768 and len(path.encode())<=1024,'git_tree_bounds')
            rawtree=get(oid,'tree')
            if oid not in trees:
                rows=[];offset=0;names=set()
                while offset<len(rawtree):
                    end=rawtree.find(b'\0',offset);require(end>=0 and end+21<=len(rawtree),'git_tree_object')
                    mode,name=rawtree[offset:end].split(b' ',1);name=name.decode('utf-8')
                    require(mode in (b'40000',b'100644',b'100755') and name not in ('','.','..')
                            and name.casefold()!='.git' and unicodedata.normalize('NFC',name)==name
                            and not any(ord(c)<32 or ord(c)==127 or c in '/\\:' for c in name)
                            and len(name.encode())<=255 and name.casefold() not in names,'git_path')
                    names.add(name.casefold());child=rawtree[end+1:end+21].hex();rows.append((mode,name,child));offset=end+21;entries+=1
                    require(entries<=4096,'git_tree_entries')
                require(rows==sorted(rows,key=lambda r:(r[1]+('/' if r[0]==b'40000' else '')).encode()),'git_tree_order');trees[oid]=rows
            for mode,name,child in trees[oid]:
                full=path+'/'+name;require(len(full.encode())<=1024,'git_path_size')
                if mode==b'40000':tree(child,full,depth+1)
                else:get(child,'blob')
        def commit(oid,depth):
            require(depth<=64 and oid not in active,'git_commit_cycle')
            if oid in commits:return
            require(len(commits)+len(active)<64,'git_commit_count');active.add(oid)
            data=get(oid,'commit');require(b'\0' not in data and b'\n\n' in data,'git_commit_object')
            headers=data.split(b'\n\n',1)[0].splitlines();require(headers and re.fullmatch(b'tree [0-9a-f]{40}',headers[0]),'git_commit_tree')
            parents=[h[7:].decode('ascii') for h in headers if h.startswith(b'parent ')]
            require(len(parents)<=2 and all(OID.fullmatch(p) for p in parents) and len(set(parents))==len(parents)
                    and sum(h.startswith(b'tree ') for h in headers)==1,'git_commit_parents')
            tree(headers[0][5:].decode(),'',0)
            for parent in parents:commit(parent,depth+1)
            active.remove(oid);commits[oid]=tuple(parents)
        commit(base,0);commit(result,0)
        require(commits[result]==(base,) and visited==set(objects),'git_graph_binding')
        return cls(base,result,e,objects)
