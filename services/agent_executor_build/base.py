"""Materialize verified publisher BASE TREE objects, never repository history.

Missing publisher v2 is an unavailable dependency, never a fixture/default base.
The caller must bind the exact reference through installed admission/registry.
"""
from .tree import Entry,MAX_FILES,MAX_BYTES,MAX_DEPTH,MAX_FILE,parts,target,need


def entries(base,*,deadline):
    import time
    from core.agent_publisher.git_base import BaseSnapshot
    need(type(base) is BaseSnapshot,'verified_base_required')
    need(len(base.reference.base_commit)==40,'build_git_object_format')
    output=[];total=0;walks=0
    def tree(tree_oid,prefix,depth):
        nonlocal total,walks
        need(time.monotonic()<deadline and depth<=MAX_DEPTH,'base_walk_bound');walks+=1
        need(walks<=MAX_FILES*2,'base_walk_bound')
        raw=base.read(tree_oid,'tree');offset=0;names=set();prior=None
        while offset<len(raw):
            need(time.monotonic()<deadline and len(output)<MAX_FILES,'base_walk_bound')
            space=raw.find(b' ',offset);nul=raw.find(b'\0',space+1)
            need(space>offset and nul>space and nul+21<=len(raw),'base_tree_invalid')
            mode=raw[offset:space];name=raw[space+1:nul].decode('utf8');components=parts(name);need(len(components)==1)
            need(mode in (b'40000',b'100644',b'100755',b'120000') and name not in names,'base_tree_invalid')
            order=name.encode()+(b'/' if mode==b'40000' else b'');need(prior is None or prior<order,'base_tree_order')
            prior=order;names.add(name);child=raw[nul+1:nul+21].hex();offset=nul+21;path=prefix+name;parts(path)
            if mode==b'40000':tree(child,path+'/',depth+1)
            else:
                data=base.read(child,'blob');need(len(data)<=MAX_FILE,'base_blob_bound')
                total+=len(data);need(total<=MAX_BYTES,'base_tree_bound')
                if mode==b'120000':need(len(data)<=4096);target(path,data.decode('utf8'))
                output.append(Entry(path,int(mode,8),data))
        need(offset==len(raw),'base_tree_invalid')
    tree(base.reference.tree_oid,'',0)
    return tuple(sorted(output,key=lambda e:e.path))
