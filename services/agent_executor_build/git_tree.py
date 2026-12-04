"""Pure Git tree encoding for bounded task bytes. No Git config, shell or history."""
import hashlib
from .tree import Entry,MAX_FILES,MAX_FILE,MAX_BYTES,parts,target,need


def oid(kind,raw):
    need(kind in ('blob','tree','commit') and type(raw) is bytes)
    return hashlib.sha1(f'{kind} {len(raw)}\0'.encode()+raw).hexdigest()


def objects(entries):
    need(type(entries) is tuple and len(entries)<=MAX_FILES)
    root={};kept={};total=0
    for entry in entries:
        need(type(entry) is Entry and entry.mode in (0o100644,0o100755,0o120000)
             and type(entry.content) is bytes and len(entry.content)<=MAX_FILE)
        total+=len(entry.content);need(total<=MAX_BYTES)
        components=parts(entry.path)
        if entry.mode==0o120000:
            need(len(entry.content)<=4096);target(entry.path,entry.content.decode('utf8'))
        node=root
        for component in components[:-1]:
            node=node.setdefault(component,{ });need(type(node) is dict,'tree_collision')
        need(components[-1] not in node,'tree_collision');node[components[-1]]=entry
    def walk(node):
        encoded=[]
        for name,value in node.items():
            if type(value) is dict:
                child=walk(value);mode=b'40000';order=name.encode()+b'/'
            else:
                child=oid('blob',value.content);kept[child]=('blob',value.content)
                mode=f'{value.mode:o}'.encode();order=name.encode()
            encoded.append((order,mode+b' '+name.encode()+b'\0'+bytes.fromhex(child)))
        raw=b''.join(row for _,row in sorted(encoded));result=oid('tree',raw);kept[result]=('tree',raw);return result
    return walk(root),kept


def commit(tree_oid,base_commit,request_id,generation):
    from uuid import UUID
    need(str(UUID(request_id))==request_id and type(generation) is int and generation>0)
    need(all(type(v) is str and len(v)==40 and all(c in '0123456789abcdef' for c in v) for v in (tree_oid,base_commit)))
    # Deterministic artifact metadata, NOT a claim about observed execution time.
    return (f'tree {tree_oid}\nparent {base_commit}\n'
        'author MiniMoi build executor <executor@minimoi.invalid> 0 +0000\n'
        'committer MiniMoi build executor <executor@minimoi.invalid> 0 +0000\n\n'
        f'MiniMoi build {request_id} generation {generation}\n').encode('ascii')
