import base64
from uuid import uuid4
import pytest
from core.agent_publisher.git_artifact import GitArtifact,object_id
from core.agent_publisher.retained import encoded


def artifact(operation=None,repository='fixture-repo'):
    objects={}
    def put(kind,data):
        oid=object_id(kind,data);objects[oid]=(kind,data);return oid
    def tree(rows):return put('tree',b''.join(mode.encode()+b' '+name.encode()+b'\0'+bytes.fromhex(oid) for mode,name,oid in sorted(rows,key=lambda r:(r[1]+('/' if r[0]=='40000' else '')).encode())))
    common=put('blob',b'preserve these bytes\x00binary');old=put('blob',b'delete this');script=put('blob',b'#!/bin/sh\nexit 0\n')
    subtree=tree([('100755','run.sh',script)])
    before=tree([('100644','keep.bin',common),('100644','removed.txt',old)])
    after=tree([('100644','keep.bin',common),('40000','nested',subtree)])
    def commit(root,parent=None):return put('commit',('tree '+root+'\n'+('parent '+parent+'\n' if parent else '')+'author Fixture <fixture@example.invalid> 1700000000 +0000\ncommitter Fixture <fixture@example.invalid> 1700000000 +0000\n\nfixture\n').encode())
    base=commit(before);result=commit(after,base);op=operation or str(uuid4())
    effect=dict(repository_id=repository,operation_id=op,branch='refs/heads/publisher/'+op,marker='refs/minimoi-effects/'+op,
                expected_branch='absent',expected_marker='absent',atomic=True,marker_format='minimoi.git-effect/1')
    return dict(schema='minimoi.git-artifact/1',base_commit=base,result_commit=result,effect=effect,
                objects=[dict(oid=oid,type=kind,data_base64=base64.b64encode(data).decode()) for oid,(kind,data) in sorted(objects.items())])


def test_complete_git_graph_preserves_nested_binary_modes_and_deletion():
    doc=artifact();parsed=GitArtifact.parse(encoded(doc))
    assert parsed.base==doc['base_commit'] and parsed.result==doc['result_commit']
    assert any(kind=='tree' and b'100755 run.sh\0' in raw for kind,raw in parsed.objects.values())
    assert len(parsed.objects)==8


@pytest.mark.parametrize('damage',['duplicate','missing','extra','digest','base64','refset','large','noncanonical'])
def test_rejects_ambiguous_or_unbounded_graph(damage):
    d=artifact()
    if damage=='duplicate':d['objects'].append(d['objects'][0])
    elif damage=='missing':d['objects'].pop(0)
    elif damage=='extra':d['objects'].append(dict(oid=object_id('blob',b'extra'),type='blob',data_base64=base64.b64encode(b'extra').decode()));d['objects'].sort(key=lambda x:x['oid'])
    elif damage=='digest':d['objects'][0]['oid']='0'*40
    elif damage=='base64':d['objects'][0]['data_base64']='!'
    elif damage=='refset':d['effect']['marker']='refs/heads/main'
    elif damage=='large':d['objects'][0]['data_base64']='A'*(2*1024*1024)
    raw=encoded(d)
    if damage=='noncanonical':raw=b' '+raw
    with pytest.raises((ValueError,TypeError)):GitArtifact.parse(raw)


@pytest.mark.parametrize('mode,name',[('120000','link'),('160000','module'),('100644','..'),('100644','.GIT'),('100644','bad\\name')])
def test_unsafe_tree_modes_and_paths_rejected(mode,name):
    d=artifact();objects={x['oid']:(x['type'],base64.b64decode(x['data_base64'])) for x in d['objects']}
    result=objects[d['result_commit']][1];tree_id=result.splitlines()[0][5:].decode()
    blob=next(oid for oid,(kind,data) in objects.items() if kind=='blob')
    badtree=mode.encode()+b' '+name.encode()+b'\0'+bytes.fromhex(blob)
    bad_id=object_id('tree',badtree);objects[bad_id]=('tree',badtree)
    badcommit=result.replace(tree_id.encode(),bad_id.encode(),1);new_id=object_id('commit',badcommit)
    objects[new_id]=('commit',badcommit);d['result_commit']=new_id
    d['objects']=[dict(oid=oid,type=kind,data_base64=base64.b64encode(raw).decode()) for oid,(kind,raw) in sorted(objects.items())]
    with pytest.raises(ValueError):GitArtifact.parse(encoded(d))


@pytest.mark.parametrize('damage',['duplicate_name','case_collision','wrong_edge_type','deep_tree'])
def test_tree_ambiguity_type_confusion_and_depth_bounds(damage):
    d=artifact();objects={x['oid']:(x['type'],base64.b64decode(x['data_base64'])) for x in d['objects']}
    old_result=d['result_commit'];commit=objects[old_result][1];old_tree=commit.splitlines()[0][5:].decode()
    blob=next(oid for oid,(kind,data) in objects.items() if kind=='blob')
    if damage in ('duplicate_name','case_collision'):
        names=['same','same'] if damage=='duplicate_name' else ['Same','same']
        tree=b''.join(b'100644 '+name.encode()+b'\0'+bytes.fromhex(blob) for name in names)
    elif damage=='wrong_edge_type':tree=b'100644 file\0'+bytes.fromhex(d['base_commit'])
    else:
        child=blob
        for depth in range(34):
            tree=(b'100644' if depth==0 else b'40000')+b' dir\0'+bytes.fromhex(child)
            child=object_id('tree',tree);objects[child]=('tree',tree)
    tid=object_id('tree',tree);objects[tid]=('tree',tree)
    rewritten=commit.replace(old_tree.encode(),tid.encode(),1);cid=object_id('commit',rewritten);objects[cid]=('commit',rewritten);d['result_commit']=cid
    d['objects']=[dict(oid=oid,type=kind,data_base64=base64.b64encode(raw).decode()) for oid,(kind,raw) in sorted(objects.items())]
    with pytest.raises(ValueError):GitArtifact.parse(encoded(d))
