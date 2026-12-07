"""Read-only: what stands between this host and a running research executor.

Reports every probe, not only the first failure, and never changes anything: no
directory, container, lock or row. `ok` holds now; `blocked` has to be solved;
`next` is an installer step, or a switch of the board, that has not been done yet.
"""
import importlib
import os
from pathlib import Path
import re
import shutil
import sys
import time

from core.mc_delegation_runner import host as host_module
from services.agent_executor_linux import registry as r
from services.agent_executor_linux.physical import LinuxCgroups,parent_relative
from . import executor_install as ei
from .configuration import RuntimeRefused,directory,load,need,private_bytes
from .factory import validate

MIB=1024*1024
# Both worker containers at their limits, and what the host's other services keep.
RUN_MIB,SPARE_MIB=1024,512
# Two copies of the CLI while the images are built, the images, the checkout, and room for a month of records.
DISK_MIB=3072
# What the runtime imports and reads; the installer's images also come from `docker`.
TREES=('core','services','domains','utils','contracts')
# PostgreSQL major versions the migrations and this runtime's tests have actually run on.
TESTED=(16,18)
# The migrations this runtime needs, by what each leaves behind: a table, a column, or a word in a constraint.
MIGRATIONS=(
 ('dispatcher 001','mc_delegations'),('dispatcher 002','mc_delegations.card_id'),('dispatcher 003','mc_task_fences'),
 ('dispatcher 004','mc_task_operations.budget_root_task_id'),('dispatcher 005','mc_dispatcher_cutovers'),
 ('dispatcher 006','mc_task_operations.context'),('dispatcher 007','mc_task_operations_kind_check:question_resume_consume'),
 ('actions 001','mc_runtime_bindings'),('actions 004','mc_action_receipts'),('actions 005','mc_action_grants'),
 ('actions 007','mc_installations'),('actions 008','mc_runtime_enrollments'),('actions 009','mc_observed_qualifications'),
 ('actions 010','mc_scoped_controls'),('actions 011','mc_agent_directory_cutovers'),('actions 012','mc_runtime_bindings.work_kind'),
 ('tools 006','mc_tool_policy'))


class Next(Exception):"""Not a fault: a later step has not been done."""


def code(error):
    """Fixed codes only; other errors may carry values that do not belong in a report."""
    return str(error) if isinstance(error,ValueError) and re.fullmatch('[a-z0-9_]{1,80}',str(error)) else type(error).__name__


def untrusted(path):
    """The first part of a path that another user could replace, or None."""
    here=Path('/')
    for part in ('',*Path(path).parts[1:]):
        here=here/part;st=here.lstat()
        if here.is_symlink():return f'{here} is a symbolic link'
        if st.st_uid not in (0,os.geteuid()):return f'{here} belongs to user id {st.st_uid}'
        if st.st_mode&0o022:return f'{here} can be changed by its group or others'
    return None


def existing(path):
    path=Path(path)
    while not path.exists():path=path.parent
    return path


class Check:
    def __init__(self,paths=ei.Paths(),*,docker=ei.docker,kernel=None,mounts=None,meminfo='/proc/meminfo'):
        self.paths,self.docker,self.kernel,self.mounts,self.meminfo=paths,docker,kernel,mounts,meminfo
        self.files=Path(paths.files);self.state=Path(paths.state)

    def executor(self):return ei.Executor(self.paths,self.kernel,docker=self.docker,mounts=self.mounts)

    # -- the host
    def python(self):
        need(sys.version_info>=(3,11),'python_3_11_required');need(Path(sys.prefix)==Path(self.paths.prefix),'executor_interpreter')
        for name in ('psycopg2','jsonschema'):importlib.import_module(name)
        return '%d.%d'%sys.version_info[:2]

    def code_trees(self):
        trees=[]
        for path in (self.paths.bundle,self.paths.custodian):
            why=untrusted(path);need(why is None,why)
            trees.append([host_module.tree_digest(Path(path)/n) for n in TREES])
        need(all(count for _,count in trees[0]) and (Path(self.paths.bundle)/'docker/agent-framework-pair/assemble.py').is_file(),'executor_code_missing');need(trees[0]==trees[1],'custodian_code_differs')
        return 'both trees are the same'

    def memory(self):
        kib={k:int(v.split()[0]) for k,v in (line.split(':',1) for line in Path(self.meminfo).read_text().splitlines())}
        free,swap=kib['MemAvailable']//1024,(kib['SwapTotal']-kib['SwapFree'])//1024;wanted=RUN_MIB+SPARE_MIB
        text=f'{free} MiB available, {swap} MiB already swapped; one run takes up to {RUN_MIB} and the other services keep {SPARE_MIB}'
        need(free>=wanted,text);return text

    def disk(self):
        found=[(str(p),shutil.disk_usage(p).free//MIB) for p in dict.fromkeys(existing(x) for x in (self.state,'/var/lib/docker'))]
        text=', '.join(f'{free} MiB free at {path}' for path,free in found)+f'; {DISK_MIB} needed'
        need(all(free>=DISK_MIB for _,free in found),text);return text

    def engine(self):
        api=self.docker('version','--format','{{.Server.APIVersion}} {{.Server.MinAPIVersion}}').decode().split()
        driver=self.docker('info','--format','{{.CgroupDriver}} {{.CgroupVersion}}').decode().split()
        need(driver==['systemd','2'],'docker_cgroup_systemd_v2_required');wanted=self.executor().given['docker_api_version']
        number=lambda v:tuple(map(int,v.split('.')))
        need(number(api[1])<=number(wanted)<=number(api[0]),f'docker offers {api[1]} to {api[0]}, executor.json names {wanted}')
        return f'API {wanted}'

    def slices(self):
        kernel=self.kernel or LinuxCgroups()
        for name in ei.Executor.CGROUPS.values():
            try:os.close(kernel._parent(parent_relative(name))[0])
            except Exception:raise Next(f'{name} is not started') from None
        return 'started'

    # -- what the operator puts in place
    def settings(self):self.executor();return 'complete'
    def inputs(self):self.executor().inputs();return 'readable and valid'

    def base_images(self):self.executor().bases();return 'both are here as pinned'

    def repository(self):
        g=self.executor().given;why=untrusted(g['mirror']);need(why is None,why)
        count=len(r.git_tree(g['mirror'],g['commit'],deadline=time.monotonic()+30));return f'{count} files'

    def journal(self):
        path=self.executor().given['journal'];why=untrusted(path);need(why is None,why);self.executor().journal();return 'trusted path'

    def egress(self):
        try:self.docker('network','inspect',ei.NETWORK)
        except Exception:raise Next('the restricted network is not started') from None
        self.executor().egress();return 'only the provider can be reached'

    # -- the board
    def _board(self,read):
        import psycopg2
        dsn=private_bytes(str(self.files/ei.DSN),limit=16384).decode().strip()
        conn=psycopg2.connect(dsn,connect_timeout=5,application_name='minimoi-executor-check',
            options='-c default_transaction_read_only=on -c statement_timeout=5000 -c lock_timeout=1000')
        try:
            with conn.cursor() as cur:return read(cur)
        finally:conn.rollback();conn.close()

    def database(self):
        def read(cur):
            missing,closed=[],set()
            for name,mark in MIGRATIONS:
                if ':' in mark:
                    constraint,word=mark.split(':')
                    cur.execute("SELECT 1 FROM pg_constraint c JOIN pg_namespace n ON n.oid=c.connamespace WHERE n.nspname='guild' "
                                "AND c.conname=%s AND position(%s in pg_get_constraintdef(c.oid))>0",(constraint,word))
                else:
                    table,_,column=mark.partition('.')
                    # Not information_schema: that hides a table this role has no rights on.
                    cur.execute("SELECT has_schema_privilege(c.relnamespace,'USAGE') AND has_table_privilege(c.oid,'SELECT') FROM pg_class c "
                                "JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_attribute a ON a.attrelid=c.oid AND a.attnum>0 AND NOT a.attisdropped "
                                "WHERE n.nspname='guild' AND c.relname=%s AND (%s='' OR a.attname=%s) LIMIT 1",(table,column,column))
                row=cur.fetchone()
                if row is None:missing.append(name)
                elif row[0] is False:closed.add(table)
            return cur.connection.server_version//10000,missing,closed
        version,missing,closed=self._board(read);problems=[]
        if version not in TESTED:problems.append(f'PostgreSQL {version} is not among the tested versions ({", ".join(map(str,TESTED))})')
        if missing:problems.append('missing migrations: '+', '.join(missing))
        if closed:problems.append('this role may not read: '+', '.join(sorted(closed)))
        need(not problems,'; '.join(problems));return f'PostgreSQL {version}, all migrations present'

    def board(self):
        from core.mc_tools.policy import compile_policy
        e=self.executor();g=e.given;raw=e.inputs();policy=compile_policy(raw['policy'],raw['policy_authority']).version
        def read(cur):
            cur.execute('SELECT policy_version FROM guild.mc_tool_policy WHERE environment=%s',('dev',));active=cur.fetchone()
            need(active is not None and active[0]==policy,'policy_is_not_the_active_one')
            cur.execute('SELECT restore_epoch::text,active FROM guild.mc_installations WHERE installation=%s AND environment=%s',(g['installation'],'dev'))
            row=cur.fetchone()
            if row is None:raise Next('the installation is not initialized')
            need(row[0]==g['restore_epoch'],'installation_epoch_stale')
            cur.execute('SELECT (SELECT installation FROM guild.mc_dispatcher_cutovers WHERE principal_id=%s AND environment=%s),'
                        'EXISTS(SELECT 1 FROM guild.mc_agent_directory_cutovers WHERE installation=%s AND environment=%s)',
                        (g['principal'],'dev',g['installation'],'dev'))
            owner,unified=cur.fetchone();need(owner in (None,g['installation']),'dispatcher_cutover_other_installation')
            left=[n for n,done in (('activation',row[1]),('dispatcher cutover',owner),('directory cutover',unified)) if not done]
            if left:raise Next('not done: '+', '.join(left))
            return 'switched to enrolled executors'
        return self._board(read)

    # -- the installer's own steps
    def installed(self):
        if not (self.state/'ownership').exists():raise Next('run prepare')
        e=self.executor()
        if not (self.files/'images.json').exists():raise Next('run images')
        built=e._built()
        if not e.signed_in():raise Next('the owner signs in (sign-in)')
        if not (self.files/'runtime.json').exists() or not Path(self.paths.config).exists():raise Next('run register')
        base=load(str(self.files/'runtime.json'));profile,_,_=validate(base);validate(load(self.paths.config))
        try:same=e._current(profile)
        except Exception:same=True                                             # the egress line says what is wrong
        if not same:raise Next('the restricted network or proxy is another one now: run register')
        if (profile.cli_image,profile.tools_image,profile.code_digest)!=(built['images']['cli'],built['images']['tools'],built['code_manifest']):
            raise Next('the images were built again: run register')
        if not e.follows() or not Path(self.paths.streams).exists() or private_bytes(self.paths.streams)!=base.contents['streams']:
            raise Next('register was not finished: run register')
        if any(base.contents[k]!=v for k,v in e.inputs().items()) or base.json('streams')['docker_api_version']!=e.given['docker_api_version'] \
                or any(base.document[k]!=e.given[k] for k in ('installation','restore_epoch','principal','data_scope','host_id','operator_id')) \
                or (profile.repository_id,profile.commit)!=(e.given['repository_id'],e.given['commit']):raise Next('the files have changed: run register')
        checkout=r._profile(e.root,profile.digest,time.monotonic()+5)['checkout']['archive_sha256'][7:]
        try:e.mounts.proof(e.root/'checkouts'/checkout/'tree',time.monotonic()+5)
        except Exception:raise Next('the checkout is not mounted, as after a reboot: the controller mounts it when it starts') from None
        return f'registered; one verification takes {e.pace(profile)*1000:.0f} ms'

    PROBES=('python','code_trees','memory','disk','engine','slices','settings','inputs','base_images','repository','journal','egress','database','board','installed')

    def report(self):
        out=[]
        for name in self.PROBES:
            try:state,detail='ok',getattr(self,name)()
            except Next as later:state,detail='next',str(later)
            except RuntimeRefused as why:state,detail='blocked',str(why)      # our own words, never a file's content
            except FileNotFoundError as gone:state,detail='blocked',f'not found: {gone.filename}'
            except Exception as error:state,detail='blocked',code(error)
            out.append(dict(check=name,state=state,detail=detail))
        return out


def main():
    need(sys.platform=='linux' and os.geteuid()==0,'root_installer_required')
    rows=Check().report()
    for row in rows:print(f"{row['state']:8}{row['check']:13}{row['detail']}")
    return int(any(row['state']=='blocked' for row in rows))
