"""Private approved installation, shared by publisher and passive board reads."""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import stat
from core.mc_tools.policy import compile_policy
from core.agent_publisher.enrolled import Policy
from core.minimoi_actions.installation import EpochPin
from core.minimoi_actions.qualification import QualificationStore
from services.partnership_tasks.agent_work_publication import ReadPolicy


class InstallationUnavailable(ValueError):pass


def need(ok,code):
    if not ok:raise InstallationUnavailable(code)


def canonical(value):return json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode()


def private_bytes(path,limit=262144):
    p=Path(path)
    need(p.is_absolute() and p.parent.resolve()==p.parent,'operator_path')
    parent=p.parent.stat();need(parent.st_uid==os.geteuid() and not parent.st_mode&0o022,'operator_parent')
    fd=os.open(p,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        before=os.fstat(fd)
        need(stat.S_ISREG(before.st_mode) and before.st_uid==os.geteuid() and before.st_nlink==1
             and not before.st_mode&0o077 and before.st_size<=limit,'operator_file')
        raw=os.read(fd,limit+1);after=os.fstat(fd)
        need(len(raw)<=limit and (before.st_ino,before.st_size,before.st_mtime_ns)==(after.st_ino,after.st_size,after.st_mtime_ns),'operator_file_changed')
        return raw
    finally:os.close(fd)


def private_json(path):
    def unique(pairs):
        out={}
        for k,v in pairs:
            need(k not in out,'duplicate_key');out[k]=v
        return out
    return json.loads(private_bytes(path),object_pairs_hook=unique,parse_constant=lambda _:(_ for _ in ()).throw(InstallationUnavailable('json_constant')))


def existing_root(value):
    p=Path(value);need(p.is_absolute() and p.resolve()==p and p.is_dir(),'existing_root')
    s=p.stat();need(s.st_uid==os.geteuid() and not s.st_mode&0o022,'root_owner')
    return p


def git_delta_target(doc,target,parent):
    """Remote is one exact allowlisted location; credential only for https."""
    from core.agent_publisher.git_delta_target import HTTPS
    from core.agent_publisher.git_base import GitDeltaLimits
    for field in ('base_stores','base_snapshots'):existing_root(target[field])
    if target['remote'].startswith('https://'):
        need(HTTPS.fullmatch(target['remote']) is not None and 'credential' in target,'git_delta_remote')
        # Nothing leaves this machine on a check outside the closed container or on a verdict someone typed in.
        need('check_runner' in doc and 'review_runner' in doc,'remote_target_runners')
        c=Path(target['credential']);need(not c.is_absolute() and len(c.parts)==1 and c.name not in ('.','..'),'shared_identity_path')
        need(target['credential'] not in doc['credentials'].values(),'git_delta_credential_shared')
    else:
        need('credential' not in target,'git_delta_remote')
        p=existing_root(target['remote']);need(p.is_relative_to(parent) and p!=parent,'disposable_target')
    try:GitDeltaLimits(**target['limits'])
    except Exception:need(False,'git_delta_limits')


@dataclass(frozen=True)
class PublisherInstallation:
    path: str
    approval_path: str
    config_digest: str
    _encoded: bytes

    @classmethod
    def load(cls,path,approval_path):
        from jsonschema import Draft202012Validator
        doc=private_json(path)
        if doc=={'schema':'minimoi.publisher-installation/1','mode':'disabled'}:return None
        schema=json.loads((Path(__file__).with_name('installation.schema.json')).read_text())
        need(not list(Draft202012Validator(schema).iter_errors(doc)),'config_schema')
        raw=canonical(doc);sha=hashlib.sha256(raw).hexdigest();approval=private_json(approval_path)
        need(set(approval)=={'schema','installation','environment','restore_epoch','principal','config_sha256','approved_by','approved_at','ref'}
             and approval['schema']=='minimoi.publisher-installation-approval/1'
             and all(approval[k]==doc[k] for k in ('installation','environment','restore_epoch','principal'))
             and approval['config_sha256']==sha and all(type(approval[k]) is str and approval[k] for k in ('approved_by','approved_at','ref')),'config_unapproved')
        EpochPin(doc['installation'],doc['environment'],doc['restore_epoch'])
        need(set(doc['checks'])==set(doc['publisher_policy']['required_checks']),'check_profile')
        for value in ('identity_root','task_root','retained_root','disposable_root'):existing_root(doc[value])
        if 'check_runner' in doc:
            # Checks run in a pinned image on base + delta; argv paths are inside the image.
            r=doc['check_runner'];existing_root(r['workspace_root']);existing_root(r['base_snapshots'])
            w=Path(r['workspace_root'])
            need(all(not w.is_relative_to(Path(doc[k])) and not Path(doc[k]).is_relative_to(w)
                     for k in ('identity_root','task_root','retained_root','disposable_root'))
                 and not Path(r['base_snapshots']).is_relative_to(w) and not w.is_relative_to(Path(r['base_snapshots'])),'check_workspace_root')
            from core.agent_publisher.git_base import GitDeltaLimits
            try:GitDeltaLimits(**r['limits'])
            except Exception:need(False,'check_runner_limits')
        if 'review_runner' in doc:
            # The reviewer seat's executor state on this host, plus the packet's retained bases.
            v=doc['review_runner']
            for k in ('registry_root','ownership_directory','base_snapshots'):
                p=existing_root(v[k])
                need(all(not p.is_relative_to(Path(doc[o])) and not Path(doc[o]).is_relative_to(p)
                         for o in ('identity_root','task_root','retained_root','disposable_root')),'review_runner_root')
            from core.agent_publisher.git_base import GitDeltaLimits
            try:GitDeltaLimits(**v['limits'])
            except Exception:need(False,'review_runner_limits')
        parent=Path(doc['disposable_root'])
        for ident,target in doc['targets'].items():
            if target['kind']=='git_delta':
                git_delta_target(doc,target,parent);continue
            if target['kind']=='github_draft':
                # Separate effect on the SAME GitHub repository as its verified prerequisite push.
                source=doc['targets'].get(target['prerequisite_target_id'])
                need(source is not None and source['kind']=='git_delta' and source['remote'].startswith('https://'),'draft_dependency')
                from core.agent_publisher.github_draft import base_branch_ok;need(base_branch_ok(target['base_branch']),'github_base_branch');continue
            field='path' if target['kind']=='local_git' else 'object_root'
            p=existing_root(target[field]);need(p.is_relative_to(parent) and p!=parent,'disposable_target')
            if target['kind']=='local_draft':need(target['prerequisite_target_id'] in doc['targets'] and doc['targets'][target['prerequisite_target_id']]['kind']=='local_git','draft_dependency')
        for name in ('publisher','verifier','broker'):
            p=Path(doc['credentials'][name]);need(not p.is_absolute() and len(p.parts)==1 and p.name not in ('.','..'),'shared_identity_path')
        obj=cls(str(path),str(approval_path),sha,raw);obj.compiled_activation()
        return obj

    @property
    def config(self):return json.loads(self._encoded)
    @property
    def pin(self):
        d=self.config;return EpochPin(d['installation'],d['environment'],d['restore_epoch'])
    @property
    def version(self):
        return 'publisher/1:'+hashlib.sha256(canonical([self.config['activation_version'],self.config_digest])).hexdigest()

    def unchanged(self):
        current=type(self).load(self.path,self.approval_path)
        need(current is not None and current.config_digest==self.config_digest,'installation_changed')

    def compiled_activation(self):
        d=self.config
        policy=compile_policy(private_bytes(d['mc_policy_file']),private_bytes(d['mc_authority_file']))
        need(policy.version==d['activation_version'],'activation_file_mismatch')
        return policy

    def active(self,conn,*,readonly=False):
        need(not conn.autocommit,'borrowed_transaction_required')
        self.unchanged();self.compiled_activation();d=self.config
        with conn.cursor() as cur:
            cur.execute('SELECT policy_version FROM guild.mc_tool_policy WHERE environment=%s'+('' if readonly else ' FOR SHARE'),(d['environment'],))
            need(cur.fetchone()==(d['activation_version'],),'policy_not_active')
        return d

    def policy(self,conn,pub,mode):
        d=self.active(conn)
        need((pub.principal_id,pub.environment,pub.installation_id,pub.task_id)==
             (d['principal'],d['environment'],d['installation'],d['task_id']),'publication_scope')
        target=d['targets'].get(pub.target);need(target is not None and pub.target_version==target['version'],'target_binding')
        p=d['publisher_policy'];return Policy(self.version,tuple(p['required_checks']),p['different_review_family'],p['different_failure_domain'])

    def qualified(self,conn,pin,subject,mode):
        d=self.active(conn);need(pin==self.pin and subject.principal==d['principal'] and subject.task_id==d['task_id'],'qualification_scope')
        roles={'author':'author','executor':'test','reviewer':'review','publisher':'publisher','verifier':'verifier'}
        requirement=d['role_requirements'][roles[subject.role]]
        need(subject.policy_version==self.version,'qualification_policy')
        return QualificationStore().check(conn,pin,subject,profile=requirement['profile'],runtime_digest=requirement['runtime_digest'],mode=mode)

    def credential(self,mode):
        need(mode in ('execute','reconcile'),'credential_mode');self.unchanged();d=self.config
        # Existing token file in the ONE root identity directory; never create,
        # rename, enroll or maintain a separate credential registry.
        role='publisher' if mode=='execute' else 'verifier'
        return self.token_file(role)

    def token_file(self,role):
        need(role in ('publisher','verifier','broker'),'credential_role');self.unchanged();d=self.config
        raw=private_bytes(Path(d['identity_root'])/d['credentials'][role],4096).decode().strip()
        need(bool(raw) and not any(c.isspace() for c in raw),'credential_file')
        return raw

    def read_policy(self,conn,pub,task):
        d=self.active(conn,readonly=True)
        with conn.cursor() as cur:
            cur.execute('SELECT restore_epoch::text FROM guild.mc_installations WHERE installation=%s AND environment=%s',(d['installation'],d['environment']))
            need(cur.fetchone()==(d['restore_epoch'],),'installation_epoch')
        need((pub.installation_id,pub.environment,pub.restore_epoch,pub.principal_id,pub.task_id)==
             (d['installation'],d['environment'],d['restore_epoch'],d['principal'],d['task_id'])
             and task.task_id==pub.task_id and task.data_scope==d['data_scope'],'read_scope')
        target=d['targets'].get(pub.target);need(target is not None and target['version']==pub.target_version,'target_binding')
        p=d['publisher_policy'];need(tuple(p['required_checks'])==pub.required_checks,'check_profile')
        return ReadPolicy(self.version,tuple(p['required_checks']),p['different_review_family'],p['different_failure_domain'],
            tuple((role,d['role_requirements'][role]['profile'],d['role_requirements'][role]['runtime_digest']) for role in ('author','test','review')),
            'push' if target['kind'] in ('local_git','git_delta') else 'pull_request')
