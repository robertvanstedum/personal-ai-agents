"""Admits approved cards once the board is switched to enrolled executors.

One root process beside the controllers. Admitting a card then needs the executor's
own live credential, so this half of the partnership worker runs where those
files are; the worker's container keeps the rest and steps aside by itself
(HarnessDispatcher.admits_elsewhere). Until the cutover this process does nothing.

It approves nothing and runs nothing. An approved card whose executor is not
ready now stays pending and keeps its approval, instead of being refused for good.
"""
from datetime import datetime,timezone
import fcntl
import json
import os
from pathlib import Path

from core.mc_delegation_runner.container_backend import REVIEW_PROFILE
from services.agent_executor_operator.profile import Profile
from services.partnership_tasks.harness_port import HarnessDispatcher
from services.partnership_tasks.outbox import HarnessRefused,drain_once
from services.partnership_tasks.reconstruct import outbox_queue
from services.partnership_tasks.root_admission import JournalRootAdmission
from services.partnership_tasks.worker import choose
from .configuration import CONFIG,REVIEWER_CONFIG,load,need,private_bytes
from .factory import connector,enrolled_admissions

# The drainer seat's token for this process; its binding is in the installation's task_bindings.
TOKEN='/etc/minimoi/executor-admissions.token'
BOARD=('installation','environment','restore_epoch','principal','data_scope','journal','database_dsn_file')
IDLE_S,FAILED_S=5,30
# The executor must be able to finish: the card's own step deadline, up to the longest run an enrollment allows for.
LONGEST_S=1800
# This host's copies are behind the task service's. The card is good, so it waits for them.
BEHIND={'lineage_origin_not_authenticated','lineage_drainer_not_authenticated','lineage_binding_id_ambiguous','lineage_scope_mismatch'}
# Read once and then held to by ExecutorAdmissions: only a fresh composition can see the new file.
REPLACED={'executor_credential_changed','executor_descriptor_changed'}


def code(exc):
    """Fixed codes only; a database or file error may carry values that do not belong in a log."""
    if isinstance(exc,HarnessRefused):return exc.code
    return str(exc).split(':')[0][:80] if isinstance(exc,ValueError) and str(exc) else type(exc).__name__


class Installed:
    """One installation's enrolled store, built from the files its own controller uses."""
    def __init__(self,config,token):
        import psycopg2
        from core.mc_delegation_dispatcher import production
        from core.mc_delegation_dispatcher.store import Authority,DispatcherStore
        d=config.document;authority=Authority.parse(config.json('authority'));need(authority.speaks_v2)
        self.config,self.tasks=config,{m['task_id'] for m in config.json('executor_mappings')}
        self.profile=Profile(**config.json('profile'));self.admissions,_=enrolled_admissions(config,self.profile)
        connect=connector(config,statement_ms=5000,lock_ms=3000)     # as the container's worker: a timeout costs an approval
        self.service=self.admissions.scope.service
        self.store=DispatcherStore.enrolled(connect,scope_adapter=self.admissions.scope,principal=d['principal'],
            environment=d['environment'],authority=authority,grants=production.grant_store(authority))
        self.harness=HarnessDispatcher(self.store,lambda op:self.service.get('outbox',op,token),owner=d['principal'],
            unreachable=(psycopg2.OperationalError,psycopg2.InterfaceError),root_admission=JournalRootAdmission(self.service,token))

    def ready(self,op):
        """What the admission itself checks, before the approval is spent. Grants nothing. Whatever is wrong with
        the card, not with this host, passes here and is refused by the admission, where the board shows it."""
        entry=self.harness.read_outbox(op);need(entry is not None,'lineage_drainer_not_authenticated')
        # Its checkout is of one commit. A card for another one could only be refused at its launch, its approval gone.
        need(self.profile.profile_id==REVIEW_PROFILE or entry['packet'].get('ref')==self.profile.commit,'executor_other_commit')
        try:self.harness.catalogue.compile(entry['packet'])
        except ValueError as exc:need(str(exc)!='card_class_unknown','card_class_unknown')
        try:self.harness.root_admission.check(self.store,op,entry['bundle_digest'],entry['task_id'],entry['fence_generation'])
        except HarnessRefused as exc:need(exc.code not in BEHIND,exc.code)
        with self.store._tx() as cur:
            task,_=self.admissions.scope.task(entry['task_id']);mapping=self.admissions._mappings[entry['task_id']]
            found=self.admissions.checked_snapshot(cur.connection,task,self.config.document['host_id']+':runner',
                work_kind=mapping.work_kind,operation=mapping.operation)
            left=(found.expires_at-found.checked_at).total_seconds()
            need(left>=min(entry['packet'].get('step_deadline_s',LONGEST_S),LONGEST_S),'executor_authority_too_short')


class Admissions:
    def __init__(self,token,*,paths=(CONFIG,REVIEWER_CONFIG),clock=lambda:datetime.now(timezone.utc)):
        self.token,self.paths,self.clock,self._kept=token,paths,clock,{}

    def installed(self,problems):
        """The research installation first. One that cannot be read holds up only its own tasks."""
        out=[]
        for path in self.paths:
            try:
                config=load(path);kept=self._kept.get(path)
                if kept is None or kept.config.digest!=config.digest:kept=self._kept[path]=Installed(config,self.token)
                need(not out or all(out[0].config.document[k]==config.document[k] for k in BOARD),'admissions_other_board')
                out.append(kept)
            except Exception as exc:
                self._kept.pop(path,None)
                if not (isinstance(exc,FileNotFoundError) and not os.path.lexists(path)):problems[Path(path).name]=code(exc)
        return out

    def pass_once(self):
        try:return self._pass()
        except Exception as exc:
            self._kept.clear()                                       # a new database credential or repaired journal is read afresh
            return dict(state='pass_failed',code=code(exc))

    def _pass(self):
        report=dict(state='pass',drained=[],held={},problems={});found=self.installed(report['problems'])
        if not found:return dict(report,state='no_usable_installation')
        first=found[0]
        if first.store.enrolled_installation() is None:return dict(report,state='before_cutover')
        rows=outbox_queue(first.service,self.token);need(rows is not None,'admissions_drainer_required')
        for row in choose(rows,self.clock()):
            if row['operation']!='admit_bundle':continue           # the container's worker sends the rest
            op=row['operation_id'];mine=[i for i in found if row['task_id'] in i.tasks];seat=mine[0] if mine else first
            try:
                if row['state']=='pending' and not row['stale']:
                    need(mine,'executor_mapping_missing');need(len(mine)==1,'executor_mapping_ambiguous');seat.ready(op)
            except Exception as exc:
                report['held'][op]=code(exc)
                if code(exc) in REPLACED:self._kept={p:k for p,k in self._kept.items() if k not in mine}
                continue
            try:report['drained'].append((op,drain_once(seat.service,self.token,seat.harness,op)))
            except Exception as exc:report['problems'][op]=code(exc)
        try:report['revoked']=first.harness.stop_stale_cards()
        except Exception as exc:report['problems']['stale_cards']=code(exc)
        return report


def run(stopped):
    token=private_bytes(TOKEN,limit=512).decode().strip();need(token,'admissions_token')
    with open(TOKEN,'rb') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)                # one such process only
        worker=Admissions(token);last=None
        while not stopped.is_set():
            report=worker.pass_once();line=json.dumps(report,default=str)
            if line!=last or report.get('drained') or report.get('revoked'):print(line,flush=True)
            last=line;stopped.wait(FAILED_S if report['state']=='pass_failed' else IDLE_S)
