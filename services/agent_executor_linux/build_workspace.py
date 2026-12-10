"""Build-launch physical preparation: retained base, disk-image workspace, spool.

Installer and registry utilities only. No container start, no qualification,
no task authority. Every launch gets its own fixed-size ext4 image mounted
nodev,nosuid at a root-owned mount point; the image is unmounted and deleted
only by an explicit discard after the original allocation is terminal.
A partial preparation is never repaired. After a host reboot the image is not
remounted: resolve fails closed and only an explicit interrupted discard
removes it.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import time
from uuid import uuid4

from .config import need
from .physical import _open_directory

IMAGE_BYTES=1024*1024*1024
BUILD_UID=65532
CLI_UID=65531
MAX_TESTS=8
BASE_LIMITS=(8192,32*1024**2,16*1024**2,20000,4096,64,100000,16*1024**2,512*1024**2,20000)
LAUNCH_ENTRIES={'workspace.img','workspace','build','build-config','gate-build'}
RELEASED_ENTRIES={'workspace','build','build-config','gate-build','released.json'}
HEX=re.compile('[0-9a-f]{64}')


def _canonical(value):return json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
def _hex(data):return hashlib.sha256(data).hexdigest()
def _time(deadline):need(type(deadline) in (int,float) and time.monotonic()<deadline)


def limits():
    from core.agent_publisher.git_base import GitDeltaLimits
    return GitDeltaLimits(*BASE_LIMITS)


def _ident(st,links=False):
    value=[st.st_dev,st.st_ino,st.st_uid,st.st_gid,stat.S_IMODE(st.st_mode)]
    return value+[st.st_nlink] if links else value


def _write_new(directory,name,data,mode):
    fd=_open_directory(str(directory))
    try:
        out=os.open(name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600,dir_fd=fd)
        try:
            view=memoryview(data)
            while view:
                n=os.write(out,view);need(n>0);view=view[n:]
            os.fchmod(out,mode);os.fsync(out);st=os.fstat(out)
        finally:os.close(out)
        os.fsync(fd);return st
    finally:os.close(fd)


def _read_exact(path,limit):
    parent=_open_directory(str(Path(path).parent))
    try:fd=os.open(Path(path).name,os.O_RDONLY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=parent)
    finally:os.close(parent)
    try:
        st=os.fstat(fd);need(stat.S_ISREG(st.st_mode) and st.st_nlink==1 and st.st_uid==os.geteuid()
                             and not st.st_mode&0o222 and st.st_size<=limit)
        raw=b''
        while len(raw)<=limit:
            chunk=os.read(fd,65536)
            if not chunk:break
            raw+=chunk
        need(len(raw)==st.st_size);return raw
    finally:os.close(fd)


def _seal_tree(path,deadline):
    """Readonly for everyone, owned by the installer; nothing writable remains."""
    for current,dirs,files in os.walk(path,topdown=False,followlinks=False):
        _time(deadline)
        for name in files:
            full=os.path.join(current,name);st=os.lstat(full)
            if stat.S_ISLNK(st.st_mode):continue
            need(stat.S_ISREG(st.st_mode) and st.st_nlink==1)
            os.chmod(full,0o555 if st.st_mode&0o111 else 0o444,follow_symlinks=False)
        for name in dirs:
            full=os.path.join(current,name)
            if not stat.S_ISLNK(os.lstat(full).st_mode):os.chmod(full,0o555,follow_symlinks=False)
    os.chmod(path,0o555)


# ---------------------------------------------------------------- base install

def capture_base(root,repo,commit,*,repository_id,git='/usr/bin/git',deadline):
    """Installer-only: current tree of one commit -> verified retained base.

    Streams exactly the commit and its current-tree objects (never history)
    into the publisher's create-only snapshot, verifies it, extracts a sealed
    readonly file tree for the tools container and records the build manifest.
    A tree the publisher refuses (for example a name it does not accept) fails
    closed here, before any profile can name it.
    """
    from core.agent_publisher.git_base import write_base_snapshot,BaseSnapshot,RawGitObject
    from services.agent_executor_build.base import entries as base_entries
    from services.agent_executor_build.materialize import BaseManifest,copy_verified_base
    from services.agent_executor_build.tree import Tree
    root=Path(root);need(re.fullmatch('[0-9a-f]{40}',commit or '') is not None)
    bases=root/'bases';need(bases.is_dir() and not bases.is_symlink())
    staging=bases/('.capture-'+str(uuid4()));staging.mkdir(mode=0o700)
    snapshot=staging/'snapshot';snapshot.mkdir(mode=0o700)
    env={'PATH':'/usr/bin:/bin','GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null','LC_ALL':'C'}
    def run(*args):
        _time(deadline)
        return subprocess.run([git,'-C',str(repo),*args],env=env,capture_output=True,check=True,
                              timeout=max(.1,deadline-time.monotonic())).stdout
    listed=run('ls-tree','-r','-t','--full-tree','--object-only',commit).split()
    process=subprocess.Popen([git,'-C',str(repo),'cat-file','--batch'],env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE)
    try:
        def get(oid):
            _time(deadline);process.stdin.write(oid+b'\n');process.stdin.flush()
            head=process.stdout.readline().split();need(len(head)==3 and head[0]==oid)
            size=int(head[2]);need(0<=size<=16*1024*1024);data=process.stdout.read(size)
            need(len(data)==size and process.stdout.read(1)==b'\n');return head[1].decode(),data
        kind,head=get(commit.encode());need(kind=='commit')
        tree=head.split(b'\n',1)[0];need(tree.startswith(b'tree '))
        seen=set()
        def objects():
            for oid in [tree[5:]]+listed:
                if oid in seen:continue
                seen.add(oid);kind,data=get(oid)
                need(kind in ('tree','blob'));yield RawGitObject(kind,data)
        ref=write_base_snapshot(root=str(snapshot),repository_id=repository_id,base_commit=RawGitObject('commit',head),
                                objects=objects(),limits=limits())
    finally:
        process.stdin.close();process.wait(timeout=5)
    base=BaseSnapshot.open_verified(root=str(snapshot),reference=ref,limits=limits())
    entries=base_entries(base,deadline=deadline)
    manifest=BaseManifest.from_entries(ref.base_commit,entries);need(manifest.tree_oid==ref.tree_oid)
    links=[[e.path,e.content.decode()] for e in entries if e.mode==0o120000];del entries
    extracted=staging/'tree';extracted.mkdir(mode=0o700)
    with Tree(str(extracted)) as destination:copy_verified_base(base,destination,deadline=deadline)
    _seal_tree(str(extracted),deadline)
    manifest_raw=manifest.encode();_write_new(staging,'manifest.json',manifest_raw,0o444)
    for path in (snapshot/'objects',snapshot):os.chmod(path,0o500)
    for name in os.listdir(snapshot/'objects'):os.chmod(snapshot/'objects'/name,0o400,follow_symlinks=False)
    os.chmod(snapshot/'manifest.json',0o400)
    doc={'schema':'registered-build-base/1','reference':{'repository_id':ref.repository_id,'base_commit':ref.base_commit,
         'snapshot_sha256':ref.snapshot_sha256,'tree_oid':ref.tree_oid},'manifest_sha256':_hex(manifest_raw),
         'symlinks':links,'tree_identity':_ident(os.lstat(extracted)),'files':len(manifest.entries)}
    _write_new(staging,'base.json',_canonical(doc),0o400)
    final=bases/ref.snapshot_sha256;need(not final.exists())
    os.rename(staging,final);os.chmod(final,0o755)
    fd=_open_directory(str(bases))
    try:os.fsync(fd)
    finally:os.close(fd)
    return ref.snapshot_sha256


def registered_base(root,snapshot_sha256,*,deadline,content=False):
    """Cheap identity checks; content=True re-verifies every retained object."""
    _time(deadline);need(type(snapshot_sha256) is str and HEX.fullmatch(snapshot_sha256) is not None)
    path=Path(root)/'bases'/snapshot_sha256
    st=os.lstat(path);need(stat.S_ISDIR(st.st_mode) and st.st_uid==os.geteuid() and stat.S_IMODE(st.st_mode)==0o755)
    need(set(os.listdir(path))=={'snapshot','tree','manifest.json','base.json'})
    raw=_read_exact(path/'base.json',1024*1024);doc=json.loads(raw);need(_canonical(doc)==raw)
    need(doc['schema']=='registered-build-base/1' and doc['reference']['snapshot_sha256']==snapshot_sha256)
    manifest_raw=_read_exact(path/'manifest.json',4*1024*1024);need(_hex(manifest_raw)==doc['manifest_sha256'])
    need(_ident(os.lstat(path/'tree'))==doc['tree_identity'])
    if content:
        from core.agent_publisher.git_base import BaseSnapshot,BaseSnapshotRef
        BaseSnapshot.open_verified(root=str(path/'snapshot'),reference=BaseSnapshotRef(**doc['reference']),limits=limits())
    _time(deadline)
    return doc,manifest_raw,path


def build_settings(root,profile,build,*,deadline):
    """Registration value for a build profile: exact base and fixed test list."""
    need(type(build) is dict and set(build)=={'base','tests'})
    doc,_,_=registered_base(root,build['base'],deadline=deadline,content=True)
    ref=doc['reference'];need(ref['base_commit']==profile.commit and ref['repository_id']==profile.repository_id)
    from services.agent_executor_build.tests_runner import TestCommand
    tests=build['tests'];need(type(tests) is list and 0<len(tests)<=MAX_TESTS)
    for row in tests:
        need(type(row) is list and len(row)==3 and type(row[1]) is list)
        TestCommand(row[0],tuple(row[1]),row[2])
    return {'base':build['base'],'tests':tests}


# ------------------------------------------------------- disk-image workspace

class WorkspaceImages:
    """Fixed-argv host tools; root only. One image per launch, never shared."""
    MKFS='/usr/sbin/mkfs.ext4'
    MOUNT='/usr/bin/mount'
    UMOUNT='/usr/bin/umount'

    def _run(self,argv,deadline):
        _time(deadline)
        subprocess.run(argv,env={'PATH':'/usr/sbin:/usr/bin:/sbin:/bin','LC_ALL':'C'},stdin=subprocess.DEVNULL,
                       capture_output=True,check=True,timeout=max(.1,deadline-time.monotonic()))

    def create(self,image,*,deadline):
        fd=os.open(image,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW|os.O_CLOEXEC,0o600)
        try:os.posix_fallocate(fd,0,IMAGE_BYTES);os.fsync(fd)
        finally:os.close(fd)
        # nodiscard: mkfs would otherwise discard the loop device, which punches
        # holes in the image and gives back the reserved space (staging run 2).
        self._run([self.MKFS,'-q','-F','-m','0','-E','root_owner=%d:%d,nodiscard'%(BUILD_UID,BUILD_UID),str(image)],deadline)

    def mount(self,image,point,*,deadline):
        self._run([self.MOUNT,'-t','ext4','-o','loop,nodev,nosuid',str(image),str(point)],deadline)

    def unmount(self,point,*,deadline):
        self._run([self.UMOUNT,str(point)],deadline)

    def proof(self,point,*,deadline):
        """Exactly one ext4 loop mount at point with nodev,nosuid, or None."""
        _time(deadline);point=str(point)
        def unescape(value):return re.sub(r'\\([0-7]{3})',lambda m:chr(int(m[1],8)),value)
        with open('/proc/self/mountinfo','rb') as stream:data=stream.read(1024*1024+1)
        need(len(data)<=1024*1024);rows=[]
        for line in data.decode('ascii').splitlines():
            fields=line.split();sep=fields.index('-')
            if unescape(fields[4])==point:rows.append((fields,sep))
        if not rows:return None
        need(len(rows)==1);fields,sep=rows[0];options=set(fields[5].split(','))
        need(fields[sep+1]=='ext4' and re.fullmatch('/dev/loop[0-9]+',unescape(fields[sep+2]))
             and {'rw','nodev','nosuid'}<=options and fields[3]=='/')
        return {'device':fields[2],'filesystem':'ext4','source':unescape(fields[sep+2])}


def _owner(path,uid,gid):os.chown(path,uid,gid,follow_symlinks=False)


def prepare(path,images,*,launch_id,intent_digest,profile_digest,settings,root,make_gate,deadline):
    """Allocate this launch's workspace, spool, config and CLI build gate."""
    from services.agent_executor_build.materialize import BaseManifest
    doc,manifest_raw,base_path=registered_base(root,settings['base'],deadline=deadline)
    manifest=BaseManifest.decode(manifest_raw);ref=doc['reference']
    image=path/'workspace.img';images.create(image,deadline=deadline)
    image_identity=_ident(os.lstat(image),True)
    point=path/'workspace';point.mkdir(mode=0o700)
    images.mount(image,point,deadline=deadline)
    proof=images.proof(point,deadline=deadline);need(proof is not None)
    lost=point/'lost+found'
    if lost.exists():os.rmdir(lost)
    os.chmod(point,0o700);workspace_identity=_ident(os.lstat(point))
    need(os.listdir(point)==[] and workspace_identity[2:]==[BUILD_UID,BUILD_UID,0o700])
    control=path/'build';control.mkdir(mode=0o755);_owner(control,0,0);os.chmod(control,0o755)
    spool=_write_new(control,'ready.json',b'',0o600);_owner(control/'ready.json',BUILD_UID,BUILD_UID)
    ready_identity=_ident(os.lstat(control/'ready.json'),True)
    need(ready_identity[2:]==[BUILD_UID,BUILD_UID,0o600,1] and spool.st_size==0)
    gate=make_gate(path/'gate-build',CLI_UID)
    ready={'schema':'minimoi.build-ready/1','launch_id':launch_id,'intent_digest':intent_digest,
           'profile_digest':profile_digest,'base_commit':ref['base_commit'],'tree_oid':ref['tree_oid'],
           'base_snapshot_sha256':ref['snapshot_sha256'],'manifest_sha256':doc['manifest_sha256'],
           'workspace_identity':workspace_identity}
    need(manifest.tree_oid==ref['tree_oid'] and manifest.commit==ref['base_commit'])
    config={'schema':'minimoi.build-config/1','ready':ready,'ready_identity':ready_identity,
            'manifest_sha256':doc['manifest_sha256'],'symlinks':doc['symlinks'],'tests':settings['tests']}
    config_raw=_canonical(config)
    directory=path/'build-config';directory.mkdir(mode=0o755);_owner(directory,0,0)
    _write_new(directory,'manifest.json',manifest_raw,0o444);_write_new(directory,'build.json',config_raw,0o444)
    os.chmod(directory,0o555)
    _time(deadline)
    return {'base':settings['base'],'image_identity':image_identity,'mount':proof,
            'workspace_identity':workspace_identity,'control_identity':_ident(os.lstat(control)),
            'ready_identity':ready_identity,'configuration_sha256':_hex(config_raw),
            'config_identity':_ident(os.lstat(directory)),'ready':ready,'gate':gate}


def resolve(path,images,recorded,*,root,snapshot_gate,deadline):
    """Exact retained identities; released workspaces resolve without a mount."""
    from services.agent_executor_build.preparation import BuildPaths
    from services.agent_executor_build.materialize import canonical
    doc,manifest_raw,base_path=registered_base(root,recorded['base'],deadline=deadline)
    names=set(os.listdir(path))-{'relay','brief.txt','launch.json','gate-cli','gate-tools'}
    point=path/'workspace'
    if names==RELEASED_ENTRIES:
        _released(path)
        need(os.listdir(point)==[] and images.proof(point,deadline=deadline) is None)
    else:
        need(names==LAUNCH_ENTRIES)
        need(_ident(os.lstat(path/'workspace.img'),True)==recorded['image_identity'])
        need(images.proof(point,deadline=deadline)==recorded['mount'])
        need(_ident(os.lstat(point))==recorded['workspace_identity'])
    control=path/'build';need(_ident(os.lstat(control))==recorded['control_identity'])
    need(os.listdir(control)==['ready.json'] and _ident(os.lstat(control/'ready.json'),True)==recorded['ready_identity'])
    directory=path/'build-config';need(_ident(os.lstat(directory))==recorded['config_identity'])
    need(sorted(os.listdir(directory))==['build.json','manifest.json'])
    config_raw=_read_exact(directory/'build.json',1024*1024);need(_hex(config_raw)==recorded['configuration_sha256'])
    need(_read_exact(directory/'manifest.json',4*1024*1024)==manifest_raw)
    need(json.loads(config_raw)['ready']==recorded['ready'])
    gate=snapshot_gate(path/'gate-build',CLI_UID);need(gate==recorded['gate'])
    _time(deadline)
    return BuildPaths(workspace=str(point),workspace_identity=tuple(recorded['workspace_identity']),
        control=str(control),control_identity=tuple(recorded['control_identity']),
        ready_identity=tuple(recorded['ready_identity']),configuration_sha256=recorded['configuration_sha256'],
        expected_ready_json=canonical(recorded['ready']).decode(),base_snapshot=str(base_path/'snapshot'),
        base_tree=str(base_path/'tree'),config_directory=str(directory),gate_directory=str(path/'gate-build'),
        gate_directory_identity=tuple(gate['directory']),gate_ready_identity=tuple(gate['ready']),
        gate_release_identity=tuple(gate['release'])).checked()


def _released(path):
    raw=_read_exact(path/'released.json',4096);doc=json.loads(raw)
    need(_canonical(doc)==raw and doc['schema']=='executor-build-workspace-released/1'
         and doc['reason'] in ('accepted','terminal','interrupted'))
    return doc


def discard(path,images,*,launch_id,reason,mounted_expected,deadline):
    """Unmount and delete the launch image. Marker first, so a crash resumes."""
    need(reason in ('accepted','terminal','interrupted'))
    marker=path/'released.json'
    if not marker.exists():
        _write_new(path,'released.json',_canonical({'schema':'executor-build-workspace-released/1',
                                                    'launch_id':launch_id,'reason':reason}),0o400)
    _released(path)
    point=path/'workspace';proof=images.proof(point,deadline=deadline)
    if proof is not None:
        need(mounted_expected is None or proof==mounted_expected);images.unmount(point,deadline=deadline)
        need(images.proof(point,deadline=deadline) is None)
    image=path/'workspace.img'
    if image.exists():
        need(not image.is_symlink());os.unlink(image)
    fd=_open_directory(str(path))
    try:os.fsync(fd)
    finally:os.close(fd)
    need(os.listdir(point)==[])
