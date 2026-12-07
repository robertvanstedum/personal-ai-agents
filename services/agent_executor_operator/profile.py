"""Trusted retained profile; never constructed from LaunchIntent/tool arguments."""
from dataclasses import dataclass,asdict
import hashlib
import json
import re


REVIEW='claude-subscription-review-v1'
# A review profile is qualified once and names no commit of its own. Each launch
# names the edition's result commit; the registry resolves only the checkout
# registered for exactly that repository and commit.
EDITION_COMMIT='0'*40
EDITION_CHECKOUT='registered-edition'

# Each retained profile's fixed tools command profile. Review uses the research
# entrypoints over a readonly checkout of the edition's result commit.
TOOLS_PROFILES={'claude-subscription-research-v1':'research-tools-v1',
               'claude-subscription-build-v1':'build-tools-v1',
               'claude-subscription-review-v1':'review-tools-v1'}


@dataclass(frozen=True)
class Profile:
    principal: str
    repository_id: str
    commit: str
    cli_image: str
    tools_image: str
    code_digest: str
    config_digest: str
    egress_digest: str
    checkout_ref: str
    worker_auth_ref: str
    relay_ref: str
    profile_id: str = 'claude-subscription-research-v1'
    environment: str = 'dev'

    def __post_init__(self):
        if self.profile_id not in ('claude-subscription-research-v1','claude-subscription-build-v1','claude-subscription-review-v1') or self.environment!='dev':raise ValueError('profile_refused')
        for value in (self.cli_image,self.tools_image,self.code_digest,self.config_digest,self.egress_digest):
            if not re.fullmatch('sha256:[0-9a-f]{64}',value):raise ValueError('immutable_profile_digest_required')
        if self.cli_image==self.tools_image:raise ValueError('separate_images_required')
        for value in (self.principal,self.repository_id,self.checkout_ref,self.worker_auth_ref,self.relay_ref):
            if not re.fullmatch('[A-Za-z0-9_.:-]{1,128}',value):raise ValueError('registered_reference_required')
        if not re.fullmatch('(?:[0-9a-f]{40}|[0-9a-f]{64})',self.commit):raise ValueError('retained_commit_required')
        if (self.profile_id==REVIEW)!=(self.commit==EDITION_COMMIT) or (self.profile_id==REVIEW)!=(self.checkout_ref==EDITION_CHECKOUT):
            raise ValueError('review_edition_per_launch')

    @property
    def digest(self):
        return 'sha256:'+hashlib.sha256(json.dumps(asdict(self),sort_keys=True,separators=(',',':')).encode()).hexdigest()

    def matches(self,intent):
        commit=intent.commit!=EDITION_COMMIT if self.profile_id==REVIEW else intent.commit==self.commit
        return commit and all(getattr(self,k)==getattr(intent,k) for k in
                   ('principal','repository_id','profile_id','environment')) and self.digest==intent.profile_digest

    def spec(self,intent,operator_id,role):
        """Immutable engine plan. References resolve only in privileged adapter.

        Engine must validate effective inspect against EVERY field before start.
        Qualified CLI egress/relay adapter is required; no network flags here.
        """
        labels={'operator':operator_id,'launch':intent.launch_id,'intent':intent.digest,
                'profile':self.digest,'principal':self.principal,'environment':self.environment,
                'repository':self.repository_id,'commit':intent.commit if self.profile_id==REVIEW else self.commit,'role':role}
        common=dict(name='minimoi-exec-'+intent.launch_id+'-'+role,role=role,labels=labels,
            image=self.cli_image if role=='cli' else self.tools_image,
            uid=65531 if role=='cli' else 65532,readonly_root=True,privileged=False,
            cap_drop=['ALL'],no_new_privileges=True,restart='no',pid_mode='private',ipc='none',
            pids_limit=32,memory_bytes=536870912,memory_swap_bytes=536870912,nano_cpus=1000000000,
            docker_socket=False,host_home=False,relay_ref=self.relay_ref,code_digest=self.code_digest,
            config_digest=self.config_digest)
        build=self.profile_id=='claude-subscription-build-v1'
        tools_profile=TOOLS_PROFILES[self.profile_id]
        if role=='tools':
            common.update(network='none',checkout_ref=self.checkout_ref,checkout_readonly=True,auth_ref=None,
                command_profile=tools_profile)
            if build:common.update(memory_bytes=2147483648,memory_swap_bytes=2147483648)
        else:
            common.update(network='qualified-subscription-egress',egress_digest=self.egress_digest,
                checkout_ref=None,auth_ref=self.worker_auth_ref,command_profile=self.profile_id)
        return common
