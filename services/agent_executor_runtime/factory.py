"""Concrete installed controller/watchdog construction, never model-provided wiring."""
from dataclasses import dataclass
import os
from pathlib import Path
import sqlite3
import time

from core.mc_delegation_runner import container_backend as contracts
from services.agent_executor_operator.core import Operator
from services.agent_executor_operator.profile import Profile
from services.agent_executor_operator.store import Store
from services.agent_executor_operator.watchdog import LinuxClock
from services.agent_executor_linux.adapter import LinuxEngine
from services.agent_executor_linux.docker_api import DockerAPI
from services.agent_executor_linux.physical import LinuxCgroups,PhysicalEvidence
from services.agent_executor_linux.registry import FilesystemRegistry,ReadOnlyCheckoutMount
from services.agent_executor_streams.authority import Authority as StreamAuthority
from services.agent_executor_streams.rpc import Client
from services.agent_executor_streams.__main__ import configuration as stream_configuration
from .authority import LaunchAuthority
from .closure import RuntimeClosure
from .configuration import Configuration,need,private_bytes,OPERATION,TRANSPORT,directory

@dataclass(repr=False)
class Physical:
    ownership:Store
    clock:LinuxClock
    engine:LinuxEngine
    profile:Profile
    closure:RuntimeClosure


def validate(config):
    """Read-only installed-state check. No Store/Journal constructor or SQL writes."""
    need(type(config) is Configuration);config.verify()
    profile=Profile(**config.json('profile'));doc=config.document
    need((profile.principal,profile.environment)==(doc['principal'],doc['environment']))
    streams=stream_configuration(config.path('streams'))
    need(streams==config.json('streams'),'stream_configuration_changed')
    for name,path in streams.items():
        if name.endswith('_directory'):
            fd=directory(path);os.close(fd)
    fd=directory(str(Path(streams['docker_socket']).parent));os.close(fd)
    ownership=Path(streams['ownership_directory'])/'ownership.sqlite'
    st=ownership.lstat();need(ownership.is_file() and not ownership.is_symlink() and st.st_uid==os.geteuid() and not st.st_mode&0o077)
    # Missing ownership database is not an invitation to forget original IDs.
    c=sqlite3.connect(ownership.as_uri()+'?mode=ro',uri=True,timeout=.25)
    try:
        need(c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='allocations'").fetchone() is not None)
        need(c.execute('SELECT count(*) FROM allocations').fetchone()[0]<=256)
    finally:c.close()
    closure=RuntimeClosure(streams['registry_directory'],profile,doc['host_id'],doc['operator_id']).verify()
    return profile,streams,closure


def physical(config):
    profile,streams,closure=validate(config)
    ownership=Store(streams['ownership_directory']);clock=LinuxClock();kernel=LinuxCgroups()
    need(kernel._boot()==clock.boot_id)
    api=DockerAPI(streams['docker_socket'],version=streams['docker_api_version'])
    evidence=PhysicalEvidence(streams['evidence_directory'])
    registry=FilesystemRegistry(root=streams['registry_directory'],ownership=ownership,kernel=kernel,mounts=ReadOnlyCheckoutMount())
    authority=StreamAuthority(ownership,registry,api,evidence,kernel)
    client=Client(str(Path(streams['state_directory'])/'control.sock'),0,authority)
    engine=LinuxEngine(api=api,ownership=ownership,registry=registry,custodian=client,evidence=evidence,kernel=kernel,clock=clock)
    return Physical(ownership,clock,engine,profile,closure)


class WatchdogOnly:
    """Concrete containment-only role; never grants execution or renewal."""
    def qualified(self,profile,intent):return False


def compose_watchdog(config):
    p=physical(config)
    return Operator(contracts=contracts,store=p.ownership,engine=p.engine,profiles=(p.profile,),
        qualification=WatchdogOnly().qualified,clock=p.clock,operator_id=config.document['operator_id'])


@dataclass(repr=False)
class Controller:
    runtime:object
    lock:object
    authority:LaunchAuthority
    def close(self):
        try:self.runtime.stop_contact()
        finally:self.lock.release()


def compose_controller(config):
    from core.mc_delegation_runner import cli,host as host_module
    from core.mc_delegation_runner.dispatcher_adapter import StoreDispatcherV2
    from core.mc_delegation_dispatcher.store import DispatcherStore,Authority
    from core.minimoi_actions.installation import EpochPin
    from core.minimoi_actions.agent_directory import AgentDirectory,InstalledRoute
    from services.partnership_tasks.service import TaskService
    from services.partnership_tasks.auth import Bindings
    from services.agent_coordinator.executor_admission import ExecutorAdmissions,ExecutorMapping
    from services.agent_coordinator.installed_admission import CurrentPolicy,StoredQualifications,Requirement
    import psycopg2

    p=physical(config);d=config.document;pin=EpochPin(d['installation'],d['environment'],d['restore_epoch'])
    host=host_module.load(Path(config.path('host')))
    need((host.host_id,host.runner_id,host.principal,host.environment)==
         (d['host_id'],d['host_id']+':runner',d['principal'],d['environment']))
    need(set(host.roles)=={'worker'} and set(host.actors())=={'claude-code'} and set(host.scopes())=={'research'}
         and host.clock_check and host.effect_sink is None,'dedicated_root_controller_required')
    need((contracts.REVIEW_CAPABILITY in host.capabilities)==(p.profile.profile_id==contracts.REVIEW_PROFILE),
         'reviewer_seat_capability')
    if p.profile.profile_id==contracts.REVIEW_PROFILE:
        from services.agent_executor_linux.review_checkout import ReadOnlyBind,remount_editions
        remount_editions(p.closure.registry_root,binds=ReadOnlyBind(),deadline=time.monotonic()+60)
    need(host.authority.transport=='dsn' and str(host.authority.dsn_file)==d['database_dsn_file']
         and str(host.authority.values)==config.path('authority'),'canonical_authority_configuration_required')
    for path in (host.artifact_root,host.workspace_root,host.bundle_root,*host.mirrors.values()):
        fd=directory(str(path));os.close(fd)
    # Read only in this trusted controller; never passed to worker image/env.
    dsn=private_bytes(d['database_dsn_file'],limit=16384).decode().strip();need(dsn and '\x00' not in dsn)
    def connect():
        return psycopg2.connect(dsn,connect_timeout=2,application_name='minimoi-enrolled-executor',
            options='-c statement_timeout=1500 -c lock_timeout=500 -c idle_in_transaction_session_timeout=3000')
    authority=Authority.parse(config.json('authority'));need(authority.speaks_v2)
    routes=(InstalledRoute(TRANSPORT,p.profile.profile_id,('task',),(OPERATION,),(('task',OPERATION),)),)
    directory_authority=AgentDirectory(routes) # Describes this implementation; inserts/enrolls NOTHING.
    service=TaskService(d['journal']['path'],d['environment'],Bindings(config.json('task_bindings')))
    requirements=tuple(Requirement(**r) for r in config.json('qualifications'))
    qualified=StoredQualifications(requirements)
    mappings=tuple(ExecutorMapping(**m) for m in config.json('executor_mappings'))
    for mapping in mappings:
        for path in (mapping.descriptor_path,mapping.credential_path):
            fd=directory(str(Path(path).parent));os.close(fd)
    admissions=ExecutorAdmissions(service,pin=pin,principal=d['principal'],data_scope=d['data_scope'],
        hosts=config.json('host_inventory'),mappings=mappings,
        policy=CurrentPolicy(config.path('policy'),config.path('policy_authority'),d['environment']),
        qualified=qualified,directory=directory_authority)
    store=DispatcherStore.enrolled(connect,scope_adapter=admissions.scope,principal=d['principal'],
        environment=d['environment'],authority=authority,grants=cli._grant_store(host))
    launch=LaunchAuthority(store=store,admissions=admissions,profile=p.profile,ownership=p.ownership,closure=p.closure,
        clock=p.clock,host_id=d['host_id'],output_limit_bytes=d['output_limit_bytes'],clock_bound_s=d['clock_bound_s'])
    operator=Operator(contracts=contracts,store=p.ownership,engine=p.engine,profiles=(p.profile,),
        qualification=launch.qualified,clock=p.clock,operator_id=d['operator_id'])
    backend=contracts.Backend(operator,d['operator_id'],p.profile.digest,p.profile.profile_id)
    def db_clock():
        conn=connect()
        try:
            with conn.cursor() as cur:cur.execute('SELECT clock_timestamp()');return cur.fetchone()[0]
        finally:conn.close()
    auth,lock=cli._start(host)
    try:
        need(auth==authority,'authority_configuration_changed');config.verify()
        runtime=cli.runtime_for(host,authority,cli.CountingDispatcher(StoreDispatcherV2(store)),
            authority_clock=db_clock,subscription_research=True,container_backend=backend,container_authority=launch)
        runtime.cfg.max_output_bytes=d['output_limit_bytes'];runtime.clock_bound_s=d['clock_bound_s']
        return Controller(runtime,lock,launch)
    except BaseException:lock.release();raise
