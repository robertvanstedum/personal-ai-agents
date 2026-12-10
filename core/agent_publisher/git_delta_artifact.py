"""V2 base-aware Git delta construction/validation. No execution or authority."""
from dataclasses import dataclass,asdict
import base64
import hashlib
from types import MappingProxyType
from .contracts import require,uuid
from .retained import encoded
from .git_artifact import _json,OID
from .git_base import RawGitObject,GitDeltaLimits,BaseSnapshot,BaseSnapshotRef,commit_header,walk_tree

__all__=['RawGitObject','GitDeltaLimits','AtomicRefSet','GitDeltaArtifact','ValidatedGitDelta']


@dataclass(frozen=True)
class AtomicRefSet:
    repository_id: str
    operation_id: str

    def __post_init__(self):
        import re
        require(type(self.repository_id) is str and re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}',self.repository_id)
                and uuid(self.operation_id),'delta_effect')

    def document(self):
        return dict(repository_id=self.repository_id,operation_id=self.operation_id,
                    branch='refs/heads/publisher/'+self.operation_id,marker='refs/minimoi-effects/'+self.operation_id,
                    expected_branch='absent',expected_marker='absent',atomic=True,marker_format='minimoi.git-effect/1')


@dataclass(frozen=True)
class Change:
    path: str
    before_mode: str | None
    before_oid: str | None
    after_mode: str | None
    after_oid: str | None


@dataclass(frozen=True)
class ValidatedGitDelta:
    artifact_sha256: str
    base_reference: BaseSnapshotRef
    result_commit_oid: str
    result_tree_oid: str
    effect: AtomicRefSet
    effect_sha256: str
    new_objects: object
    change_manifest: tuple[Change,...]
    change_manifest_sha256: str
    bytes: bytes


class GitDeltaArtifact:
    @staticmethod
    def create(*,base,result_commit,new_objects,effect,limits):
        require(type(base) is BaseSnapshot and type(result_commit) is RawGitObject and result_commit.kind=='commit'
                and type(new_objects) is tuple and type(effect) is AtomicRefSet and type(limits) is GitDeltaLimits,'delta_configuration')
        require(len(new_objects)+1<=limits.max_new_objects,'delta_object_count')
        tree,parents=commit_header(result_commit.data);require(parents==(base.reference.base_commit,),'delta_parent')
        rows=[];seen=set();total=0
        for obj in (result_commit,*new_objects):
            require(type(obj) is RawGitObject and len(obj.data)<=limits.max_object_bytes and obj.oid not in seen,'delta_new_object')
            total+=len(obj.data);require(total<=limits.max_new_raw_bytes,'delta_raw_size');seen.add(obj.oid)
            rows.append(dict(oid=obj.oid,kind=obj.kind,data_base64=base64.b64encode(obj.data).decode()))
        doc=dict(schema='minimoi.git-artifact/2',base=asdict(base.reference),result_commit=result_commit.oid,
                 result_tree=tree,effect=effect.document(),objects=sorted(rows,key=lambda r:r['oid']))
        raw=encoded(doc);GitDeltaArtifact.parse(raw,base=base,limits=limits);return raw

    @staticmethod
    def parse(raw,*,base,limits):
        require(type(raw) is bytes and type(base) is BaseSnapshot and type(limits) is GitDeltaLimits
                and 0<len(raw)<=limits.max_manifest_bytes,'delta_configuration')
        base_entries=base.verify_contents(limits=limits)
        doc=_json(raw);require(type(doc) is dict and set(doc)=={'schema','base','result_commit','result_tree','effect','objects'}
                              and doc['schema']=='minimoi.git-artifact/2' and encoded(doc)==raw,'delta_canonical')
        require(doc['base']==asdict(base.reference),'delta_base_binding')
        e=doc['effect'];require(type(e) is dict,'delta_effect')
        effect=AtomicRefSet(e.get('repository_id'),e.get('operation_id'))
        require(effect.document()==e and effect.repository_id==base.reference.repository_id,'delta_effect_binding')
        require(all(type(doc[k]) is str and OID.fullmatch(doc[k]) for k in ('result_commit','result_tree')),'delta_result')
        require(type(doc['objects']) is list and 0<len(doc['objects'])<=limits.max_new_objects,'delta_object_count')
        objects={};metadata={};total=0
        for row in doc['objects']:
            require(type(row) is dict and set(row)=={'oid','kind','data_base64'} and type(row['oid']) is str and OID.fullmatch(row['oid'])
                    and row['kind'] in ('commit','tree','blob') and type(row['data_base64']) is str
                    and len(row['data_base64'])<=4*((limits.max_object_bytes+2)//3),'delta_new_object')
            data=base64.b64decode(row['data_base64'],validate=True);obj=RawGitObject(row['kind'],data);total+=len(data)
            require(obj.oid==row['oid'] and obj.oid not in objects and base.metadata(obj.oid) is None
                    and len(data)<=limits.max_object_bytes and total<=limits.max_new_raw_bytes
                    and base64.b64encode(data).decode()==row['data_base64'],'delta_object_binding')
            objects[obj.oid]=obj;metadata[obj.oid]=dict(kind=obj.kind,size=len(data))
        require([r['oid'] for r in doc['objects']]==sorted(objects),'delta_object_order')
        commits=[oid for oid,obj in objects.items() if obj.kind=='commit']
        require(commits==[doc['result_commit']],'delta_commit_set')
        tree,parents=commit_header(objects[doc['result_commit']].data)
        require(tree==doc['result_tree'] and parents==(base.reference.base_commit,),'delta_parent')
        def meta(oid):return metadata.get(oid) or base.metadata(oid)
        def read(oid,kind):
            if oid in objects:
                require(objects[oid].kind==kind,'delta_object_type');return objects[oid].data
            return base.read(oid,kind)
        result,visited=walk_tree(tree,read=read,metadata=meta,limits=limits)
        require((visited|{doc['result_commit']}) & set(objects)==set(objects),'delta_extra_object')
        changes=[]
        # Include directories too: empty-tree additions/deletions must remain
        # visible even when there is no changed leaf below them.
        before=base_entries
        after=result
        for path in sorted(set(before)|set(after)):
            old=before.get(path);new=after.get(path)
            if old!=new:changes.append(Change(path,*(old or (None,None)),*(new or (None,None))))
        base.recheck()
        return ValidatedGitDelta(hashlib.sha256(raw).hexdigest(),base.reference,doc['result_commit'],tree,effect,
            hashlib.sha256(encoded(e)).hexdigest(),MappingProxyType(objects),tuple(changes),
            hashlib.sha256(encoded([asdict(c) for c in changes])).hexdigest(),raw)
