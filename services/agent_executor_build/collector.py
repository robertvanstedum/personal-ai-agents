"""Original-ID terminal collection. No task/grant/result/approval mutation."""
import hashlib
import json
import time
from services.agent_executor_operator.core import Operator
from services.agent_executor_linux.adapter import LinuxEngine
from services.agent_executor_linux.registry import FilesystemRegistry
from core.mc_delegation_runner.container_backend import LaunchIntent,metadata
from .tree import Tree,need
from .preparation import BuildPaths
from .artifact import BuildArtifact,encode_delta
from .command import PROFILE

class Collector:
    def __init__(self,operator):
        need(type(operator) is Operator and type(operator.engine) is LinuxEngine
             and type(operator.engine.registry) is FilesystemRegistry,'original_operator_required')
        need(operator.engine.ownership is operator.store and operator.engine.registry.ownership is operator.store)
        self.operator=operator
    def _terminal(self,intent):
        need(type(intent) is LaunchIntent and intent.profile_id==PROFILE)
        row=self.operator._record(intent);need(row['terminal'] is not None and not row['ambiguous'],'terminal_custody_required')
        obs=self.operator._decode(row['terminal'])
        need(obs.state=='terminated' and obs.operator_boot_id==row['boot']==self.operator.clock.boot_id
             and obs.intent_digest==intent.digest and obs.launch_id==intent.launch_id
             and obs.operator_id==self.operator.operator_id,'original_terminal_required')
        need(len(obs.containers)==2 and all(c.stopped for c in obs.containers))
        for container in obs.containers:
            entry=row['roles'][container.role]
            need(entry['id']==container.container_id and entry['start'] and entry['started'],'original_start_unsettled')
            actual=self.operator.engine.inspect(container.container_id)
            need(actual['id']==container.container_id and actual['spec']==entry['spec'] and actual['stopped'] is True
                 and actual['descendants_empty'] is True and actual['exit_code']==container.exit_code,'original_descendants_unknown')
        return row,obs
    def collect(self,intent,*,base,effect,limits):
        # Full base/output verification has its own finite collection budget;
        # it is not hidden inside a Docker create/inspect request deadline.
        deadline=time.monotonic()+60
        row,obs=self._terminal(intent)
        need(obs.logs_complete and not obs.truncated and all(c.exit_code==0 for c in obs.containers),'build_not_complete')
        phase=row.get('build_preparation');need(type(phase) is dict and phase.get('state')=='released','build_preparation_unconfirmed')
        resolved=self.operator.engine.registry.resolve(row['roles']['tools']['spec'],deadline=time.monotonic()+2)
        paths=getattr(resolved,'build',None);need(type(paths) is BuildPaths,'build_workspace_registration_required')
        paths.checked();expected=paths.expected()
        need(str(base.root)==paths.base_snapshot and base.reference.base_commit==intent.commit
             and base.reference.snapshot_sha256==expected['base_snapshot_sha256'],'admitted_base_required')
        links=tuple((path,base.read(oid,'blob').decode()) for path,(mode,oid) in base.entries.items() if mode=='120000')
        with Tree(paths.workspace,identity=paths.workspace_identity) as tree:
            entries=tree.snapshot(deadline=deadline,symlinks=links)
            raw,result=encode_delta(base=base,entries=entries,effect=effect,limits=limits,
                                    request_id=intent.request_id,generation=intent.generation)
            # Re-read while original empty cgroup evidence remains valid. No
            # live task writer, uncertain start, changed tree or partial output.
            need(tree.snapshot(deadline=deadline,symlinks=links)==entries,'build_tree_changed')
        after,again=self._terminal(intent)
        need(after==row and metadata(again)==metadata(obs) and time.monotonic()<deadline,'terminal_changed')
        observation=hashlib.sha256(json.dumps(metadata(obs),sort_keys=True,separators=(',',':')).encode()).hexdigest()
        return BuildArtifact(raw,intent.request_id,intent.generation,intent.launch_id,intent.digest,
            intent.commit,result,observation,intent.profile_digest)
