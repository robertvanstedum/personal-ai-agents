"""Trusted unattended resolver for existing conversation, floor and JobStore data.

No Flask context, portal startup, epoch, network, relay, provider or publisher.
Only trusted operator configuration selects roots/principal/environment/routes.
Queued jobs are execution-held until a separately qualified execution consumer.
"""
from dataclasses import dataclass
from pathlib import Path
from contextlib import contextmanager, ExitStack
import json
import os

from core.mc_tools import build_brief, job_starts
from core.mc_tools.policy import PolicySource
from core.mc_tools.proposals import ToolProposals
from minimoi_portal.guild_ui.jobs import JobManager, JobStore, CONV_RE, JOB_RE, ACTIVE
from minimoi_portal.guild_ui.stores import FloorStores
from .local_gate import file_lock


def bounded_read(path, cap):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        import stat
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError('regular local file required')
        chunks, remaining = [], cap + 1
        while remaining:
            chunk = os.read(fd, min(65536, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        if remaining == 0:
            raise ValueError('local read limit exceeded')
        return b''.join(chunks)
    finally:
        os.close(fd)


@dataclass(frozen=True)
class ResolverConfig:
    installation: str
    environment: str
    principal: str
    guild_dir: str
    gate_dir: str
    policy_path: str
    authority_path: str
    base_floor: str = 'shop-floor'
    artifact_root: str | None = None
    artifact_scope: str = 'shared'
    enabled: bool = False
    agents: tuple = ()
    build_enabled: bool = False
    max_files: int = 1000
    lock_timeout_s: float = .5

    def __post_init__(self):
        from .store import _name
        for value in (self.installation, self.principal, self.base_floor, self.artifact_scope):
            _name(value)
        if self.environment not in ('dev', 'prod') or type(self.enabled) is not bool or type(self.build_enabled) is not bool:
            raise ValueError('invalid recovery scope')
        for value in (self.guild_dir, self.gate_dir, self.policy_path, self.authority_path):
            if not Path(value).is_absolute():
                raise ValueError('trusted absolute paths required')
        if self.artifact_root is not None and not Path(self.artifact_root).is_absolute():
            raise ValueError('absolute artifact root required')
        if (type(self.max_files) is not int or not 1 <= self.max_files <= 10000
                or not .01 <= self.lock_timeout_s <= 2):
            raise ValueError('invalid local bounds')
        if set(self.agents) - {'claude-code', 'codex'}:
            raise ValueError('unconfigured agent route')


class BoundedJobStore(JobStore):
    def __init__(self, config):
        super().__init__(config.guild_dir)
        self.config = config

    @contextmanager
    def _lock(self, cid, jid):
        path = Path(self._path(cid, jid))
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with file_lock(str(path.with_suffix('.lock')), self.config.lock_timeout_s):
            yield

    def _read(self, cid, jid):
        try:
            return json.loads(bounded_read(self._path(cid, jid), 256*1024))
        except FileNotFoundError:
            return None

    def active(self):
        # Bound both directory visits and payload bytes; over-limit is a held start.
        result, visited = [], 0
        if not Path(self.root).exists():
            return []
        with os.scandir(self.root) as dirs:
            for directory in dirs:
                visited += 1
                if visited > self.config.max_files:
                    raise ValueError('job scan limit exceeded')
                if not CONV_RE.fullmatch(directory.name) or not directory.is_dir(follow_symlinks=False):
                    continue
                with os.scandir(directory.path) as files:
                    for file in files:
                        visited += 1
                        if visited > self.config.max_files:
                            raise ValueError('job scan limit exceeded')
                        if file.name.endswith('.json') and JOB_RE.fullmatch(file.name[:-5]):
                            job = self._read(directory.name, file.name[:-5])
                            if job and job.get('state') in ACTIVE:
                                result.append(job)
        return result


class _NoExecution:
    # JobManager's admission port only. This resolver never calls tick/start/status.
    connected = True

    def __getattr__(self, name):
        raise RuntimeError('execution is not installed in job-start resolver')


class LocalJobResolver:
    def __init__(self, config, connect):
        self.config, self.connect = config, connect

    def _scope(self, p):
        c = self.config
        if (not c.enabled or p['principal_id'] != c.principal or p['environment'] != c.environment
                or not CONV_RE.fullmatch(p['conversation_id'])):
            raise PermissionError('proposal outside configured scope')
        conv = json.loads(bounded_read(Path(c.guild_dir)/'conversations'/f"{p['conversation_id']}.json", 256*1024))
        if (conv.get('id') != p['conversation_id'] or conv.get('principal') != c.principal
                or conv.get('notes_floor') != f"{c.base_floor}/{p['conversation_id']}"):
            raise PermissionError('conversation scope mismatch')
        return conv

    def _manager(self):
        manager = JobManager(self.config.guild_dir, _NoExecution(), conversations=None, floor_for=None)
        manager.store = BoundedJobStore(self.config)
        return manager

    def lookup(self, p):
        self._scope(p)
        job = self._manager().store.get(p['conversation_id'], job_starts.job_id(p))
        if job is None:
            return 'absent', None
        scope = 'build' if p['kind'] == 'delegate_build' else 'research'
        if (job.get('start_intent') != {'operation_id':str(p['operation_id']), 'identity':job_starts.identity(p)}
                or any(job.get(k) != value for k,value in (
                    ('principal',self.config.principal), ('conversation_id',p['conversation_id']),
                    ('note_id',p['owner_turn_id']), ('agent',p['payload']['agent']), ('scope',scope)))):
            return 'conflict', None
        if scope == 'build' and any(job.get(k) != p['payload'].get(k)
                                   for k in ('design_artifact_id','design_revision','design_sha256')):
            return 'conflict', None
        return 'started', job['id']

    def start(self, p):
        c = self.config
        conv = self._scope(p)
        scope = 'build' if p['kind'] == 'delegate_build' else 'research'
        if p['payload']['agent'] not in c.agents or (scope == 'build' and not c.build_enabled):
            return 'refused', None
        prior = self.lookup(p)
        if prior[0] == 'started':
            return prior
        if prior[0] != 'absent':
            return 'refused', None
        # Existing bounded, owner/on-record floor query; no HTTP request or credentials.
        floor = FloorStores(lambda:'configured', connect=lambda _:self.connect(), floor=conv['notes_floor'])
        note = floor.get_owner_note(p['owner_turn_id'], c.principal, max_bytes=64000)
        if note is None:
            return 'refused', None
        with ExitStack() as guards:
            extra = {}
            if scope == 'build':
                from .local_design import design_guard
                try:
                    doc = guards.enter_context(design_guard(c, p['payload']['design_artifact_id'], p['payload']['design_revision']))
                    design, _ = build_brief.design_from(doc, p['payload']['design_artifact_id'], p['payload']['design_revision'])
                except Exception:
                    return 'design_unavailable', None
                if (design is None or design['sha256'] != p['payload']['design_sha256']
                        or design['title'] != p['payload']['design_title']):
                    return 'design_changed', None
                extra = {'brief':build_brief.compose(note['text'],design), 'design':design}
            job, refusal = self._manager().start(conv, c.principal, note, p['owner_turn_id'],
                title=p['payload']['title'], agent=p['payload']['agent'], scope=scope,
                start_intent={'operation_id':str(p['operation_id']),'identity':job_starts.identity(p)},
                start_admit=p['_start_admit'], execution_hold=True, **extra)
            return ('refused', None) if refusal else ('started', job['id'])

    def handler(self, connect):
        c = self.config
        return ToolProposals(connect, principal=c.principal, environment=c.environment,
            policy=PolicySource(c.policy_path,c.authority_path), lookup_job=self.lookup,
            start_research=self.start if c.enabled and c.agents else None,
            start_build=self.start if c.enabled and c.agents and c.build_enabled else None)
