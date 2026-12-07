"""Retained physical qualification configuration, not self-issued qualification."""
from dataclasses import asdict,dataclass
import hashlib
import json
from pathlib import Path
import time
from services.agent_executor_operator.profile import Profile
from services.agent_executor_linux import registry as retained
from .configuration import need,OPERATION,TRANSPORT

QUALIFICATION_FILE='runtime-qualification.json'

@dataclass(frozen=True)
class RuntimeClosure:
    registry_root:str
    profile:Profile
    host_id:str
    operator_id:str
    def verify(self):
        need(type(self.profile) is Profile)
        root=retained._root(self.registry_root);end=time.monotonic()+2
        doc=retained._profile(root,self.profile.digest,end)
        need(doc['profile']==asdict(self.profile),'runtime_profile_changed')
        for key in ('code_manifest','config_manifest','relay_manifest'):
            retained._source_closure(root,doc[key],end)
        retained._build_receipt(root,doc['build_manifest'],self.profile,doc['code_manifest'],doc['config_manifest'],
            doc['relay_manifest'],retained.checkout_projection(doc),end)
        need(doc['code_manifest']==self.profile.code_digest and doc['config_manifest']==self.profile.config_digest)
        manifest=retained._json(root/'closures'/(self.profile.config_digest[7:]+'.json'),end)
        need(QUALIFICATION_FILE in manifest['files'],'runtime_qualification_configuration_missing')
        key=hashlib.sha256(QUALIFICATION_FILE.encode()).hexdigest()
        raw=retained._read(root/'closures'/(self.profile.config_digest[7:]+'.sources')/key,limit=65536,deadline=end)
        facts=json.loads(raw);profile=asdict(self.profile);profile.pop('config_digest') # no hash cycle
        need(facts=={'schema':'executor-qualification-configuration/1','profile':profile,
            'host_id':self.host_id,'operator_id':self.operator_id,'transport_ref':TRANSPORT,
            'work_kind':'task','operation':OPERATION,'checkout_projection_sha256':retained.checkout_projection(doc),
            'network_id':doc['network_id'],'cgroup_parents':doc['cgroup_parents'],
            'image_environments':doc['image_environments'],'relay_manifest':doc['relay_manifest']},
            'runtime_qualification_configuration_mismatch')
        return self
    def edition(self,intent):
        """Before anything is allocated: an engine create that fails for a missing
        tree or mount stays an unresolved allocation and holds the seat."""
        if self.profile.profile_id==retained.REVIEW:
            retained.edition_ready(self.registry_root,intent.repository_id,intent.commit,
                mounts=retained.ReadOnlyCheckoutMount(),deadline=time.monotonic()+1)
    def requirement(self,requirement):
        need(requirement.profile==self.profile.profile_id
             and requirement.image_sha256==self.profile.cli_image[7:]
             and requirement.adapter_sha256==self.profile.code_digest[7:]
             and requirement.config_sha256==self.profile.config_digest[7:],
             'runtime_qualification_requirement_mismatch')
