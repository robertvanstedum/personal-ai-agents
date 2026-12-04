"""Actual retained source bytes; synthetic Linux mount/kernel fixture only."""
from dataclasses import asdict,replace
import hashlib
import json
from pathlib import Path
import time
import pytest
from tests.agent_executor_linux.test_registry import source,registered
from services.agent_executor_linux import registry as r
from services.agent_executor_operator.profile import Profile
from services.agent_coordinator.installed_admission import Requirement
from services.agent_executor_runtime.closure import RuntimeClosure,QUALIFICATION_FILE
from services.agent_executor_runtime.configuration import RuntimeRefused,OPERATION,TRANSPORT


def test_real_retained_configuration_binds_both_images_and_operation(registered,tmp_path):
    registry,intent,plans=registered;root=registry.root;end=time.monotonic()+20
    old=r._profile(root,plans['cli']['labels']['profile'],end);profile=Profile(**old['profile'])
    with pytest.raises(RuntimeRefused):RuntimeClosure(str(root),profile,'host-a','operator').verify()
    values=asdict(profile);values.pop('config_digest')
    facts={'schema':'executor-qualification-configuration/1','profile':values,'host_id':'host-a','operator_id':'operator',
        'transport_ref':TRANSPORT,'work_kind':'task','operation':OPERATION,
        'checkout_projection_sha256':old['checkout']['projection_sha256'],'network_id':old['network_id'],
        'cgroup_parents':old['cgroup_parents'],'image_environments':old['image_environments'],'relay_manifest':old['relay_manifest']}
    src=tmp_path/'sources';src.mkdir(mode=0o700);raw=r.canonical(facts);(src/QUALIFICATION_FILE).write_bytes(raw)
    manifest=tmp_path/'runtime-config.json';manifest.write_bytes(r.canonical({'files':{QUALIFICATION_FILE:r.sha(raw)}}))
    config=r.install_closure(root,manifest,r.sha(manifest.read_bytes()),source_root=src,deadline=end)
    profile=replace(profile,config_digest=config)
    build={'schema':'retained-executor-build/1','images':{'cli':profile.cli_image,'tools':profile.tools_image},
        'code_manifest':profile.code_digest,'config_manifest':config,'relay_manifest':old['relay_manifest'],
        'relay_ref':profile.relay_ref,'checkout_projection_sha256':old['checkout']['projection_sha256']}
    manifest=tmp_path/'build.json';manifest.write_bytes(r.canonical(build))
    receipt=r.install_closure(root,manifest,r.sha(manifest.read_bytes()),kind='build',deadline=end)
    r.register_profile(root,profile,checkout=old['checkout'],code_manifest=profile.code_digest,config_manifest=config,
        relay_manifest=old['relay_manifest'],build_manifest=receipt,image_environments=old['image_environments'],
        network_id=old['network_id'],cgroup_parents=old['cgroup_parents'],kernel=registry.kernel,deadline=end)
    closure=RuntimeClosure(str(root),profile,'host-a','operator');assert closure.verify() is closure
    closure.requirement(Requirement('proposal','execute',profile.profile_id,profile.cli_image[7:],profile.code_digest[7:],config[7:]))
    with pytest.raises(RuntimeRefused):RuntimeClosure(str(root),profile,'other-host','operator').verify()
    with pytest.raises(RuntimeRefused):closure.requirement(Requirement('proposal','execute',profile.profile_id,'9'*64,profile.code_digest[7:],config[7:]))
