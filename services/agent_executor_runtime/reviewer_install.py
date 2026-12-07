"""Installer only: the reviewer seat beside an already installed executor.

Everything both installations must agree on (board, journal, images, network,
relay, policy) is read from the first installation's own verified files; only
the names in reviewer.json are new. Steps, in order, each run by root:

  seat      state directories, ownership store and an empty worker home
  sign-in   interactive provider sign-in into that home, by the owner
  register  the review profile with its retained closure, and the host files
  enroll    one review task: card, session, binding, qualification, credential

The first three can be repeated, also after a stop at any point. register again
follows a changed first installation. enroll is per review task and lasts under
an hour; it needs an independent observer's evidence for exactly this runtime
and never produces that evidence itself. It starts nothing. Every file the
reviewer then runs from is its own copy, so a later change to the first
installation cannot keep the reviewer's watchdog from containing a launch.
No provider credential is read, copied or printed.
"""
from dataclasses import asdict,dataclass,replace
from pathlib import Path
import time

from core.mc_delegation_runner import container_backend as contracts
from services.agent_executor_linux import build_workspace as bw,registry as r
from services.agent_executor_operator.profile import EDITION_CHECKOUT,EDITION_COMMIT,Profile
from services.agent_executor_streams.__main__ import REVIEWER_CONFIG as STREAMS
from .closure import RuntimeClosure
from .configuration import CONFIG,REVIEWER_CONFIG,decode,load,need,private_bytes
from .factory import separate
from .seat_install import Seat,encoded,entry,label,put,step


@dataclass(frozen=True)
class Paths:
    first:str=CONFIG
    config:str=REVIEWER_CONFIG
    streams:str=STREAMS
    files:str='/etc/minimoi/executor-reviewer'
    state:str='/var/lib/minimoi/executor-reviewer'


class Reviewer(Seat):
    NAME,TITLE,PROFILE,PROPOSAL='reviewer','Independent reviewer',contracts.REVIEW_PROFILE,'independent-review'
    EVIDENCE='reviewer-qualification-evidence/1'
    CGROUPS={'cli':'minimoi-exec-review-cli.slice','tools':'minimoi-exec-review-tools.slice'}

    def __init__(self,paths=Paths(),kernel=None):
        super().__init__(paths,kernel)
        self.first=self.shared=load(paths.first);self.first_profile=Profile(**self.first.json('profile'))
        need(self.first_profile.profile_id==contracts.PROFILE,'first_executor_profile')
        g=self.given=decode(private_bytes(str(self.files/'reviewer.json')))
        need(type(g) is dict and set(g)=={'schema','host_id','operator_id','seat','worker_ref','worker_identity_ref'}
             and g['schema']=='reviewer-seat/1','reviewer_input')
        need(all(label(g[k]) for k in set(g)-{'schema'}),'reviewer_input')
        d=self.first.document
        need(g['host_id']!=d['host_id'] and g['operator_id']!=d['operator_id'],'reviewer_shares_identity')
        self.root=Path(self.first.json('streams')['registry_directory'])

    def seat(self):
        need(self.given['worker_ref']!=self.first_profile.worker_auth_ref and self.given['worker_identity_ref']!=
             r.worker_identity(self.root,self.first_profile.worker_auth_ref,deadline=time.monotonic()+10),'reviewer_shares_sign_in')
        return self._seat()

    def _host(self,values):
        first=self.first.json('host')
        return dict(first,host_id=self.given['host_id'],artifact_root=str(self.state/'artifacts'),
            workspace_root=str(self.state/'workspace'),authority=dict(first['authority'],values=str(values)),
            capabilities=[f'repo:{self.first_profile.repository_id}','scope:research','actor:claude-code',contracts.REVIEW_CAPABILITY])

    def sign_in_command(self,docker='/usr/bin/docker'):
        network=r._profile(self.root,self.first_profile.digest,time.monotonic()+5)['network_id']
        return self._sign_in(self.first_profile.cli_image,network,docker)

    def register(self):
        with self._stopped():return self._register()

    def _register(self):
        end=time.monotonic()+120;d,f,g=self.first.document,self.first_profile,self.given
        RuntimeClosure(str(self.root),f,d['host_id'],d['operator_id']).verify()
        first=r._profile(self.root,f.digest,end)
        profile=self._profile_closure(replace(f,commit=EDITION_COMMIT,checkout_ref=EDITION_CHECKOUT,worker_auth_ref=g['worker_ref'],
            profile_id=self.PROFILE),checkout=None,projection=r.EDITION_PROJECTION,relay=first['relay_manifest'],
            image_environments=first['image_environments'],network_id=first['network_id'],deadline=end)
        streams=dict(self.first.json('streams'),**{k+'_directory':str(self.state/v) for k,v in
                     (('ownership','ownership'),('evidence','evidence'),('state','streams'))})
        put(self.files/'profile.json',encoded(asdict(profile)));put(self.paths.streams,encoded(streams));self._hosts()
        return {'profile_digest':profile.digest,'runtime_digest':self._requirement(profile).runtime_digest,
            'publisher_review_runner':dict(registry_root=str(self.root),ownership_directory=streams['ownership_directory'],
                profile_digest=profile.digest,author_worker_ref=f.worker_auth_ref,repository_id=f.repository_id,
                limits=asdict(bw.limits()))}

    def _current(self,profile):
        f=self.first_profile
        return replace(profile,commit=f.commit,checkout_ref=f.checkout_ref,worker_auth_ref=f.worker_auth_ref,profile_id=f.profile_id,
                       config_digest=f.config_digest)==f

    def _accept(self,config):separate(self.first,config)


def main(argv):return step(argv,Reviewer,{'seat':0,'sign-in':0,'register':0,'enroll':2})


if __name__=='__main__':entry(main)
