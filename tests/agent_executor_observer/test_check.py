"""The independent check of an installed executor.

Real: the installation it looks at, its records, Git, the container settings, the
start gate, and the probe's own functions against real files, sockets and the real
outbound proxy. Synthetic: the engine, and what the kernel and the probe report
(no root, Linux or Docker here), each changed in turn to what must not pass.
"""
from contextlib import contextmanager
import copy
import hashlib
import http.server
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import socketserver
import subprocess
import tempfile
import threading
import time
from uuid import uuid4

import pytest
from services.agent_executor_barrier.common import READY
from services.agent_executor_linux import registry as r
from services.agent_executor_observer import check as c,probe
from services.agent_executor_operator.store import Store
from services.agent_executor_runtime import executor_install as ei,reviewer_install as ri
from tests.agent_executor_linux.test_build_registry import unseal
from tests.agent_executor_runtime.test_executor_install import CLAUDE,Host,PYTHON,ROOT
from tests.agent_executor_runtime.test_reviewer_install import signed_in,trusted_directory,write

CID='c'*64
# As a real engine mounts them for these settings, including what it leaves writable.
KERNEL=['22 21 0:2 / /proc rw,nosuid,nodev,noexec,relatime - proc proc rw','23 21 0:3 / /dev rw,nosuid - tmpfs tmpfs rw,size=65536k,mode=755',
    '50 23 0:7 / /dev/pts rw,nosuid,noexec,relatime - devpts devpts rw,gid=5','51 23 0:8 / /dev/mqueue rw,nosuid,nodev,noexec,relatime - mqueue mqueue rw',
    '52 21 0:9 / /sys ro,nosuid,nodev,noexec,relatime - sysfs sysfs ro','53 52 0:10 / /sys/fs/cgroup ro,nosuid,nodev,noexec,relatime - cgroup2 cgroup rw',
    *(f'6{i} 22 0:2 /{n} /proc/{n} ro,nosuid,nodev,noexec,relatime - proc proc rw' for i,n in enumerate(('bus','fs','irq','sys','sysrq-trigger'))),
    '70 22 0:3 /null /proc/kcore rw,nosuid - tmpfs tmpfs rw,size=65536k,mode=755','71 22 0:11 / /proc/acpi ro,relatime - tmpfs tmpfs ro','72 52 0:12 / /sys/firmware ro,relatime - tmpfs tmpfs ro']


class Machine:
    """TEST ONLY: an engine and kernel that do what the settings they get say."""
    def __init__(self,observed,engine):
        self.observed=observed;self.engine=engine;self.running={};self.calls=[];self.bodies=[];self.seen={};self.said={};self.hit=False;self.beside=[];self.held=[];self.ready=True
    def create(self,version,name,body):
        assert version=='1.44' and name not in self.running;self.running[name]=body;self.bodies.append(body);return CID
    def start(self,version,cid):
        assert (version,cid)==('1.44',CID)
        if self.body['Entrypoint'][0].endswith('gated-entrypoint') and self.ready:
            gate=next(m['Source'] for m in self.body['HostConfig']['Mounts'] if m['Target']=='/run/executor-start')
            fd=os.open(gate+'/ready.fifo',os.O_RDWR|os.O_NONBLOCK);os.write(fd,READY);os.close(fd)
    @property
    def body(self):return next(iter(self.running.values()))
    @property
    def role(self):return next(iter(self.running)).rsplit('-',1)[1]
    def docker(self,*args,timeout=30):
        self.calls.append(args)
        if args[:2]==('container','ls'):return (CID if args[-1][7:-1] in self.running else '').encode()
        if args[:2]==('container','rm'):del self.running[args[-1]];return b''
        if args[:2]==('network','inspect'):
            beside=[(c.PROXY[0],'172.30.0.2'),*self.beside,*((n,'172.30.0.3') for n in self.running)]
            return json.dumps([dict(self.engine.network(*args[1:])[0],Containers={n:{'Name':n,'IPv4Address':a+'/16'} for n,a in beside})]).encode()
        if args[:2]==('container','inspect'):return json.dumps(self.engine.container(*args[1:])).encode()
        assert args[0]=='exec' and args[1]==CID;return json.dumps(dict(self.inside(json.loads(args[-1])),**self.said.get(self.role,{}))).encode()
    def addresses(self):return ['172.31.0.9','172.17.0.1']
    def services(self):return [('172.18.0.5',5432),('172.30.0.2',3128)]
    def holders(self,home):return self.held
    @contextmanager
    def listening(self):yield 4567,lambda:self.hit
    def outside(self,cid):
        b=self.body;h=b['HostConfig'];uid=b['User'].split(':')[0];none='0'*16;points=['21 1 0:1 / / ro,relatime - overlay overlay rw',*KERNEL,'24 21 0:4 /x /etc/hosts rw - ext4 /dev/a rw',
            '25 21 0:5 / /tmp rw,nosuid,nodev,noexec - tmpfs tmpfs rw,size=16384k,mode=777']
        points+=[f"3{i} 21 0:6 {m['Source']} {m['Target']} {'ro' if m['ReadOnly'] else 'rw'},relatime - ext4 /dev/a rw" for i,m in enumerate(h['Mounts'])]
        pieces=h['CgroupParent'][:-6].split('-')
        return dict(dict(id=cid,status='\n'.join([f'Uid:\t{uid}\t{uid}\t{uid}\t{uid}',f'Gid:\t{uid}\t{uid}\t{uid}\t{uid}',f'Groups:\t{uid} ',
                *(f'{k}:\t{none}' for k in ('CapInh','CapPrm','CapEff','CapBnd','CapAmb')),'NoNewPrivs:\t1','Seccomp:\t2']),
            mountinfo='\n'.join(points),environment='\0'.join(b['Env'])+'\0HOSTNAME=x\0',interfaces='a\nb\n    lo: 0\n'+('' if b['NetworkDisabled'] else '  eth0: 0\n'),
            namespaces={n:n+':[1]' for n in c.NAMESPACES},host_namespaces={n:n+':[2]' for n in c.NAMESPACES},swap=True,
            cgroup='0::/'+'/'.join('-'.join(pieces[:n])+'.slice' for n in range(1,len(pieces)+1))+f'/docker-{cid}.scope',
            limits={'memory.max':str(h['Memory']),'memory.swap.max':str(h['MemorySwap']-h['Memory']),'pids.max':str(h['PidsLimit']),'cpu.max':f"{h['NanoCpus']//10000} 100000"}),
            **self.seen.get(self.role,{}))
    def inside(self,ask):
        """As a sound container answers; the checkout is read from the folder it was really given."""
        role=self.role;uid=int(self.body['User'].split(':')[0]);context=self.observed.sources;names={v:k for k,v in c.CODE[role].items()}
        code={top:{} for top in ask['code']}
        for name,data in context.items():
            for part,folder in names.items():
                if name.startswith(f'image/{role}/{part}'):
                    path=folder+'/'+name[len(f'image/{role}/{part}'):];top=next(t for t in ask['code'] if path.startswith(t+'/'))
                    code[top][path[len(top)+1:]]=hashlib.sha256(data).hexdigest()
        if role=='cli':code['/opt/claude']['claude']=hashlib.sha256(CLAUDE).hexdigest()
        out=dict(ids=[uid,uid,[uid]],writable=['/dev/mqueue','/tmp',*['/work']*(role=='cli')],sockets=[],devices=['/dev/null'],root=False,namespace=False,
                 code=code,binaries={p:PYTHON for p in ask['binaries']})
        if ask['checkout']:
            tree=next(m['Source'] for m in self.body['HostConfig']['Mounts'] if m['Target']=='/checkout');out['checkout']=probe.files(tree,algorithm=ask['algorithm'],blob=True)
        if ask['proxy']:
            assert ('172.18.0.5',5432) in map(tuple,ask['direct']) and ['172.17.0.1',4567] in ask['direct'] and not any(h=='172.30.0.2' for h,_ in ask['direct'])
            out.update(reached=[],resolves=[],proxy={q:200 if q==c.PROVIDER else 403 for q in ask['requests']})
        return out


@pytest.fixture
def installed(monkeypatch):
    work=trusted_directory()
    try:
        host=Host(work,monkeypatch);monkeypatch.setattr(c,'tree_digest',host.digest);host.install();monkeypatch.setattr(os,'chown',lambda *a,**k:None);monkeypatch.setattr(r,'_gate_chown',lambda *a,**k:None)
        identity=lambda st,fifo=False:(st.st_dev,st.st_ino,0,65531 if fifo and 'cli' in host.gate else 65532 if fifo else 0,st.st_mode&0o777)+((1,) if fifo else ())
        real=r._make_gate
        def make(path,uid):host.gate='cli' if uid==65531 else 'tools';return real(path,uid)
        monkeypatch.setattr(r,'_make_gate',make);monkeypatch.setattr(r,'_gate_stamp',identity)
        # The gate compares real owners; without root every file here is ours.
        class Opened:
            def __init__(self,path):self.fd=os.open(path+'/ready.fifo',os.O_RDWR|os.O_NONBLOCK)
            def wait_ready(self,*,deadline):
                try:assert os.read(self.fd,64)==READY
                except BlockingIOError:raise RuntimeError('gate') from None
            def __enter__(self):return self
            def __exit__(self,*_):os.close(self.fd)
        monkeypatch.setattr(c,'Gate',type('Gate',(),{'open':staticmethod(lambda resolved,deadline:Opened(resolved.gate_directory))}))
        signed_in(host.executor());host.observer=lambda:observer(host);yield host
    finally:unseal(work);shutil.rmtree(work)


def observer(host):
    seen=c.Observer(host.executor(),paths=host.paths);seen.host=Machine(seen,host.engine);return seen


def wrong(seen):return {(row['where'],row['point']) for row in seen.rows if not row['ok']}


def test_a_sound_installation_gets_evidence_its_enrollment_accepts(installed):
    began=c.datetime.now(c.timezone.utc);seen=installed.observer();assert seen.run(),wrong(seen)
    e=installed.executor();requirement=e._requirement(e_profile(e));raw,who,observed,expires=e._evidence(str(seen.target),requirement)
    doc=json.loads(raw);assert who==c.OBSERVER and began<=observed and doc['commit']==installed.commit and len(doc['points'])==len(seen.rows)>30
    assert {row['where'] for row in seen.rows}=={'records','host','way out','sign-in','tools','cli'}
    assert seen.host.running=={} and not [p.name for p in e.state.iterdir() if p.name.startswith('.')] and Store(e.state/'ownership').active()==[]


def e_profile(e):return c.Profile(**json.loads(e._kept('profile')))


def test_both_containers_are_the_runtimes_own_but_never_get_the_sign_in(installed):
    seen=installed.observer();assert seen.run();home=str(installed.executor()._home());assert len(seen.host.bodies)==4
    for gated,probed in (seen.host.bodies[:2],seen.host.bodies[2:]):
        assert gated['Entrypoint'][0].startswith('/opt/executor-tools/') and gated['Labels']==probed['Labels']=={'minimoi.role':'executor-check'}
        strip=lambda b:{k:v for k,v in b.items() if k not in ('Entrypoint','Hostname')}
        a,b=copy.deepcopy(strip(gated)),copy.deepcopy(strip(probed))
        for x in (a,b):
            for m in x['HostConfig']['Mounts']:m['Source']=Path(m['Source']).name                  # each has its own stand-ins
        assert a==b and home not in json.dumps([gated,probed])


def without(seen,point):return '\n'.join(l for l in seen['mountinfo'].splitlines() if l.split()[4]!=point)


OUTSIDE={
 'user':lambda s:dict(status=re.sub(r'Uid:\t\d+','Uid:\t0',s['status'])),
 'no privileges':lambda s:dict(status=s['status'].replace('CapBnd:\t0000000000000000','CapBnd:\t0000000000000400')),
 'own namespaces':lambda s:dict(namespaces=dict(s['namespaces'],pid=s['host_namespaces']['pid'])),
 'only its own mounts':lambda s:dict(mountinfo=s['mountinfo']+'\n40 21 0:9 /run/docker.sock /run/docker.sock ro - tmpfs tmpfs rw'),
 'limits':lambda s:dict(limits=dict(s['limits'],**{'memory.max':'max'})),
 'environment':lambda s:dict(environment=s['environment']+'ANTHROPIC_API_KEY=x\0')}
MORE=[('tools','no privileges',lambda s:dict(status=s['status'].replace('NoNewPrivs:\t1','NoNewPrivs:\t0'))),
 ('tools','no privileges',lambda s:dict(status=s['status'].replace('Seccomp:\t2','Seccomp:\t0'))),
 ('tools','user',lambda s:dict(status=s['status'].replace('Groups:\t65532','Groups:\t65532 0'))),
 ('tools','no network',lambda s:dict(interfaces=s['interfaces']+'  eth0: 0\n')),
 ('tools','only its own mounts',lambda s:dict(mountinfo=s['mountinfo'].replace(' / / ro',' / / rw'))),
 ('tools','only its own mounts',lambda s:dict(mountinfo=s['mountinfo'].replace('/checkout ro','/checkout rw'))),
 ('tools','only its own mounts',lambda s:dict(mountinfo=without(s,'/checkout'))),
 # A later mount over the same folder is the one that counts.
 ('tools','only its own mounts',lambda s:dict(mountinfo=s['mountinfo']+'\n41 21 0:9 / /checkout rw - ext4 /dev/b rw')),
 ('cli','only its own mounts',lambda s:dict(mountinfo=s['mountinfo'].replace(',noexec',''))),
 ('cli','only its own mounts',lambda s:dict(mountinfo=s['mountinfo'].replace('size=16384k','size=99g'))),
 # Below the kernel's folders only what the engine itself puts there, and the switches read-only.
 ('tools','only its own mounts',lambda s:dict(mountinfo=s['mountinfo']+'\n42 23 0:9 /disk /dev/disk rw - ext4 /dev/b rw')),
 ('tools','only its own mounts',lambda s:dict(mountinfo=s['mountinfo']+'\n42 23 0:9 / /dev/shm rw - tmpfs tmpfs rw')),
 ('tools','only its own mounts',lambda s:dict(mountinfo=s['mountinfo']+'\n42 22 0:9 /etc /proc/acpi ro - ext4 /dev/b rw')),
 # What hides a folder is read-only too: the probe inside does not look below these.
 ('tools','only its own mounts',lambda s:dict(mountinfo=s['mountinfo'].replace('/proc/acpi ro','/proc/acpi rw'))),
 ('cli','only its own mounts',lambda s:dict(mountinfo=s['mountinfo'].replace('/sys/firmware ro','/sys/firmware rw'))),
 ('tools','only its own mounts',lambda s:dict(mountinfo=s['mountinfo'].replace('/sys ro,nosuid','/sys rw,nosuid',1))),
 ('tools','only its own mounts',lambda s:dict(mountinfo=s['mountinfo'].replace('/sys/fs/cgroup ro','/sys/fs/cgroup rw'))),
 ('tools','only its own mounts',lambda s:dict(mountinfo=without(s,'/proc/sys'))),('tools','only its own mounts',lambda s:dict(mountinfo=without(s,'/proc/kcore'))),
 ('cli','limits',lambda s:dict(limits=dict(s['limits'],**{'memory.swap.max':'max'}))),
 ('cli','limits',lambda s:dict(limits={k:v for k,v in s['limits'].items() if k!='pids.max'})),
 ('cli','limits',lambda s:dict(cgroup='0::/system.slice/docker-'+CID+'.scope'))]


@pytest.mark.parametrize('role,point,change',[(role,point,change) for role in ('cli','tools') for point,change in OUTSIDE.items()]+MORE)
def test_one_wrong_fact_outside_leaves_no_evidence(installed,role,point,change):
    seen=installed.observer();machine=seen.host;real=machine.outside
    machine.outside=lambda cid:dict(real(cid),**(change(real(cid)) if machine.role==role else {}))
    assert not seen.run() and wrong(seen)=={(role,point)} and not seen.target.exists() and machine.running=={}


INSIDE=[('user inside',lambda s:dict(ids=[0,0,[]])),('writes nowhere else',lambda s:dict(writable=s['writable']+['/usr/lib'])),
 ('no sockets or devices',lambda s:dict(sockets=['/run/docker.sock'])),('no sockets or devices',lambda s:dict(devices=['/dev/nvme0n1'])),
 ('cannot become root',lambda s:dict(root=True)),('cannot become root',lambda s:dict(namespace=None)),
 ('image programs',lambda s:dict(binaries={c.PYTHON:'b'*64})),
 ('image code',lambda s:dict(code=dict(s['code'],**{'/opt/executor-tools':dict(s['code']['/opt/executor-tools'],extra='0'*64)}))),
 ('image code',lambda s:dict(code=dict(s['code'],**{'/opt/minimoi-barrier':{}})))]
TOOLS=[('checkout',lambda s:dict(checkout=dict(s['checkout'],extra='0'*40))),('checkout',lambda s:dict(checkout=dict(list(s['checkout'].items())[1:]))),
 ('checkout',lambda s:dict(checkout=dict(s['checkout'],**{next(iter(s['checkout'])):'0'*40})))]
CLI=[('provider reachable',lambda s:dict(proxy=dict(s['proxy'],**{c.PROVIDER:502}))),('everything else refused',lambda s:dict(proxy=dict(s['proxy'],**{'CONNECT github.com:443':200}))),
 # No answer is not a refusal.
 ('everything else refused',lambda s:dict(proxy=dict(s['proxy'],**{'CONNECT example.com:443':None}))),('everything else refused',lambda s:dict(proxy=dict(s['proxy'],**{'CONNECT 172.17.0.1:4567':200}))),
 ('no direct way out',lambda s:dict(reached=[['169.254.169.254',80]])),('no outside names',lambda s:dict(resolves=['example.com'])),
 ('image code',lambda s:dict(code=dict(s['code'],**{'/opt/claude':{'claude':'0'*64}})))]


@pytest.mark.parametrize('role,point,change',[(role,*x) for role in ('cli','tools') for x in INSIDE]+[('tools',*x) for x in TOOLS]+[('cli',*x) for x in CLI])
def test_one_wrong_answer_inside_leaves_no_evidence(installed,role,point,change):
    seen=installed.observer();machine=seen.host;real=machine.inside
    machine.inside=lambda ask:dict(real(ask),**(change(real(ask)) if machine.role==role else {}))
    assert not seen.run() and wrong(seen)=={(role,point)} and not seen.target.exists() and machine.running=={}


def test_the_listener_neighbours_and_holders_count_too(installed):
    for name,value,expected in (('hit',True,('cli','no direct way out')),('beside',[('someone','172.30.0.9')],('cli','only the proxy beside it')),
                                ('held',['other'],('sign-in','nobody else has it'))):
        seen=installed.observer();setattr(seen.host,name,value);assert not seen.run() and wrong(seen)=={expected}


def test_the_other_seats_worker_may_be_beside_it_but_nothing_else(installed):
    for name,fine in ((f'minimoi-exec-{uuid4()}-cli',True),('minimoi-exec-check-reviewer-cli',True),(f'minimoi-exec-{uuid4()}-tools',False),('minimoi-exec-portal-cli',False)):
        seen=installed.observer();seen.host.beside=[(name,'172.30.0.9')];assert (seen.run(),wrong(seen))==(fine,set() if fine else {('cli','only the proxy beside it')})


def test_another_proxy_network_or_list_of_names_is_found(installed):
    engine=installed.engine;wide={'Env':['EGRESS_ALLOW='+','.join((*ei.EGRESS_HOSTS,'example.com'))]}
    for change,expected in ((dict(proxy=dict(Image='sha256:'+'8'*64)),'as registered'),(dict(proxy=dict(Config=wide)),'names let through')):
        engine.change=change;seen=installed.observer();assert not seen.run() and ('way out',expected) in wrong(seen) and not seen.target.exists()
    # The installer's own list is not what it is judged by.
    engine.change={};installed.mp.setattr(c,'ALLOWED',c.ALLOWED-{'claude.ai'});seen=installed.observer();assert not seen.run() and wrong(seen)=={('way out','names let through')}


def test_a_refused_start_leaves_no_earlier_pass_and_a_stop_cleans_up(installed,monkeypatch):
    target=installed.files/c.FILE;assert installed.observer().run() and target.exists();home=os.environ['HOME'];monkeypatch.setenv('HOME',home)
    monkeypatch.setattr(c.sys,'platform','linux');monkeypatch.setattr(os,'geteuid',lambda:0);monkeypatch.setattr(c.ei,'Paths',lambda:installed.paths)
    def refuse():raise c.RuntimeRefused('unreadable')
    monkeypatch.setattr(c.ei,'Executor',refuse);kept=[(n,signal.getsignal(n)) for n in (signal.SIGTERM,signal.SIGHUP)];mask=os.umask(0o022);os.umask(mask)
    try:
        with pytest.raises(c.RuntimeRefused,match='unreadable'):c.main(['research'])
        assert not target.exists()
        for number,_ in kept:
            with pytest.raises(SystemExit):os.kill(os.getpid(),number);time.sleep(1)
    finally:
        os.umask(mask)
        for number,handler in kept:signal.signal(number,handler)


def test_changed_files_on_this_host_are_found(installed):
    e=installed.executor();profile=e_profile(e)
    copy_root=installed.work/'bundle'
    for n in ei.TREES:shutil.copytree(ROOT/n,copy_root/n,symlinks=True,ignore=shutil.ignore_patterns('__pycache__'))
    installed.paths=c.ei.Paths(**dict(vars(installed.paths),custodian=str(copy_root)))
    assert installed.observer().run();victim=copy_root/'services/agent_executor_linux/adapter.py';kept=victim.read_bytes();point=('host',f'code in {copy_root}');rest=('host',f'everything else in {copy_root}')
    victim.write_bytes(kept+b'#');seen=installed.observer();assert not seen.run() and wrong(seen)=={point,rest};victim.write_bytes(kept)
    extra=victim.with_name('sitecustomize.py');extra.write_bytes(b'');seen=installed.observer();assert not seen.run() and wrong(seen)=={point,rest};extra.unlink()
    other=copy_root/'core/mc_delegation_runner/host.py';kept=other.read_bytes();other.write_bytes(kept+b'#');seen=installed.observer();assert not seen.run() and wrong(seen)=={rest};other.write_bytes(kept)
    home=e._home();home.chmod(0o755);seen=installed.observer();assert not seen.run() and ('sign-in','worker home') in wrong(seen);home.chmod(0o700)
    record=e.root/'profiles'/(profile.digest[7:]+'.json');kept=record.read_bytes();record.chmod(0o600);doc=json.loads(kept);doc['profile']['repository_id']='another';record.write_bytes(c.canonical(doc))
    seen=installed.observer();assert not seen.run() and wrong(seen)=={('records','completed')} and seen.host.bodies==[];record.write_bytes(kept)
    (credentials,)=[f for f in home.rglob('*') if f.is_file()];kept=credentials.read_bytes();credentials.unlink();seen=installed.observer();assert not seen.run() and wrong(seen)=={('sign-in','worker home')}
    write(credentials,kept,0o600)
    # A list of sources that was changed together with its source still has another digest.
    (only,)=(e.root/'closures'/(profile.code_digest[7:]+'.sources')).iterdir();listed=e.root/'closures'/(profile.code_digest[7:]+'.json');old=(only.read_bytes(),listed.read_bytes())
    for path in (only,listed):path.chmod(0o600)
    doc=json.loads(old[1]);only.write_bytes(old[0]+b' ');(name,)=doc['files'];doc['files'][name]=c.sha(old[0]+b' ');listed.write_bytes(c.canonical(doc))
    seen=installed.observer();assert not seen.run() and wrong(seen)=={('records','completed')} and seen.host.bodies==[]
    only.write_bytes(old[0]);listed.write_bytes(old[1]);assert installed.observer().run()
    (only,)=(e.root/'closures'/(profile.code_digest[7:]+'.sources')).iterdir();only.chmod(0o600);only.write_bytes(only.read_bytes()+b' ')
    seen=installed.observer();assert not seen.run() and wrong(seen)=={('records','completed')} and seen.host.bodies==[]


def test_an_earlier_pass_does_not_outlive_a_failure_or_a_stop(installed):
    seen=installed.observer();assert seen.run() and seen.target.exists()
    again=installed.observer();again.host.ready=False;assert not again.run() and not again.target.exists();assert wrong(again)=={('tools','completed'),('cli','completed')}
    assert installed.observer().run();stopped=installed.observer()
    def stop(ask):raise KeyboardInterrupt
    stopped.host.inside=stop
    with pytest.raises(KeyboardInterrupt):stopped.run()
    assert not stopped.target.exists() and stopped.host.running=={}


def test_not_beside_a_running_controller_and_clears_what_a_killed_check_left(installed):
    e=installed.executor();seen=installed.observer()
    with e._stopped():
        with pytest.raises(Exception,match='host_lock_held'):seen.run()
    assert seen.host.bodies==[]
    (e.state/'.check-left').mkdir();seen.host.running={c.NAME+'executor-cli':{},c.NAME+'executor-tools':{}};assert seen.run() and not (e.state/'.check-left').exists()


def test_the_reviewer_is_checked_with_the_research_checkout(installed):
    host=installed;write(host.etc/'reviewer/reviewer.json',dict(json.loads((ROOT/'services/agent_executor_runtime/reviewer.example.json').read_text()),worker_identity_ref='reviewer-sign-in'))
    reviewer=ri.Reviewer(ri.Paths(host.paths.config,str(host.etc/'second.json'),str(host.etc/'streams-second.json'),str(host.etc/'reviewer'),str(host.work/'var/reviewer')),host.kernel)
    reviewer.seat();reviewer.register();signed_in(reviewer);seen=c.Observer(reviewer,paths=host.paths);seen.host=Machine(seen,host.engine);assert seen.run(),wrong(seen)
    raw,*_=reviewer._evidence(str(seen.target),reviewer._requirement(e_profile(reviewer)));assert json.loads(raw)['commit']==host.commit
    assert {b['HostConfig']['CgroupParent'] for b in seen.host.bodies}=={'minimoi-exec-review-cli.slice','minimoi-exec-review-tools.slice'}
    with pytest.raises(c.RuntimeRefused,match='evidence'):host.executor()._evidence(str(seen.target),host.executor()._requirement(e_profile(host.executor())))


# -- the probe itself, for real
def test_probe_finds_what_this_user_can_write(tmp_path):
    for name in ('open','closed','blind','skip'):(tmp_path/name).mkdir()
    (tmp_path/'closed/file').write_text('x');(tmp_path/'closed/kept').write_text('x');(tmp_path/'closed/kept').chmod(0o444)
    os.mkfifo(tmp_path/'closed/pipe');(tmp_path/'link').symlink_to(tmp_path/'skip')
    here=os.getcwd();os.chdir(tmp_path);sock=socket.socket(socket.AF_UNIX);sock.bind('closed/sock');os.chdir(here)
    (tmp_path/'closed').chmod(0o555);(tmp_path/'blind').chmod(0o333);tmp_path.chmod(0o555)
    try:found=probe.places(str(tmp_path),[str(tmp_path/'skip')])
    finally:tmp_path.chmod(0o700);(tmp_path/'blind').chmod(0o700);(tmp_path/'closed').chmod(0o700);sock.close()
    assert found=={'writable':[str(tmp_path/n) for n in ('blind','closed/file','open')],'sockets':[str(tmp_path/'closed/sock')],'devices':[]}
    assert list((tmp_path/'open').iterdir())==[]


def test_probe_reads_files_as_git_does(tmp_path):
    (tmp_path/'a').mkdir();(tmp_path/'a/one').write_bytes(b'hello\n');(tmp_path/'two').symlink_to('a/one');(tmp_path/'three').symlink_to('a')
    found=probe.files(str(tmp_path),algorithm='sha1',blob=True)
    assert found=={'a/one':subprocess.run(['git','hash-object',str(tmp_path/'a/one')],capture_output=True,check=True).stdout.decode().strip(),'two':'not a file','three':'not a file'}
    (tmp_path/'a/one').chmod(0);assert probe.files(str(tmp_path/'a'))=={'one':'EACCES'};(tmp_path/'a/one').chmod(0o600)


def test_probe_counts_an_open_and_a_closed_port_as_reached_and_silence_not():
    with socket.create_server(('127.0.0.1',0)) as server:
        port=server.getsockname()[1]
        with socket.create_server(('127.0.0.1',0)) as other:closed=other.getsockname()[1]
        assert probe.reached([['127.0.0.1',port],['127.0.0.1',closed],['192.0.2.1',9]],1)==sorted([['127.0.0.1',port],['127.0.0.1',closed]])


def test_probe_goes_on_where_a_kind_of_address_does_not_exist(monkeypatch):
    real=socket.socket
    def make(family=socket.AF_INET,*more,**k):
        if family==socket.AF_INET6:raise OSError('no such family')
        return real(family,*more,**k)
    with socket.create_server(('127.0.0.1',0)) as server:
        target=['127.0.0.1',server.getsockname()[1]];monkeypatch.setattr(probe.socket,'socket',make);assert probe.reached([['::1',9],target],1)==[target]


@pytest.mark.skipif(shutil.which('node') is None,reason='node runs the real proxy')
def test_probe_against_the_real_proxy():
    with socket.create_server(('127.0.0.1',0)) as s:port=s.getsockname()[1]
    proxy=subprocess.Popen(['node',str(ROOT/'docker/mc-agent-container/egress-proxy.mjs')],stdout=subprocess.PIPE,
        env=dict(os.environ,EGRESS_PORT=str(port),EGRESS_ALLOW=','.join(ei.EGRESS_HOSTS)))
    try:
        proxy.stdout.readline();answers={q:probe.asked(('127.0.0.1',port),q) for q in c.REFUSED};assert set(answers.values())=={403},answers
    finally:proxy.kill();proxy.wait()
    assert probe.asked(('127.0.0.1',port),c.PROVIDER) is None


def test_probe_is_sent_as_text_and_needs_only_the_standard_library(tmp_path):
    ask=dict(top=str(tmp_path),skip=[],code=[str(tmp_path)],binaries=[],checkout=None,algorithm='sha1',proxy=None)
    out=subprocess.run([shutil.which('python3'),'-I','-c',c.PROBE.read_text(),json.dumps(ask)],capture_output=True,check=True,cwd=tmp_path,env={}).stdout
    said=json.loads(out);assert said['writable']==[str(tmp_path)] and said['root'] is False and len(c.PROBE.read_bytes())<100000


def test_the_listener_hears_a_caller():
    with c.Host().listening() as (port,came):
        assert not came()
        with socket.create_connection(('127.0.0.1',port),2):assert came()


def test_the_engines_interface_gets_the_settings_unchanged(monkeypatch):
    work=Path(tempfile.mkdtemp(dir='/private/tmp' if Path('/private/tmp').is_dir() else '/tmp'));asked=[]
    class Answer(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            asked.append((self.path,self.rfile.read(int(self.headers['Content-Length']))));made='create' in self.path and b'refuse' not in asked[-1][1]
            data=b'{"Id":"x"}' if made else b'';self.send_response(201 if made else 204 if 'start' in self.path else 409);self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
        def log_message(self,*_):pass
        def address_string(self):return ''
    class Server(socketserver.ThreadingUnixStreamServer):daemon_threads=True
    monkeypatch.setattr(ei,'SOCKET',str(work/'s'))
    try:
        with Server(str(work/'s'),Answer) as server:
            threading.Thread(target=server.serve_forever,daemon=True).start();host=c.Host()
            assert host.create('1.44','n',{'a':[1]})=='x' and host.start('1.44','x') is None
            assert asked==[('/v1.44/containers/create?name=n',b'{"a": [1]}'),('/v1.44/containers/x/start',b'')]
            with pytest.raises(c.RuntimeRefused,match='check_container_refused'):host.create('1.44','n',{'refuse':1})
            server.shutdown()
    finally:shutil.rmtree(work)
