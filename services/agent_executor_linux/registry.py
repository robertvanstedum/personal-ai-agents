"""Private retained-artifact registry and explicit installer utilities.

No qualification boolean, token copying, provider access or automatic deployment.
Live execution qualification belongs to Operator. This registry proves retained
physical/configuration identity, including after a lease expires for containment.
"""
from dataclasses import asdict
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path,PurePosixPath
import re
import select
import shutil
import signal
import stat
import subprocess
import tarfile
import time
from uuid import UUID,uuid4

from services.agent_executor_operator.profile import Profile,REVIEW
from services.agent_executor_operator.store import Store
from .adapter import Registry
from .config import CID,DIGEST,NAME,ResolvedLaunch,approved_environment,gate_identity,need,plan_copy
from .physical import LinuxCgroups,_open_directory,parent_relative
from .docker_api import EngineUnavailable
from . import build_workspace as bw

MAX_FILES=8192
MAX_TOTAL=512*1024*1024
MAX_FILE=16*1024*1024
MAX_JSON=8*1024*1024
WORKER_UID=65531


def canonical(value):return json.dumps(value,sort_keys=True,separators=(',',':'),allow_nan=False).encode()
def sha(data):return 'sha256:'+hashlib.sha256(data).hexdigest()
# What a review profile's build receipt and qualification facts bind in place of
# one checkout's projection: the checkout comes from the edition registry.
EDITION_PROJECTION=sha(canonical({'schema':'review-edition/1','checkout':'registered-per-launch'}))
def check_time(deadline):need(type(deadline) in (float,int) and time.monotonic()<deadline)


def reference(value):
    need(type(value) is str and re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}',value)
         and value not in ('.','..'))
    return value


def source_path(value):
    need(type(value) is str and 0<len(value)<=1024 and '\x00' not in value and '\\' not in value)
    path=PurePosixPath(value)
    need(not path.is_absolute() and str(path)==value and all(x not in ('','.','..') for x in path.parts))
    # Live runtime homes/root secrets are not source. Tracked fixtures whose
    # basename contains "credential" are not rejected by word matching.
    need('.git' not in path.parts)
    root_auth={'.aws','.ssh'}
    need(path.parts[0] not in root_auth)
    need(value not in ('.codex/auth.json','.claude/.credentials.json','.netrc'))
    if len(path.parts)==1:
        name=path.name.lower()
        need(not (name=='.env' or (name.startswith('.env.') and name not in ('.env.example','.env.sample','.env.template'))))
    return path.parts


def _identity(st):
    return {'device':st.st_dev,'inode':st.st_ino,'uid':st.st_uid,'mode':stat.S_IMODE(st.st_mode)}


def _stamp(st):
    return {**_identity(st),'bytes':st.st_size,'mtime_ns':st.st_mtime_ns,
            'ctime_ns':st.st_ctime_ns,'links':st.st_nlink,'gid':st.st_gid}


def _directory(path,uid,mode=None):
    fd=_open_directory(str(path))
    try:
        st=os.fstat(fd);need(st.st_uid==uid and stat.S_ISDIR(st.st_mode))
        if mode is None:need(not st.st_mode & 0o022)
        else:need(stat.S_IMODE(st.st_mode)==mode)
        return _identity(st)
    finally:os.close(fd)


def _root(path):
    path=Path(path);need(path.is_absolute())
    _directory(path,os.geteuid(),0o700)
    return path


def _mkdir(path,mode=0o700,uid=None):
    path.mkdir(mode=mode,exist_ok=False)
    if uid is not None and uid!=os.geteuid():os.chown(path,uid,uid)
    os.chmod(path,mode)
    return _directory(path,os.geteuid() if uid is None else uid,mode)


def _read(path,*,limit=MAX_JSON,deadline):
    check_time(deadline)
    path=Path(path);parent=_open_directory(str(path.parent))
    try:fd=os.open(path.name,os.O_RDONLY|os.O_NOFOLLOW,dir_fd=parent)
    finally:os.close(parent)
    try:
        before=os.fstat(fd);need(stat.S_ISREG(before.st_mode) and before.st_nlink==1
                                and before.st_uid==os.geteuid() and not before.st_mode & 0o022
                                and before.st_size<=limit)
        chunks=[];total=0
        while True:
            check_time(deadline);chunk=os.read(fd,min(65536,limit+1-total))
            if not chunk:break
            total+=len(chunk);need(total<=limit);chunks.append(chunk)
        after=os.fstat(fd)
        stamp=lambda st:(st.st_dev,st.st_ino,st.st_size,st.st_mtime_ns,st.st_ctime_ns,st.st_nlink)
        need(stamp(before)==stamp(after));return b''.join(chunks)
    finally:os.close(fd)


def _json(path,deadline):
    def pairs(values):
        out={}
        for k,v in values:need(k not in out);out[k]=v
        return out
    value=json.loads(_read(path,deadline=deadline),object_pairs_hook=pairs,parse_constant=lambda _:need(False))
    need(type(value) is dict);return value


def _immutable_bytes(path,data,*,limit=MAX_JSON):
    """Installer-only exact-byte NOREPLACE; no mutable authority updates."""
    need(type(data) is bytes and len(data)<=limit);path=Path(path)
    parent=_open_directory(str(path.parent))
    try:
        fd=os.open(path.name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=parent)
        try:
            view=memoryview(data)
            while view:
                n=os.write(fd,view);need(n>0);view=view[n:]
            os.fchmod(fd,0o400);os.fsync(fd)
        finally:os.close(fd)
        os.fsync(parent)
    finally:os.close(parent)


def _immutable(path,value):_immutable_bytes(path,canonical(value))


def initialize(root):
    """Explicit installer preparation; root must already be private and trusted."""
    root=_root(root)
    for name in ('profiles','checkouts','closures','workers','launches','bases','editions'):
        path=root/name
        if path.exists():_directory(path,os.geteuid(),0o700)
        else:_mkdir(path)


def git_tree(repo,commit,*,git='/usr/bin/git',deadline):
    """Read immutable local Git tree, bounded output; no fetch/hooks/filters."""
    need(re.fullmatch(r'(?:[a-f0-9]{40}|[a-f0-9]{64})',commit) and os.path.isabs(git))
    _open=_open_directory(str(Path(repo).absolute()));os.close(_open)
    env={'PATH':'/usr/bin:/bin','GIT_CONFIG_NOSYSTEM':'1','GIT_CONFIG_GLOBAL':'/dev/null',
         'GIT_CONFIG_COUNT':'0','GIT_TERMINAL_PROMPT':'0','GIT_NO_REPLACE_OBJECTS':'1','GIT_OPTIONAL_LOCKS':'0'}
    command=[git,'-C',str(repo),'ls-tree','-r','-z','--full-tree',commit]
    check_time(deadline)
    process=subprocess.Popen(command,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,env=env,start_new_session=True)
    out=bytearray()
    try:
        while True:
            check_time(deadline)
            ready,_,_=select.select([process.stdout],[],[],max(0,deadline-time.monotonic()))
            need(bool(ready));chunk=os.read(process.stdout.fileno(),65536)
            if not chunk:break
            out.extend(chunk);need(len(out)<=MAX_JSON)
        need(process.wait(timeout=max(.001,deadline-time.monotonic()))==0)
    finally:
        if process.poll() is None:
            os.killpg(process.pid,signal.SIGKILL);process.wait(timeout=2)
        process.stdout.close()
    result={}
    for raw in bytes(out).split(b'\x00'):
        if not raw:continue
        header,path=raw.split(b'\t',1);mode,kind,oid=header.decode('ascii').split()
        path=path.decode('utf8');source_path(path)
        need(mode in ('100644','100755','120000') and kind=='blob' and len(oid)==len(commit)
             and re.fullmatch(r'[a-f0-9]+',oid) and path not in result)
        result[path]={'git_blob':oid,'executable':mode=='100755','symlink':mode=='120000'}
        need(len(result)<=MAX_FILES)
    need(bool(result));return result


@contextmanager
def _archive(path,deadline):
    """Bounded streaming archive identity; never buffer a repository in RAM."""
    path=Path(path);parent=_open_directory(str(path.parent))
    try:fd=os.open(path.name,os.O_RDONLY|os.O_NOFOLLOW,dir_fd=parent)
    finally:os.close(parent)
    with os.fdopen(fd,'rb') as stream:
        before=os.fstat(stream.fileno())
        need(stat.S_ISREG(before.st_mode) and before.st_nlink==1 and before.st_uid==os.geteuid()
             and not before.st_mode & 0o022 and before.st_size<=MAX_TOTAL+16*1024*1024)
        digest=hashlib.sha256();count=0
        while True:
            check_time(deadline);chunk=stream.read(65536)
            if not chunk:break
            count+=len(chunk);need(count<=before.st_size);digest.update(chunk)
        need(count==before.st_size and _stamp(os.fstat(stream.fileno()))==_stamp(before))
        stream.seek(0)
        yield stream,'sha256:'+digest.hexdigest()
        need(_stamp(os.fstat(stream.fileno()))==_stamp(before));check_time(deadline)


def install_checkout(root,repo,commit,archive_path,*,git='/usr/bin/git',deadline,omit_symlinks=()):
    with _archive(archive_path,deadline) as (archive,archive_digest):
        return _install_checkout(root,repo,commit,archive,archive_digest,git=git,deadline=deadline,omit_symlinks=omit_symlinks)


def _install_checkout(root,repo,commit,archive,archive_digest,*,git,deadline,omit_symlinks):
    """Extract exact Git-archive bytes only after content matches actual Git tree.

    Never overlays an existing checkout. No archive symlink/hardlink/device,
    path traversal, credential paths or extra/missing Git members are accepted.
    """
    root=_root(root);initialize(root);expected=git_tree(repo,commit,git=git,deadline=deadline)
    need(type(omit_symlinks) is tuple and len(set(omit_symlinks))==len(omit_symlinks))
    need(set(omit_symlinks)=={p for p,f in expected.items() if f['symlink']})
    target=root/'checkouts'/archive_digest[7:]
    need(not target.exists());temp=root/'checkouts'/('.install-'+str(uuid4()));_mkdir(temp)
    tree=temp/'tree';_mkdir(tree);files={};omitted={};total=0
    try:
        with tarfile.open(fileobj=archive,mode='r|') as tar:
            need(tar.pax_headers.get('comment')==commit)
            for member in tar:
                check_time(deadline);name=member.name.rstrip('/') if member.isdir() else member.name
                parts=source_path(name)
                need(not member.islnk() and not member.isdev()
                     and not member.mode & 0o6000)
                if member.issym():
                    need(name in omit_symlinks and name not in omitted and expected[name]['symlink'])
                    target_bytes=member.linkname.encode('utf8');blob=hashlib.sha1() if len(commit)==40 else hashlib.sha256()
                    blob.update(f'blob {len(target_bytes)}\x00'.encode());blob.update(target_bytes)
                    need(blob.hexdigest()==expected[name]['git_blob'])
                    omitted[name]={'git_blob':blob.hexdigest(),'target_sha256':sha(target_bytes),'reason':'installer-declared-symlink-omission'}
                    continue
                if member.isdir():
                    need(any(p.startswith(name+'/') for p in expected));continue
                need(member.isfile() and name in expected and name not in files
                     and member.size<=MAX_FILE and member.size>=0 and not expected[name]['symlink'])
                need(bool(member.mode & 0o111)==expected[name]['executable'])
                total+=member.size;need(total<=MAX_TOTAL)
                parent=tree
                for part in parts[:-1]:
                    parent=parent/part
                    if not parent.exists():_mkdir(parent)
                    else:_directory(parent,os.geteuid(),0o700)
                fd=os.open(tree/name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
                try:
                    raw=tar.extractfile(member);need(raw is not None)
                    sha256=hashlib.sha256();blob=hashlib.sha1() if len(commit)==40 else hashlib.sha256()
                    blob.update(f'blob {member.size}\x00'.encode());count=0
                    while True:
                        check_time(deadline);chunk=raw.read(65536)
                        if not chunk:break
                        count+=len(chunk);need(count<=member.size);sha256.update(chunk);blob.update(chunk)
                        view=memoryview(chunk)
                        while view:
                            n=os.write(fd,view);need(n>0);view=view[n:]
                    need(count==member.size and blob.hexdigest()==expected[name]['git_blob'])
                    os.fchmod(fd,0o555 if expected[name]['executable'] else 0o444);os.fsync(fd)
                    files[name]={'bytes':count,'sha256':'sha256:'+sha256.hexdigest(),'identity':_stamp(os.fstat(fd)),**expected[name]}
                finally:os.close(fd)
        need(set(files)|set(omitted)==set(expected) and not set(files)&set(omitted))
        dirs={}
        for directory,_,_ in os.walk(tree,topdown=False):
            os.chmod(directory,0o555)
            fd=_open_directory(directory)
            try:
                os.fsync(fd);dirs[str(Path(directory).relative_to(tree))]=_stamp(os.fstat(fd))
            finally:os.close(fd)
        projection={'commit':commit,'omitted':omitted}
        manifest={'schema':'retained-checkout/2','commit':commit,'archive_sha256':archive_digest,
            'files':files,'directories':dirs,'total_bytes':total,'projection':projection,
            'projection_sha256':sha(canonical(projection)),
            'coverage':'declared-projection' if omitted else 'full-git-tree'}
        _immutable(temp/'manifest.json',manifest)
        os.rename(temp,target)
        fd=_open_directory(str(target.parent))
        try:os.fsync(fd)
        finally:os.close(fd)
        return {'archive_sha256':archive_digest,'manifest_sha256':sha(canonical(manifest)),
                'tree_identity':_directory(target/'tree',os.geteuid(),0o555),'projection_sha256':manifest['projection_sha256']}
    except BaseException:
        # Only our unexported fresh installer directory is cleaned up.
        if temp.exists():
            for directory,_,_ in os.walk(temp):os.chmod(directory,0o700)
            shutil.rmtree(temp)
        raise


def install_closure(root,path,expected_digest,*,deadline,kind='source',source_root=None):
    """Retain exact source/build manifest bytes; does not certify image contents."""
    root=_root(root);initialize(root);need(DIGEST.fullmatch(expected_digest))
    data=_read(path,deadline=deadline);need(sha(data)==expected_digest)
    value=json.loads(data);need(type(value) is dict and kind in ('source','build'))
    if kind=='source':
        need(type(value.get('files')) is dict and 0<len(value['files'])<=MAX_FILES)
        need(source_root is not None);source_root=Path(source_root)
        need(source_root.is_absolute());_directory(source_root,os.geteuid())
        retained=root/'closures'/(expected_digest[7:]+'.sources');_mkdir(retained)
        total=0
        for name,d in value['files'].items():
            source_path(name);need(type(d) is str and (CID.fullmatch(d) or DIGEST.fullmatch(d)))
            actual=_read(source_root/name,limit=MAX_FILE,deadline=deadline)
            need(hashlib.sha256(actual).hexdigest()==d.removeprefix('sha256:'))
            total+=len(actual);need(total<=MAX_TOTAL)
            _immutable_bytes(retained/hashlib.sha256(name.encode()).hexdigest(),actual,limit=MAX_FILE)
    else:need(value.get('schema')=='retained-executor-build/1')
    _immutable_bytes(root/'closures'/(expected_digest[7:]+'.json'),data)
    return expected_digest


def _source_closure(root,digest_value,deadline):
    """Validate actual retained source bytes, not just asserted manifest hashes."""
    need(DIGEST.fullmatch(digest_value));path=root/'closures'/(digest_value[7:]+'.json')
    raw=_read(path,deadline=deadline);need(sha(raw)==digest_value);doc=json.loads(raw)
    files=doc['files'];need(type(files) is dict and 0<len(files)<=MAX_FILES)
    retained=root/'closures'/(digest_value[7:]+'.sources');_directory(retained,os.geteuid(),0o700)
    names=set();total=0
    for name,d in files.items():
        source_path(name);need(type(d) is str and (CID.fullmatch(d) or DIGEST.fullmatch(d)))
        key=hashlib.sha256(name.encode()).hexdigest();need(key not in names);names.add(key)
        actual=_read(retained/key,limit=MAX_FILE,deadline=deadline);total+=len(actual);need(total<=MAX_TOTAL)
        need(hashlib.sha256(actual).hexdigest()==d.removeprefix('sha256:'))
    need(set(os.listdir(retained))==names);check_time(deadline)


def register_worker(root,auth_ref,*,identity_ref):
    """Explicit fresh-worker home creation before separate manual sign-in.

    identity_ref is retained provenance supplied by trusted installer; inode or
    this field is NOT independent proof of account origin or live qualification.
    No credentials are accepted, read or copied by this utility.
    """
    root=_root(root);initialize(root);reference(auth_ref);reference(identity_ref)
    worker=root/'workers'/auth_ref;_mkdir(worker)
    home=worker/'home';identity=_mkdir(home,0o700,WORKER_UID)
    _immutable(worker/'worker.json',{'schema':'dedicated-worker-home/1','auth_ref':auth_ref,
        'identity_ref':identity_ref,'home_identity':identity})
    return str(home)


def register_profile(root,profile,*,checkout,code_manifest,config_manifest,relay_manifest,build_manifest,
                     image_environments,network_id,cgroup_parents,kernel,deadline,build=None):
    """Explicit immutable physical registration, never execution qualification."""
    root=_root(root);initialize(root);need(type(profile) is Profile and type(kernel) is LinuxCgroups)
    need(CID.fullmatch(network_id) and set(image_environments)==set(cgroup_parents)=={'cli','tools'})
    need(code_manifest==profile.code_digest and config_manifest==profile.config_digest)
    for d in (code_manifest,config_manifest,relay_manifest):
        _source_closure(root,d,deadline)
    if profile.profile_id==REVIEW:need(checkout is None) # each launch resolves its registered edition
    else:
        need(type(checkout) is dict and 'readonly_mount' in checkout and DIGEST.fullmatch(checkout['archive_sha256'])
             and DIGEST.fullmatch(checkout['manifest_sha256']))
        raw=_read(root/'checkouts'/checkout['archive_sha256'][7:]/'manifest.json',deadline=deadline)
        need(sha(raw)==checkout['manifest_sha256'] and json.loads(raw)['commit']==profile.commit)
    _build_receipt(root,build_manifest,profile,code_manifest,config_manifest,relay_manifest,
        checkout_projection({'checkout':checkout}),deadline)
    _worker(root,profile.worker_auth_ref,deadline)
    for role in ('cli','tools'):
        approved_environment(tuple(image_environments[role]),role)
        _kernel_parent(kernel,cgroup_parents[role],deadline)
    if profile.profile_id=='claude-subscription-build-v1':
        # Exact retained base (fully re-verified here) and fixed test list.
        build=bw.build_settings(root,profile,build,deadline=deadline)
    else:need(build is None)
    doc={'schema':'registered-executor-profile/1','profile':asdict(profile),'profile_digest':profile.digest,
         'checkout':checkout,'code_manifest':code_manifest,'config_manifest':config_manifest,
         'relay_manifest':relay_manifest,'build_manifest':build_manifest,'image_environments':image_environments,
         'network_id':network_id,'cgroup_parents':cgroup_parents}
    if build is not None:doc['build']=build
    _immutable(root/'profiles'/(profile.digest[7:]+'.json'),doc)
    return profile.digest


def checkout_projection(doc):
    """Checkout binding of one registered profile document."""
    return EDITION_PROJECTION if doc['checkout'] is None else doc['checkout']['projection_sha256']


def _edition_path(root,repository_id,commit):
    reference(repository_id);need(type(commit) is str and re.fullmatch(r'(?:[a-f0-9]{40}|[a-f0-9]{64})',commit))
    return root/'editions'/(hashlib.sha256(canonical([repository_id,commit])).hexdigest()+'.json')


def register_edition(root,*,repository_id,commit,checkout,mounts,deadline):
    """Installer only: one sealed checkout as the review tree of (repository, commit).

    Create-only. Every file is verified again here, through the host readonly
    mount, before the record exists. The tree is a function of the commit alone;
    which artifact and operation are under review is bound by the packet.
    """
    root=_root(root);initialize(root);path=_edition_path(root,repository_id,commit)
    need(type(checkout) is dict and 'readonly_mount' in checkout)
    _verify_checkout(root,checkout,commit,deadline,mounts=mounts,content=True)
    doc={'schema':'review-edition/1','repository_id':repository_id,'commit':commit,'checkout':checkout}
    # Whole or absent: a crash here must leave something a repeated install can finish.
    need(not path.exists());draft=path.with_name('.'+path.name);draft.unlink(missing_ok=True)
    _immutable(draft,doc);os.rename(draft,path)
    fd=_open_directory(str(path.parent))
    try:os.fsync(fd)
    finally:os.close(fd)
    return doc


def review_edition(root,repository_id,commit,*,deadline):
    """The registered edition checkout, or None when this commit was never installed."""
    path=_edition_path(root,repository_id,commit)
    if not path.exists():return None
    doc=_json(path,deadline)
    need(set(doc)=={'schema','repository_id','commit','checkout'} and
         (doc['schema'],doc['repository_id'],doc['commit'])==('review-edition/1',repository_id,commit))
    return doc['checkout']


def edition_ready(root,repository_id,commit,*,mounts,deadline):
    """Installed and behind its readonly mount right now; resolve() verifies the files."""
    root=_root(root);checkout=review_edition(root,repository_id,commit,deadline=deadline);need(checkout is not None)
    proof=mounts.proof(root/'checkouts'/checkout['archive_sha256'][7:]/'tree',deadline)
    need(_stable_mount(proof)==checkout['readonly_mount'])


def _build_receipt(root,receipt_digest,profile,code,config,relay,projection,deadline):
    need(type(receipt_digest) is str and DIGEST.fullmatch(receipt_digest))
    raw=_read(root/'closures'/(receipt_digest[7:]+'.json'),deadline=deadline);need(sha(raw)==receipt_digest)
    receipt=json.loads(raw)
    need(receipt=={'schema':'retained-executor-build/1',
        'images':{'cli':profile.cli_image,'tools':profile.tools_image},
        'code_manifest':code,'config_manifest':config,'relay_manifest':relay,
        'relay_ref':profile.relay_ref,'checkout_projection_sha256':projection})


def _worker(root,auth_ref,deadline):
    reference(auth_ref);base=root/'workers'/auth_ref;_directory(base,os.geteuid(),0o700)
    doc=_json(base/'worker.json',deadline);need(doc['schema']=='dedicated-worker-home/1' and doc['auth_ref']==auth_ref)
    reference(doc['identity_ref']);actual=_directory(base/'home',WORKER_UID,0o700)
    need(actual==doc['home_identity'])
    return base/'home',doc


def worker_identity(root,auth_ref,*,deadline):
    """Registered enrolment identity of one worker seat (for seat separation checks)."""
    check_time(deadline);_,doc=_worker(_root(root),auth_ref,deadline);return doc['identity_ref']


def _kernel_parent(kernel,name,deadline):
    check_time(deadline);relative=parent_relative(name);boot=kernel._boot();mount=kernel._mount(relative)
    fd,st=kernel._parent(relative)
    try:identity=_identity(os.fstat(fd))
    finally:os.close(fd)
    need(kernel._boot()==boot and kernel._mount(relative)==mount);check_time(deadline)
    return {'boot':boot,'mount_id':mount[0],'mount_device':mount[1],'path':relative,'identity':identity}


def _allocation(store,launch_id):
    need(type(store) is Store and str(UUID(launch_id))==launch_id)
    row=store.get(launch_id);need(type(row) is dict)
    for role in ('cli','tools'):
        plan=plan_copy(row['roles'][role]['spec'])
        need(plan['labels']['launch']==launch_id and plan['labels']['intent']==row['digest']
             and plan['labels']['operator']==row['operator'])
    return row


def _gate_chown(path,gid):os.chown(path,0,gid,follow_symlinks=False)


def _gate_stamp(st,fifo=False):
    need(stat.S_ISFIFO(st.st_mode) if fifo else stat.S_ISDIR(st.st_mode))
    value=(st.st_dev,st.st_ino,st.st_uid,st.st_gid,stat.S_IMODE(st.st_mode))
    return value+(st.st_nlink,) if fifo else value


def _gate_snapshot(path,uid):
    fd=_open_directory(str(path))
    try:
        need(set(os.listdir(fd))=={'ready.fifo','release.fifo'})
        directory=gate_identity(_gate_stamp(os.fstat(fd)),5,0,0o755)
        result={'directory':list(directory)}
        for name,mode in (('ready',0o620),('release',0o640)):
            st=os.stat(name+'.fifo',dir_fd=fd,follow_symlinks=False)
            result[name]=list(gate_identity(_gate_stamp(st,True),6,uid,mode))
        return result
    finally:os.close(fd)


def _make_gate(path,uid):
    _mkdir(path,0o755);_gate_chown(path,0)
    fd=_open_directory(str(path))
    try:
        for name,mode in (('ready',0o620),('release',0o640)):
            os.mkfifo(name+'.fifo',mode,dir_fd=fd)
            _gate_chown(path/(name+'.fifo'),uid)
            os.chmod(name+'.fifo',mode,dir_fd=fd,follow_symlinks=False)
        os.fsync(fd)
    finally:os.close(fd)
    return _gate_snapshot(path,uid)


def prepare_launch(root,store,launch_id,*,kernel,deadline,images=None):
    """Installer/custodian preparation BEFORE create; never starts a container."""
    root=_root(root);row=_allocation(store,launch_id)
    need(row['terminal'] is None and not row['stop'] and not row['ambiguous']
         and all(e['id'] is None and not e['start'] for e in row['roles'].values()))
    plan=row['roles']['cli']['spec'];profile=_profile(root,plan['labels']['profile'],deadline)
    need(profile['profile']['worker_auth_ref']==plan['auth_ref'])
    home,worker=_worker(root,plan['auth_ref'],deadline);_exclusive_auth(store,row,launch_id,plan['auth_ref'])
    need(type(kernel) is LinuxCgroups)
    parents={role:_kernel_parent(kernel,profile['cgroup_parents'][role],deadline) for role in ('cli','tools')}
    path=root/'launches'/launch_id;marker=root/'launches'/('.prepare-'+launch_id+'.json')
    need(not path.exists() and not marker.exists())
    _immutable(marker,{'schema':'executor-physical-preparation/1','launch_id':launch_id,
        'profile_digest':plan['labels']['profile'],'intent_digest':row['digest']})
    _mkdir(path);relay=path/'relay';relay_identity=_mkdir(relay,0o755)
    # Empty root 0444 mount target for the brief bind. Docker mounts the readonly
    # relay directory first and cannot create /run/research/brief.txt inside it
    # (staging run 3: "make mountpoint ... read-only file system").
    fd=os.open(relay/'brief.txt',os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o444)
    try:os.fchmod(fd,0o444);os.fsync(fd);placeholder_identity=_identity(os.fstat(fd))
    finally:os.close(fd)
    gates={role:_make_gate(path/('gate-'+role),row['roles'][role]['spec']['uid']) for role in ('cli','tools')}
    brief=path/'brief.txt';fd=os.open(brief,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o444)
    try:os.fchmod(fd,0o444);os.fsync(fd);brief_identity=_identity(os.fstat(fd))
    finally:os.close(fd)
    doc={'schema':'executor-launch-physical/1','launch_id':launch_id,'profile_digest':plan['labels']['profile'],
         'intent_digest':row['digest'],'worker_auth_ref':plan['auth_ref'],'worker_identity':worker['home_identity'],
         'relay_identity':relay_identity,'relay_placeholder_identity':placeholder_identity,'brief_identity':brief_identity,'cgroup_identities':parents,'gates':gates}
    if profile['profile']['profile_id']=='claude-subscription-build-v1':
        need(all(callable(getattr(images,n,None)) for n in ('create','mount','unmount','proof')))
        doc['build']=bw.prepare(path,images,launch_id=launch_id,intent_digest=row['digest'],
            profile_digest=plan['labels']['profile'],settings=profile['build'],root=root,
            make_gate=_make_gate,deadline=deadline)
    _immutable(path/'launch.json',doc)
    return str(path)


def _profile(root,digest_value,deadline):
    need(type(digest_value) is str and DIGEST.fullmatch(digest_value))
    doc=_json(root/'profiles'/(digest_value[7:]+'.json'),deadline)
    need(doc['schema']=='registered-executor-profile/1' and doc['profile_digest']==digest_value)
    profile=Profile(**doc['profile']);need(profile.digest==digest_value)
    return doc


def _exclusive_auth(store,row,launch_id,auth_ref):
    if row['terminal'] is not None:return # Retained physical identity remains readable.
    for other in store.active():
        p=other['roles']['cli']['spec']
        if p['labels']['launch']!=launch_id:need(p['auth_ref']!=auth_ref)


class ReadOnlyCheckoutMount:
    """Actual host readonly bind mount proof; never creates/remounts anything."""
    def proof(self,tree,deadline):
        check_time(deadline);tree=str(tree);fd=_open_directory(tree)
        try:
            need(os.fstatvfs(fd).f_flag & os.ST_RDONLY)
            info=os.fstat(fd);identity=_identity(info)
        finally:os.close(fd)
        def read_kernel(path,limit):
            with open(path,'rb') as stream:data=stream.read(limit+1)
            need(len(data)<=limit);check_time(deadline);return data.decode('ascii')
        boot=str(UUID(read_kernel('/proc/sys/kernel/random/boot_id',80).strip()))
        def unescape(value):return re.sub(r'\\([0-7]{3})',lambda m:chr(int(m[1],8)),value)
        rows=[]
        for line in read_kernel('/proc/self/mountinfo',1024*1024).splitlines():
            fields=line.split();sep=fields.index('-');point=unescape(fields[4])
            if point==tree or point.startswith(tree+'/'):
                rows.append((fields,sep,point))
        need(len(rows)==1);fields,sep,point=rows[0]
        need(point==tree and 'ro' in fields[5].split(',')
             and fields[sep+1] in ('xfs','ext4','btrfs'))
        return {'mount_id':int(fields[0]),'device':fields[2],'root':unescape(fields[3]),
            'point':point,'filesystem':fields[sep+1],'source':unescape(fields[sep+2]),
            'boot':boot,'tree_identity':identity}


def _stable_mount(proof):
    # IDs/boot can change at a clean host reboot. Exact inode and every file's
    # retained ctime/metadata must still agree before such a mount is accepted.
    return {k:v for k,v in proof.items() if k not in ('mount_id','boot')}


def _verify_checkout(root,registered,commit,deadline,*,mounts=None,content=False):
    archive=registered['archive_sha256'];need(DIGEST.fullmatch(archive))
    base=root/'checkouts'/archive[7:];_directory(base,os.geteuid(),0o700)
    raw=_read(base/'manifest.json',deadline=deadline)
    need(sha(raw)==registered['manifest_sha256']);manifest=json.loads(raw)
    need(manifest['schema']=='retained-checkout/2' and manifest['commit']==commit and manifest['archive_sha256']==archive)
    need(sha(canonical(manifest['projection']))==manifest['projection_sha256']==registered['projection_sha256'])
    need(manifest['coverage']==('declared-projection' if manifest['projection']['omitted'] else 'full-git-tree'))
    files=manifest['files'];directories=manifest['directories']
    need(type(files) is dict and 0<len(files)<=MAX_FILES and type(directories) is dict and len(directories)<=MAX_FILES)
    tree=base/'tree';need(_directory(tree,os.geteuid(),0o555)==registered['tree_identity'])
    proof=None
    if mounts is not None:
        need(type(mounts) is ReadOnlyCheckoutMount)
        proof=mounts.proof(tree,deadline)
        if 'readonly_mount' in registered:need(_stable_mount(proof)==registered['readonly_mount'])
    elif not content:need(False)
    found=set();found_dirs=set();total=0
    def walk(fd,relative,depth):
        nonlocal total
        check_time(deadline);need(depth<=64)
        before=os.fstat(fd);need(relative in directories and _stamp(before)==directories[relative])
        found_dirs.add(relative)
        with os.scandir(fd) as entries:
            for entry in entries:
                check_time(deadline);name=entry.name if relative=='.' else relative+'/'+entry.name
                source_path(name);info=entry.stat(follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):
                    child=os.open(entry.name,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd)
                    try:walk(child,name,depth+1)
                    finally:os.close(child)
                else:
                    need(stat.S_ISREG(info.st_mode) and name in files and name not in found)
                    fact=files[name];need(_stamp(info)==fact['identity'] and info.st_nlink==1
                        and info.st_uid==os.geteuid() and not info.st_mode & 0o222)
                    need(type(fact['bytes']) is int and 0<=fact['bytes']<=MAX_FILE and info.st_size==fact['bytes'])
                    total+=info.st_size;need(total<=MAX_TOTAL);found.add(name)
                    if content:
                        data=_read(tree/name,limit=MAX_FILE,deadline=deadline)
                        need(len(data)==fact['bytes'] and sha(data)==fact['sha256'])
                        blob=hashlib.sha1() if len(commit)==40 else hashlib.sha256()
                        blob.update(f'blob {len(data)}\x00'.encode());blob.update(data)
                        need(blob.hexdigest()==fact['git_blob'])
                    check_time(deadline)
        need(_stamp(os.fstat(fd))==directories[relative])
    fd=_open_directory(str(tree))
    try:walk(fd,'.',0)
    finally:os.close(fd)
    need(found==set(files) and found_dirs==set(directories) and total==manifest['total_bytes'])
    if mounts is not None:need(mounts.proof(tree,deadline)==proof)
    check_time(deadline);return tree,proof


def seal_checkout(root,checkout,*,mounts,deadline):
    """After explicit host readonly mount: full revalidation, retain stable proof."""
    root=_root(root);base=root/'checkouts'/checkout['archive_sha256'][7:]
    manifest=_json(base/'manifest.json',deadline)
    _,proof=_verify_checkout(root,checkout,manifest['commit'],deadline,mounts=mounts,content=True)
    return {**checkout,'readonly_mount':_stable_mount(proof)}


class FilesystemRegistry(Registry):
    def __init__(self,*,root,ownership,kernel,mounts,images=None):
        self.root=_root(root);need(type(ownership) is Store and type(kernel) is LinuxCgroups and type(mounts) is ReadOnlyCheckoutMount)
        self.ownership,self.kernel,self.mounts=ownership,kernel,mounts
        self.images=bw.WorkspaceImages() if images is None else images

    def prepare(self,plan,*,deadline):
        check_time(deadline);plan=plan_copy(plan);launch_id=plan['labels']['launch']
        row=_allocation(self.ownership,launch_id);need(row['roles'][plan['role']]['spec']==plan)
        path=self.root/'launches'/launch_id
        marker=self.root/'launches'/('.prepare-'+launch_id+'.json')
        if path.exists() or marker.exists():
            # A partial, removed or changed registration is never repaired here.
            self.resolve(plan,deadline=deadline)
            return
        need(all(e['id'] is None and not e['start'] for e in row['roles'].values()))
        prepare_launch(self.root,self.ownership,launch_id,kernel=self.kernel,deadline=deadline,images=self.images)
        self.resolve(plan,deadline=deadline)

    def resolve(self,plan,*,deadline):
        check_time(deadline);plan=plan_copy(plan);launch_id=plan['labels']['launch']
        row=_allocation(self.ownership,launch_id);need(row['roles'][plan['role']]['spec']==plan)
        doc=_profile(self.root,plan['labels']['profile'],deadline);profile=Profile(**doc['profile'])
        # Reconstruct exact role spec from the retained canonical allocation.
        from core.mc_delegation_runner.container_backend import LaunchIntent
        intent=LaunchIntent(**row['intent'])
        need(profile.matches(intent) and profile.spec(intent,row['operator'],plan['role'])==plan)
        for key,expected in (('code_manifest',profile.code_digest),('config_manifest',profile.config_digest),('relay_manifest',doc['relay_manifest'])):
            d=doc[key];need(d==expected and DIGEST.fullmatch(d))
            _source_closure(self.root,d,deadline)
        _build_receipt(self.root,doc['build_manifest'],profile,profile.code_digest,profile.config_digest,doc['relay_manifest'],checkout_projection(doc),deadline)
        review=profile.profile_id==REVIEW;need((doc['checkout'] is None)==review)
        checkout=review_edition(self.root,intent.repository_id,intent.commit,deadline=deadline) if review else doc['checkout']
        need(checkout is not None) # an edition that was never installed cannot be launched
        tree,_=_verify_checkout(self.root,checkout,intent.commit,deadline,mounts=self.mounts)
        home,worker=_worker(self.root,profile.worker_auth_ref,deadline)
        _exclusive_auth(self.ownership,row,launch_id,profile.worker_auth_ref)
        marker=_json(self.root/'launches'/('.prepare-'+launch_id+'.json'),deadline)
        need(marker=={'schema':'executor-physical-preparation/1','launch_id':launch_id,
            'profile_digest':profile.digest,'intent_digest':row['digest']})
        launch=self.root/'launches'/launch_id;_directory(launch,os.geteuid(),0o700)
        physical=_json(launch/'launch.json',deadline)
        need(physical['schema']=='executor-launch-physical/1' and physical['launch_id']==launch_id
             and physical['profile_digest']==profile.digest and physical['intent_digest']==row['digest']
             and physical['worker_auth_ref']==profile.worker_auth_ref and physical['worker_identity']==worker['home_identity'])
        relay=launch/'relay';need(_directory(relay,os.geteuid(),0o755)==physical['relay_identity'])
        # Do not inspect/read auth contents or socket traffic. The host custodian
        # validates exact peer and stream identity independently.
        names=set(os.listdir(relay));need('brief.txt' in names and names<={'brief.txt','bridge.sock'})
        st=(relay/'brief.txt').lstat()
        need(stat.S_ISREG(st.st_mode) and st.st_nlink==1 and st.st_size==0
             and _identity(st)==physical['relay_placeholder_identity'])
        for child in relay.iterdir():
            if child.name=='brief.txt':continue
            st=child.lstat();need(stat.S_ISSOCK(st.st_mode) and st.st_uid==os.geteuid() and not st.st_mode & 0o007)
        brief=launch/'brief.txt';st=brief.lstat()
        need(stat.S_ISREG(st.st_mode) and st.st_nlink==1 and st.st_size<=32768
             and _identity(st)==physical['brief_identity'])
        build=profile.profile_id=='claude-subscription-build-v1'
        need(('build' in physical)==build)
        if not build:need(set(os.listdir(launch))=={'relay','brief.txt','launch.json','gate-cli','gate-tools'})
        gates={role:_gate_snapshot(launch/('gate-'+role),row['roles'][role]['spec']['uid']) for role in ('cli','tools')}
        need(gates==physical['gates']);gate=gates[plan['role']]
        parent=doc['cgroup_parents'][plan['role']]
        need(_kernel_parent(self.kernel,parent,deadline)==physical['cgroup_identities'][plan['role']])
        paths=None
        if build:
            # Identical launch-level paths for both roles; verified every time.
            need(physical['build']['base']==doc['build']['base'])
            paths=bw.resolve(launch,self.images,physical['build'],root=self.root,
                             snapshot_gate=_gate_snapshot,deadline=deadline)
        common={'build':paths,'plan_json':canonical(plan).decode(),'cgroup_parent':parent,
                'image_environment':tuple(doc['image_environments'][plan['role']]),
                'gate_directory':str(launch/('gate-'+plan['role'])),
                'gate_directory_identity':tuple(gate['directory']),
                'gate_ready_identity':tuple(gate['ready']),'gate_release_identity':tuple(gate['release'])}
        result=ResolvedLaunch(**common,checkout=str(tree)) if plan['role']=='tools' else ResolvedLaunch(
            **common,auth_home=str(home),relay_directory=str(relay),brief_file=str(brief),network_id=doc['network_id'])
        need(result.checked()==plan);check_time(deadline);return result

    def discard_build_workspace(self,launch_id,*,reason,deadline):
        """Unmount and delete one launch image. Only after the original
        allocation is terminal (accepted/terminal), or after a host reboot left
        it unmounted (interrupted). Never while the original may still write."""
        check_time(deadline);row=_allocation(self.ownership,launch_id)
        plan=plan_copy(row['roles']['tools']['spec']);need(plan['command_profile']=='build-tools-v1')
        launch=self.root/'launches'/launch_id;physical=_json(launch/'launch.json',deadline)
        need(physical['launch_id']==launch_id and 'build' in physical)
        if reason=='interrupted':
            need((row['terminal'] is None or row['ambiguous']) and row.get('boot')!=self.kernel._boot())
            need(self.images.proof(launch/'workspace',deadline=deadline) is None)
        else:need(row['terminal'] is not None and (reason=='terminal' or not row['ambiguous']))
        bw.discard(launch,self.images,launch_id=launch_id,reason=reason,
                   mounted_expected=physical['build']['mount'],deadline=deadline)
