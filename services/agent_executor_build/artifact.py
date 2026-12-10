"""Explicit typed publisher v2 boundary; no fallback artifact or approval ledger."""
from dataclasses import dataclass
import hashlib
from .tree import need
from .git_tree import objects,commit

@dataclass(frozen=True,repr=False)
class BuildArtifact:
    raw:bytes
    request_id:str
    generation:int
    launch_id:str
    intent_digest:str
    base_commit:str
    result_commit:str
    observation_sha256:str
    profile_digest:str
    @property
    def sha256(self):return hashlib.sha256(self.raw).hexdigest()


def encode_delta(*,base,entries,effect,limits,request_id,generation):
    # Exact approved publisher dependency. No locally invented v2 substitute.
    from core.agent_publisher.git_base import BaseSnapshot
    from core.agent_publisher.git_delta_artifact import GitDeltaArtifact,RawGitObject,GitDeltaLimits
    need(type(base) is BaseSnapshot and type(limits) is GitDeltaLimits,'publisher_base_required')
    tree,all_objects=objects(entries)
    result=RawGitObject('commit',commit(tree,base.reference.base_commit,request_id,generation))
    added=tuple(RawGitObject(kind,raw) for oid,(kind,raw) in sorted(all_objects.items()) if not base.contains(oid,kind))
    raw=GitDeltaArtifact.create(base=base,result_commit=result,new_objects=added,effect=effect,limits=limits)
    checked=GitDeltaArtifact.parse(raw,base=base,limits=limits)
    need(checked.result_commit_oid==result.oid and checked.result_tree_oid==tree,'publisher_artifact_mismatch')
    return raw,result.oid


def submit(*,artifact,intent,authority,broker,publication,author_token):
    """Trusted controller path before result close; current canonical task checked.

    Author identity is resolved by existing EvidenceBroker. No worker Identity,
    grant issuance, result transition or publication dispatch is accepted here.
    """
    from core.agent_publisher.retained import EvidenceBroker
    from core.agent_publisher.contracts import Publication
    from services.agent_executor_runtime.authority import LaunchAuthority
    need(type(artifact) is BuildArtifact and type(authority) is LaunchAuthority
         and type(broker) is EvidenceBroker and type(publication) is Publication,'typed_publication_boundary')
    need((artifact.request_id,artifact.generation,artifact.launch_id,artifact.intent_digest,artifact.profile_digest)==
         (intent.request_id,intent.generation,intent.launch_id,intent.digest,intent.profile_digest),'artifact_original_intent')
    checked=authority.check(intent,renew=False)
    need((publication.task_id,publication.principal_id,publication.environment,publication.base_revision,
          publication.result_revision,publication.artifact_sha256)==
         (checked.task_id,intent.principal,intent.environment,artifact.base_commit,artifact.result_commit,artifact.sha256),
         'publication_task_artifact_mismatch')
    broker.submit(author_token,publication,artifact.raw)
