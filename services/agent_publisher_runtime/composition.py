"""Concrete local components; no startup dispatch, enrollment or qualification."""
from pathlib import Path
from core.agent_publisher.enrolled import EnrolledAuthority
from core.agent_publisher.retained import Retained,JournalRepository
from core.agent_publisher.local_checks import LocalChecks
from core.agent_publisher.local_git import LocalGitTarget
from core.agent_publisher.local_draft import LocalDraftTarget
from core.agent_publisher.git_base import GitDeltaLimits
from core.agent_publisher.git_delta_target import GitDeltaPushTarget,FileCredential
from core.agent_publisher.github_draft import GitHubApi,GitHubDraftTarget
from core.minimoi_actions.grants import GrantStore,CapabilityRule
from .installation import PublisherInstallation,need


def compose_authority(installation,service,connect):
    need(type(installation) is PublisherInstallation,'installation_required')
    installation.unchanged();d=installation.config
    need(service.environment==d['environment'] and service.journal.root.resolve()==Path(d['task_root']),'canonical_task_root')
    need((Path(d['retained_root'])/'objects').is_dir() and (Path(d['retained_root'])/'references').is_dir(),'existing_retained_root')
    kept=Retained(d['retained_root'])
    authority=EnrolledAuthority(connect,pin=installation.pin,journal=service.journal,retained=kept,data_scope=d['data_scope'],
        policy=installation.policy,qualified=installation.qualified,credentials=installation.credential)
    grants=GrantStore({'artifact.publish':CapabilityRule(version=1,exact_approval_required=True,zero_spend=True)})
    repository=JournalRepository(kept,service.journal,grants,data_scope=d['data_scope'],authenticate=authority.authenticate)
    return authority,repository


def compose_local_targets(installation,repository,connect):
    """Only explicit disposable local targets; construction does no publication."""
    installation.unchanged();d=installation.config
    git=LocalGitTarget({ident:(v['path'],v['ref']) for ident,v in d['targets'].items() if v['kind']=='local_git'},repository.kept)
    targets={ident:git for ident,v in d['targets'].items() if v['kind']=='local_git'}
    for ident,v in d['targets'].items():
        if v['kind']=='local_draft':
            prerequisite=v['prerequisite_target_id'];target=d['targets'][prerequisite]
            scoped_git=LocalGitTarget({prerequisite:(target['path'],target['ref'])},repository.kept)
            targets[ident]=LocalDraftTarget(ident,Retained(v['object_root']),repository.kept,repository,scoped_git,connect)
        elif v['kind']=='git_delta':
            # Credential file is named only; read at each use by the git child.
            credential=FileCredential(Path(d['identity_root'])/v['credential']) if 'credential' in v else None
            targets[ident]=GitDeltaPushTarget(target_id=ident,repository_id=v['repository_id'],remote=v['remote'],
                base_stores=v['base_stores'],base_snapshots=v['base_snapshots'],retained=repository.kept,
                limits=GitDeltaLimits(**v['limits']),credential=credential)
    for ident,v in d['targets'].items():
        if v['kind']=='github_draft':
            # Same repository and token file as the prerequisite delta push.
            source=d['targets'][v['prerequisite_target_id']];owner,repo=source['remote'][len('https://github.com/'):-len('.git')].split('/')
            api=GitHubApi(owner,repo,FileCredential(Path(d['identity_root'])/source['credential']))
            targets[ident]=GitHubDraftTarget(target_id=ident,owner=owner,repo=repo,base_branch=v['base_branch'],author_login=v['author_login'],
                repository=repository,git_target=targets[v['prerequisite_target_id']],connect=connect,
                observations=repository.kept,api=api)
    commands={k:tuple(v) for k,v in d['checks'].items()}
    if 'check_runner' in d:
        from services.agent_executor_linux.docker_api import DockerAPI
        from services.agent_executor_linux.build_workspace import WorkspaceImages
        from .isolated_checks import ContainerChecks
        r=d['check_runner']
        checks=ContainerChecks(commands=commands,image=r['image'],engine=DockerAPI(r['engine_socket'],version=r['engine_version']),
            images=WorkspaceImages(),workspace_root=r['workspace_root'],base_snapshots=r['base_snapshots'],
            repository_id=r['repository_id'],limits=GitDeltaLimits(**r['limits']),timeout_s=r['timeout_s'],
            memory_bytes=r['memory_bytes'],cgroup_parent=r.get('cgroup_parent'))
    else:
        checks=LocalChecks(commands,timeout=d['timeout_s'])
    return checks,targets


class BoardPolicyProjection:
    """Safe callable for PublicationObserver, using fresh read-only transactions.

    The connector must return a fresh dedicated connection. No credential file,
    TaskService, retained writer or lifecycle constructor is used here.
    """
    def __init__(self,installation,connect):
        from services.partnership_tasks.agent_work_pg import CurrentPin
        need(type(installation) is PublisherInstallation,'installation_required')
        self.installation=installation
        d=installation.config
        self.pin=CurrentPin(connect,installation=d['installation'],environment=d['environment'],
                            epoch=d['restore_epoch'],principal=d['principal'])

    def __call__(self,pub,task):
        from services.partnership_tasks.agent_work_sources import Scope
        d=self.installation.config
        scope=Scope(pub.installation_id,pub.environment,pub.restore_epoch,pub.principal_id,(task.data_scope,))
        with self.pin.transaction(scope) as cur:
            result=self.installation.read_policy(cur.connection,pub,task)
            # Detect a config/activation switch while projecting, then CurrentPin
            # performs the independent final epoch recheck on context exit.
            self.installation.active(cur.connection,readonly=True)
            return result
