from dataclasses import replace,asdict
import base64,json
from uuid import uuid4
import pytest
from core.agent_publisher.retained import encoded
from core.agent_publisher.git_base import BaseSnapshot,BaseSnapshotRef,write_base_snapshot
from core.agent_publisher.git_delta_artifact import RawGitObject,GitDeltaLimits,AtomicRefSet,GitDeltaArtifact

LIMITS=GitDeltaLimits(8192,32*1024**2,16*1024**2,20000,4096,64,100000,16*1024**2,512*1024**2,20000)


def tree_objects(files):
    nodes={};objects={}
    for path,value in files.items():
        node=nodes
        for part in path.split('/')[:-1]:node=node.setdefault(part,{})
        node[path.split('/')[-1]]=value
    def put(kind,data):
        obj=RawGitObject(kind,data);objects[obj.oid]=obj;return obj.oid
    def walk(node):
        rows=[]
        for name,value in node.items():
            if isinstance(value,dict):mode,oid='40000',walk(value)
            else:mode,data=value;oid=put('blob',data)
            rows.append((mode,name,oid))
        raw=b''.join(mode.encode()+b' '+name.encode()+b'\0'+bytes.fromhex(oid)
                     for mode,name,oid in sorted(rows,key=lambda r:(r[1]+('/' if r[0]=='40000' else '')).encode()))
        return put('tree',raw)
    return walk(nodes),objects


def commit(tree,parent=None,message='synthetic'):
    return RawGitObject('commit',('tree '+tree+'\n'+('parent '+parent+'\n' if parent else '')+
        'author Fixture <fixture@example.invalid> 1700000000 +0000\ncommitter Fixture <fixture@example.invalid> 1700000000 +0000\n\n'+message+'\n').encode())


def snapshot(tmp_path,files,*,history=1):
    root=tmp_path/'base';root.mkdir(mode=0o700)
    tree,objects=tree_objects(files);parent=None
    for n in range(history):parent=commit(tree,parent.oid if parent else None,str(n))
    ref=write_base_snapshot(root=root,repository_id='repo',base_commit=parent,objects=objects.values(),limits=LIMITS)
    return BaseSnapshot.open_verified(root=root,reference=ref,limits=LIMITS)


def delta(base,files,*,limits=LIMITS):
    tree,objects=tree_objects(files);result=commit(tree,base.reference.base_commit)
    new=tuple(obj for oid,obj in objects.items() if base.metadata(oid) is None)
    raw=GitDeltaArtifact.create(base=base,result_commit=result,new_objects=new,effect=AtomicRefSet('repo',str(uuid4())),limits=limits)
    return raw,GitDeltaArtifact.parse(raw,base=base,limits=limits)


def test_history_not_in_artifact_and_exact_nested_mode_delete(tmp_path):
    before={'keep.bin':('100644',b'unchanged\0binary'),'delete.txt':('100644',b'old'),'nested/run':('100644',b'run')}
    base=snapshot(tmp_path,before,history=3235)
    after={'keep.bin':before['keep.bin'],'nested/run':('100755',b'run'),'new.txt':('100644',b'new')}
    raw,result=delta(base,after)
    assert len([o for o in result.new_objects.values() if o.kind=='commit'])==1
    assert len(raw)<5000 and result.base_reference==base.reference
    changes={c.path:c for c in result.change_manifest}
    assert 'keep.bin' not in changes and changes['delete.txt'].after_oid is None
    assert changes['nested/run'].before_mode=='100644' and changes['nested/run'].after_mode=='100755'
    with pytest.raises(TypeError):base.entries['bad']=('100644','a'*40)
    with pytest.raises(TypeError):result.new_objects['bad']=RawGitObject('blob',b'x')


def test_actual_internal_parent_symlink_shape_preserved(tmp_path):
    files={'domains/records/contracts/file':('100644',b'contract'),'domains/records/static/file':('100644',b'static'),
           'prototype-lab/projects/project-records-room-poc/contracts':('120000',b'../../../domains/records/contracts'),
           'prototype-lab/projects/project-records-room-poc/static':('120000',b'../../../domains/records/static')}
    base=snapshot(tmp_path,files);after={**files,'new':('100644',b'new')};raw,result=delta(base,after)
    links=[p for p,(mode,_) in base.entries.items() if mode=='120000'];assert len(links)==2
    assert [c.path for c in result.change_manifest]==['new']
    for path in links:assert base.read(base.entries[path][1],'blob')==files[path][1]


@pytest.mark.parametrize('target',[b'/etc/passwd',b'../../outside',b'../missing',b'C:\\private',b'../a/link'])
def test_escaping_absolute_missing_or_cyclic_link_refused(tmp_path,target):
    base=snapshot(tmp_path,{'safe':('100644',b'yes')})
    with pytest.raises(ValueError):delta(base,{'safe':('100644',b'yes'),'a/link':('120000',target)})


def test_gitlinks_refused(tmp_path):
    with pytest.raises(ValueError):snapshot(tmp_path,{'submodule':('160000',b'not a submodule')})


def test_changed_base_bytes_or_manifest_refused(tmp_path):
    base=snapshot(tmp_path,{'keep':('100644',b'original')});oid=base.entries['keep'][1]
    (base.root/'objects'/oid).write_bytes(b'changed')
    with pytest.raises(ValueError):delta(base,{'keep':('100644',b'original'),'new':('100644',b'new')})


@pytest.mark.parametrize('field',['max_base_bytes','max_base_objects','max_object_bytes'])
def test_current_stricter_base_limits_refused(tmp_path,field):
    base=snapshot(tmp_path,{'keep':('100644',b'original')})
    with pytest.raises(ValueError):delta(base,{'keep':('100644',b'original')},limits=replace(LIMITS,**{field:1}))


def test_wrong_reference_and_extra_objects_refused(tmp_path):
    base=snapshot(tmp_path,{'keep':('100644',b'yes')})
    with pytest.raises(ValueError):BaseSnapshot.open_verified(root=base.root,reference=replace(base.reference,snapshot_sha256='0'*64),limits=LIMITS)
    tree,objects=tree_objects({'keep':('100644',b'yes'),'new':('100644',b'new')});result=commit(tree,base.reference.base_commit)
    new=tuple(o for oid,o in objects.items() if base.metadata(oid) is None)+(RawGitObject('blob',b'unreachable'),)
    with pytest.raises(ValueError):GitDeltaArtifact.create(base=base,result_commit=result,new_objects=new,effect=AtomicRefSet('repo',str(uuid4())),limits=LIMITS)


def test_empty_directory_change_not_hidden(tmp_path):
    base=snapshot(tmp_path,{'keep':('100644',b'yes')})
    empty=RawGitObject('tree',b'');old=base.entries['keep'][1]
    tree=RawGitObject('tree',b'40000 empty\0'+bytes.fromhex(empty.oid)+b'100644 keep\0'+bytes.fromhex(old))
    raw=GitDeltaArtifact.create(base=base,result_commit=commit(tree.oid,base.reference.base_commit),new_objects=(empty,tree),effect=AtomicRefSet('repo',str(uuid4())),limits=LIMITS)
    parsed=GitDeltaArtifact.parse(raw,base=base,limits=LIMITS)
    assert [(c.path,c.after_mode) for c in parsed.change_manifest]==[('empty','40000')]


def test_empty_subtree_deletion_is_visible(tmp_path):
    base=snapshot(tmp_path,{'empty':{},'keep':('100644',b'yes')})
    _,result=delta(base,{'keep':('100644',b'yes')})
    assert [(c.path,c.before_mode,c.after_mode) for c in result.change_manifest]==[('empty','40000',None)]


def test_link_chain_escape_rejected_without_host_dereference(tmp_path):
    base=snapshot(tmp_path,{'safe':('100644',b'yes')})
    after={'safe':('100644',b'yes'),'a/first':('120000',b'../second'),'second':('120000',b'../outside')}
    with pytest.raises(ValueError):delta(base,after)


def test_redundant_base_object_and_wrong_parent_refused(tmp_path):
    base=snapshot(tmp_path,{'keep':('100644',b'yes')})
    tree,objects=tree_objects({'keep':('100644',b'yes'),'new':('100644',b'new')})
    for parent,new in [('0'*40,tuple(objects.values())),(base.reference.base_commit,tuple(objects.values()))]:
        with pytest.raises(ValueError):GitDeltaArtifact.create(base=base,result_commit=commit(tree,parent),new_objects=new,effect=AtomicRefSet('repo',str(uuid4())),limits=LIMITS)


def test_wire_size_limit_does_not_silently_expand_to_raw_budget(tmp_path):
    base=snapshot(tmp_path,{'keep':('100644',b'yes')})
    with pytest.raises(ValueError):delta(base,{'keep':('100644',b'yes'),'new':('100644',b'x'*2000)},limits=replace(LIMITS,max_manifest_bytes=2048))


def test_missing_base_object_never_fetches_or_falls_back(tmp_path):
    from core.workshop_journal.errors import SourceRefused
    base=snapshot(tmp_path,{'keep':('100644',b'yes')});(base.root/'objects'/base.entries['keep'][1]).unlink()
    with pytest.raises(SourceRefused):delta(base,{'keep':('100644',b'yes')})


def test_symlink_and_tree_work_share_one_total_budget(tmp_path):
    base=snapshot(tmp_path,{'target':('100644',b'yes')})
    after={'target':('100644',b'yes'),**{f'link{n}':('120000',b'././././././target') for n in range(10)}}
    with pytest.raises(ValueError,match='walk_budget'):delta(base,after,limits=replace(LIMITS,max_tree_walks=30))
