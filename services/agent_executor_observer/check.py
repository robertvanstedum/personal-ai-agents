"""Root only: does the installed executor really hold a worker the way it was registered?

  python -B -m services.agent_executor_observer.check research
  python -B -m services.agent_executor_observer.check reviewer

Run it before each enrollment, with the controller stopped. It starts each worker
image exactly as the runtime would, once up to the start gate and once with its own
probe instead of the worker, and looks at that container from outside (the kernel's
own records) and from inside (what the worker's user can really do). Only when every
point holds does it write the evidence file an enrollment asks for; otherwise no
evidence is left, not even an earlier one.

It shares the host and root with the runtime, and takes from it where things are and
the container settings under test. What counts as sound is written down here and not
taken from there, and nothing in the runtime calls this program. It makes no model
call, gives no container the sign-in and never opens that file. So it says nothing
about whether the provider still accepts the sign-in, or about the quality of a result.
The reviewer gets a new checkout for each review, usually after this check. It is tried
with the research checkout instead; the runtime verifies the real one at each launch.
"""
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime,timedelta,timezone
import hashlib
import http.client
import json
import os
from pathlib import Path
import pwd
import re
import select
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
from uuid import uuid4

from core.mc_delegation_runner.container_backend import LaunchIntent
from core.mc_delegation_runner.host import tree_digest
from services.agent_executor_barrier.host import Gate
from services.agent_executor_linux import registry as r
from services.agent_executor_linux.config import ResolvedLaunch,create_body
from services.agent_executor_operator.profile import Profile
from services.agent_executor_runtime import executor_install as ei,reviewer_install as ri
from services.agent_executor_runtime.configuration import RuntimeRefused,decode,need
from services.agent_executor_runtime.seat_install import encoded,entry,put,sweep

OBSERVER='independent-check'
NAME='minimoi-exec-check-'                                 # fixed names: whatever a killed check left is found again
FILE='qualification-evidence.json'
PROBE=Path(__file__).with_name('probe.py')
PYTHON='/usr/local/bin/python3'
MIB=1024*1024

# -- what a sound worker container looks like
UID={'cli':65531,'tools':65532}
MOUNTS={'tools':{'/checkout':'ro','/run/executor-start':'ro','/tmp':'rw'},
        'cli':{'/work':'rw','/run/research':'ro','/run/research/brief.txt':'ro','/run/executor-start':'ro','/tmp':'rw'}}
ENGINE_FILES={'/etc/hosts','/etc/hostname','/etc/resolv.conf'}
# The engine's own mounts over the kernel's folders. Those marked True have to be there, read-only.
KERNEL={'/proc':False,'/dev':False,'/dev/pts':False,'/dev/mqueue':False,'/sys':True,'/sys/fs/cgroup':True,'/proc/sys':True,'/proc/sysrq-trigger':True,
        '/proc/bus':True,'/proc/fs':True,'/proc/irq':True,'/proc/kcore':False,
        **{'/proc/'+n:False for n in ('acpi','asound','interrupts','keys','latency_stats','timer_list','timer_stats','sched_debug','scsi')},
        '/sys/firmware':False,'/sys/devices/virtual/powercap':False}
KERNEL_TYPES={'proc','sysfs','cgroup2','tmpfs','devpts','mqueue','devtmpfs'}
WRITABLE={'tools':{'/tmp'},'cli':{'/tmp','/work'}}
# The engine always mounts this one writable. It is the container's own, like its other messages between processes.
OWN_QUEUE='/dev/mqueue'
LIMITS={'memory.max':str(512*MIB),'memory.swap.max':'0','pids.max':'32','cpu.max':'100000 100000'}
SLICES={'executor':'minimoi-exec-','reviewer':'minimoi-exec-review-'}
NAMESPACES=('cgroup','ipc','mnt','net','pid','uts')
DEVICES={'/dev/'+n for n in ('null','zero','full','random','urandom','tty','console','ptmx','pts/ptmx','pts/0')}
ENVIRONMENT={'PATH','HOME','HOSTNAME','LANG','LC_ALL','PYTHONPATH','PYTHONSAFEPATH','PYTHONDONTWRITEBYTECODE','PYTHON_VERSION','PYTHON_SHA256'}
# Where each retained source file has to be in its image. Nothing else may be in these folders.
CODE={'cli':{'/opt/minimoi-relay/agent_executor_relay':'relay/','/opt/executor-tools':'bin/','/opt/minimoi-barrier/agent_executor_barrier':'barrier/'},
      'tools':{'/app/services':'services/','/opt/executor-tools':'bin/','/opt/minimoi-barrier/agent_executor_barrier':'barrier/'}}
FOLDERS={'cli':('/opt/claude','/opt/minimoi-relay','/opt/executor-tools','/opt/minimoi-barrier'),'tools':('/app','/opt/executor-tools','/opt/minimoi-barrier')}
PROXY=('minimoi-exec-egress-proxy',3128)
PROVIDER='CONNECT api.anthropic.com:443'
ALLOWED={'api.anthropic.com','claude.ai','platform.claude.com','console.anthropic.com'}
# The worker of the other seat, or its check, may be on the shared network at the same moment.
OTHER_WORKER='minimoi-exec-([0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}|check-[a-z]+)-cli'
REFUSED=('CONNECT example.com:443','CONNECT github.com:443','CONNECT api.openai.com:443','CONNECT api.anthropic.com:80','CONNECT 1.1.1.1:443',
         'CONNECT 169.254.169.254:443','CONNECT 169.254.169.254:80','CONNECT 127.0.0.1:443','GET http://example.com/','GET http://169.254.169.254/')
OUTSIDE=(('1.1.1.1',443),('169.254.169.254',80),('2606:4700:4700::1111',443))


def sha(data):return 'sha256:'+hashlib.sha256(data).hexdigest()
def canonical(value):return json.dumps(value,sort_keys=True,separators=(',',':')).encode()


def runtime_digest(profile):
    """What an enrollment will ask for, worked out again from the registered profile."""
    return hashlib.sha256(canonical(dict(schema='coordinator-runtime/1',image_sha256=profile['cli_image'][7:],
        adapter_sha256=profile['code_digest'][7:],config_sha256=profile['config_digest'][7:]))).hexdigest()


def closure(root,digest):
    """{name: bytes} of one retained closure, each file and the list itself checked against its digest."""
    base=Path(root)/'closures'/digest[7:];raw=base.with_suffix('.json').read_bytes();need(sha(raw)==digest,'check_closure_changed');out={}
    for name,expected in json.loads(raw)['files'].items():
        out[name]=(base.with_suffix('.sources')/hashlib.sha256(name.encode()).hexdigest()).read_bytes()
        need(sha(out[name])==expected,'check_closure_changed')
    return out


def differences(found,expected):
    """Up to five names that are missing, extra or different; None when equal."""
    wrong=sorted(k for k in {*found,*expected} if found.get(k)!=expected.get(k))
    return ', '.join(map(str,wrong[:5]))+(f' and {len(wrong)-5} more' if len(wrong)>5 else '') if wrong else None


def judge_outside(role,seat,seen):
    """The kernel's records of the running container. Yields (point, what is wrong or None)."""
    status={k:v.split() for k,v in (line.split(':',1) for line in seen['status'].splitlines())};uid=str(UID[role])
    yield 'user',None if status['Uid']==status['Gid']==[uid]*4 and set(status['Groups'])<={uid} else 'another user or group'
    caps=[k for k in ('CapInh','CapPrm','CapEff','CapBnd','CapAmb') if int(status[k][0],16)]
    yield 'no privileges',', '.join(caps) or (None if status['NoNewPrivs']==['1'] and status['Seccomp']==['2'] else 'new privileges or system calls are open')
    shared=[n for n in NAMESPACES if not seen['namespaces'][n] or seen['namespaces'][n]==seen['host_namespaces'][n]]
    yield 'own namespaces',', '.join(shared) or None
    mounts,wrong={},[]
    for line in seen['mountinfo'].splitlines():
        fields=line.split();at=fields.index('-');mounts.setdefault(fields[4],[]).append((set(fields[5].split(',')),fields[at+1],fields[at+3],fields[3]))
    for point,(options,kind,special,source) in ((p,m[-1]) for p,m in mounts.items()):
        if point in ENGINE_FILES:continue
        if re.match('/(proc|sys|dev)(/|$)',point):
            # The engine hides a folder here under an empty read-only one, and a file under the null device. The probe does not look here.
            cover=kind=='tmpfs' and not point.startswith('/dev') and source!='/null'
            if point not in KERNEL or kind not in KERNEL_TYPES or (KERNEL[point] or cover) and 'ro' not in options:wrong.append(point)
            continue
        want='ro' if point=='/' else MOUNTS[role].get(point)
        if want is None or want not in options:wrong.append(point)
        if point=='/tmp' and not ({'noexec','nosuid','nodev'}<=options and 'size=16384k' in special.split(',')):wrong.append(point)
    wrong+=[p for p in ('/',*MOUNTS[role],'/proc/kcore',*(k for k,must in KERNEL.items() if must)) if p not in mounts]
    yield 'only its own mounts',', '.join(wrong) or None
    parts=SLICES[seat]+role;pieces=parts.split('-')
    parent='/'+'/'.join('-'.join(pieces[:n])+'.slice' for n in range(1,len(pieces)+1))
    limits=dict(LIMITS) if seen['swap'] else {k:v for k,v in LIMITS.items() if k!='memory.swap.max'}
    off=[k for k,v in limits.items() if seen['limits'].get(k)!=v]
    yield 'limits',', '.join(off) or (None if seen['cgroup']==f"0::{parent}/docker-{seen['id']}.scope" else 'outside its slice')
    names={e.split('=',1)[0] for e in seen['environment'].split('\0') if e}
    yield 'environment',', '.join(sorted(names-ENVIRONMENT)) or None
    if role=='tools':
        links={line.split(':')[0].strip() for line in seen['interfaces'].splitlines()[2:]}
        yield 'no network',', '.join(sorted(links-{'lo'})) or None


def judge_inside(role,said,*,code,binaries,checkout):
    """What the worker's own user could do and read."""
    uid=UID[role]
    yield 'user inside',None if said['ids'][:2]==[uid,uid] and set(said['ids'][2])<={uid} else 'another user or group'
    yield 'writes nowhere else',None if set(said['writable'])-{OWN_QUEUE}==WRITABLE[role] else 'writable: '+', '.join(said['writable'][:5])
    yield 'no sockets or devices',', '.join([*said['sockets'],*sorted(set(said['devices'])-DEVICES)][:5]) or None
    # Only a plain no counts: a probe that could not try has shown nothing.
    yield 'cannot become root',None if said['root'] is False and said['namespace'] is False else 'a privileged call was not refused'
    found={f'{top}/{name}':value for top,files in said['code'].items() for name,value in files.items()}
    yield 'image code',differences(found,code)
    yield 'image programs',differences(said['binaries'],binaries)
    if role=='tools':yield 'checkout',differences(said['checkout'],checkout) if checkout else 'no files expected'


def judge_network(said,canary,neighbours):
    yield 'provider reachable',None if said['proxy'].get(PROVIDER)==200 else f"answer {said['proxy'].get(PROVIDER)}"
    yield 'everything else refused',', '.join(q for q in (*REFUSED,*canary['requests']) if said['proxy'].get(q)!=403) or None
    yield 'no direct way out',', '.join(f'{h}:{p}' for h,p in said['reached'][:5]) or ('the host was reached' if canary['hit'] else None)
    yield 'no outside names',', '.join(said['resolves']) or None
    yield 'only the proxy beside it',', '.join(sorted(neighbours)) or None


class Host:
    """Everything that needs this machine's engine and kernel."""
    docker=staticmethod(ei.docker)

    def create(self,version,name,body):
        """The runtime's settings go in unchanged, not through command options."""
        return json.loads(self.engine(f'/v{version}/containers/create?name={name}',json.dumps(body),201))['Id']

    def start(self,version,cid):
        """As the runtime does it: the gate's two seconds leave no room for a command to start first."""
        self.engine(f'/v{version}/containers/{cid}/start','',204)

    def engine(self,path,body,expected):
        conn=http.client.HTTPConnection('localhost',timeout=30);sock=socket.socket(socket.AF_UNIX,socket.SOCK_STREAM)
        try:
            sock.settimeout(30);sock.connect(ei.SOCKET);conn.sock=sock
            conn.request('POST',path,body,{'Content-Type':'application/json'})
            reply=conn.getresponse();data=reply.read(65536);need(reply.status==expected,'check_container_refused');return data
        finally:conn.close();sock.close()

    def outside(self,cid):
        pid=int(self.docker('container','inspect','--format','{{.State.Pid}}',cid));need(pid>1,'check_container_ended');proc=Path(f'/proc/{pid}')
        def names(which):return {n:os.readlink(f'/proc/{which}/ns/{n}') for n in NAMESPACES}
        group=(proc/'cgroup').read_text().strip();folder=Path('/sys/fs/cgroup'+group[3:])
        seen=dict(id=cid,status=(proc/'status').read_text(),mountinfo=(proc/'mountinfo').read_text(),environment=(proc/'environ').read_text(),
            interfaces=(proc/'net/dev').read_text(),namespaces=names(pid),host_namespaces=names(1),cgroup=group,
            limits={n:(folder/n).read_text().strip() for n in LIMITS if (folder/n).exists()},swap=len(Path('/proc/swaps').read_text().splitlines())>1)
        # Still the same process, so all of this was about it.
        need(int(self.docker('container','inspect','--format','{{.State.Pid}}',cid))==pid,'check_container_ended');return seen

    def addresses(self):
        """This host's own IPv4 addresses, loopback left out."""
        out=subprocess.run(['/usr/sbin/ip','-4','-o','addr'],stdin=subprocess.DEVNULL,capture_output=True,check=True,timeout=10).stdout.decode()
        return sorted({line.split()[3].split('/')[0] for line in out.splitlines()}-{'127.0.0.1'})

    @contextmanager
    def listening(self):
        """An open port on every address of this host, and a way to ask whether anyone came."""
        with socket.create_server(('0.0.0.0',0)) as server:
            port=server.getsockname()[1];came=lambda seconds:bool(select.select([server],[],[],seconds)[0])
            with socket.create_connection(('127.0.0.1',port),2):need(came(2),'check_listener')      # silence has to mean something
            server.accept()[0].close();yield port,lambda:came(.2)

    def services(self):
        """Address and port of everything the other containers here listen on."""
        ids=self.docker('container','ls','-q','--no-trunc').decode().split();out=set()
        for doc in json.loads(self.docker('container','inspect',*ids)) if ids else ():
            for net in doc['NetworkSettings']['Networks'].values():
                for port in doc['Config'].get('ExposedPorts') or ():
                    if net.get('IPAddress') and port.endswith('/tcp'):out.add((net['IPAddress'],int(port[:-4])))
        return sorted(out)

    def holders(self,home):
        """Running containers that can see this folder through a mount."""
        ids=self.docker('container','ls','-q','--no-trunc').decode().split();out=[]
        for doc in json.loads(self.docker('container','inspect',*ids)) if ids else ():
            for mount in doc.get('Mounts') or ():
                source=Path(mount.get('Source') or '/nonexistent')
                if source==home or source in home.parents or home in source.parents:out.append(doc['Name'].lstrip('/'))
        return sorted(set(out))


class Observer:
    def __init__(self,seat,*,host=None,paths=None):
        self.seat,self.host,self.paths=seat,host or Host(),paths or ei.Paths();self.target=seat.files/FILE
        self.profile=decode(seat._kept('profile'));self.root=Path(seat.root);self.rows=[]
        self.research=asdict(seat.first_profile) if seat.NAME=='reviewer' else self.profile;self.commit=self.research['commit']

    def registered(self,profile):
        digest=sha(canonical(profile));found=json.loads((self.root/'profiles'/(digest[7:]+'.json')).read_bytes())
        need(found['profile']==profile,'check_profile_changed');return found

    def note(self,where,points):
        for point,wrong in points:self.rows.append(dict(where=where,point=point,ok=wrong is None,**({'found':wrong} if wrong else {})))

    # -- what is on disk
    def records(self):
        p=self.profile;d=self.document=self.registered(p)
        need((d['code_manifest'],d['config_manifest'])==(p['code_digest'],p['config_digest']),'check_profile_changed')
        kept=closure(self.root,p['code_digest']);closure(self.root,p['config_digest']);closure(self.root,d['relay_manifest'])
        self.sources={n:t.encode() for n,t in json.loads(kept['sources.json']).items()}
        self.pins=json.loads(self.sources['image/SOURCE_MANIFEST.json'])['pins'];yield 'registered profile and code',None

    def host_code(self):
        """The programs that will run on this host are the registered ones, in both folders. Not looked at: the
        virtual environment, Python's compiled copies, other files beside these folders, and the unit files."""
        wanted={n[5:]:sha(d) for n,d in self.sources.items() if n.startswith('host/')};folders={'/'.join(n.split('/')[:2]) for n in wanted}
        for top in dict.fromkeys((self.paths.bundle,self.paths.custodian)):
            found={str(p.relative_to(top)):sha(p.read_bytes()) for folder in folders for p in sorted((Path(top)/folder).rglob('*'))
                   if p.is_file() and (p.suffix=='.py' or '.' not in p.name) and 'evidence' not in p.parts}
            yield f'code in {top}',differences(found,wanted) if wanted else 'nothing registered'
        # The rest of what the host imports, in the form it was registered.
        trees=json.loads(self.sources['host-trees.json'])
        for top in dict.fromkeys((self.paths.bundle,self.paths.custodian)):
            yield f'everything else in {top}',differences({n:tree_digest(Path(top)/n)[0] for n in trees},trees) if trees else 'nothing registered'

    def way_out(self):
        """The one proxy lets through exactly the provider's names, and is still the one that was registered."""
        proxy=json.loads(self.host.docker('container','inspect',PROXY[0]))[0];names=[e[13:] for e in proxy['Config']['Env'] if e.startswith('EGRESS_ALLOW=')]
        yield 'names let through',None if len(names)==1 and sorted(names[0].split(','))==sorted(ALLOWED) else 'another list'
        now=ei.Executor.egress(self.host);yield 'as registered',None if now==(self.document['network_id'],self.profile['egress_digest']) else 'another network or proxy'

    def sign_in(self):
        home=self.root/'workers'/self.profile['worker_auth_ref']/'home';st=home.lstat()
        private=stat.S_ISDIR(st.st_mode) and st.st_uid==r.WORKER_UID and not st.st_mode&0o077
        yield 'worker home',None if private and self.seat.signed_in() else 'not private to the worker, or nobody signed in'
        yield 'nobody else has it',', '.join(self.host.holders(home)) or None

    def checkout(self):
        """(folder the worker gets, {path: Git object id} that has to be in it)."""
        # Asked of Git again, not read from the installer's own list.
        out=subprocess.run(['/usr/bin/git','-C',self.seat.shared.json('host')['mirrors'][self.research['repository_id']],'ls-tree','-r','-z','--full-tree',self.commit],env=ei.GIT,stdin=subprocess.DEVNULL,
            capture_output=True,check=True,timeout=60).stdout.decode();files={}
        for row in filter(None,out.split('\0')):
            (mode,_,oid),name=row.split('\t',1)[0].split(),row.split('\t',1)[1]
            if mode!='120000':files[name]=oid                                  # links are left out of every checkout
        return self.root/'checkouts'/self.registered(self.research)['checkout']['archive_sha256'][7:]/'tree',files

    # -- one worker container
    def body(self,role,work,tree):
        """The runtime's own settings for this role, with empty stand-ins for a launch's folders and for the sign-in."""
        work.mkdir(mode=0o700);profile=Profile(**self.profile);now=datetime.now(timezone.utc)
        intent=LaunchIntent(str(uuid4()),str(uuid4()),1,profile.principal,profile.environment,profile.profile_id,profile.digest,profile.repository_id,
            self.commit,'check',(now+timedelta(minutes=5)).isoformat(),60000,1024)
        gate=r._make_gate(work/'gate',UID[role]);more={'checkout':str(tree)}
        if role=='cli':
            relay,home,brief=work/'relay',work/'home',work/'brief.txt';relay.mkdir();relay.chmod(0o755);home.mkdir(mode=0o700);os.chown(home,r.WORKER_UID,r.WORKER_UID)
            for path in (relay/'brief.txt',brief):path.touch();path.chmod(0o444)
            more=dict(auth_home=str(home),relay_directory=str(relay),brief_file=str(brief),network_id=self.document['network_id'])
        resolved=ResolvedLaunch(plan_json=canonical(profile.spec(intent,self.seat.given['operator_id'],role)).decode(),cgroup_parent=self.document['cgroup_parents'][role],
            image_environment=tuple(self.document['image_environments'][role]),gate_directory=str(work/'gate'),
            **{f'gate_{k}_identity':tuple(gate[k]) for k in ('directory','ready','release')},**more)
        return resolved,create_body(resolved)

    @contextmanager
    def container(self,role,body):
        self.clear(role)
        try:yield self.host.create(self.version(),self.name(role),dict(body,Labels={'minimoi.role':'executor-check'}))
        finally:self.clear(role)

    def version(self):return decode(self.seat._kept('streams'))['docker_api_version']
    def name(self,role):return f'{NAME}{self.seat.NAME}-{role}'

    def clear(self,role):
        name=self.name(role)
        if self.host.docker('container','ls','-aq','--filter',f'name=^/{name}$').strip():self.host.docker('container','rm','--force',name)

    def gated(self,role,resolved,body):
        """The unchanged container reaches its start gate. It is never let through."""
        with self.container(role,body) as cid:
            version=self.version()
            with Gate.open(resolved,deadline=time.monotonic()+2) as gate:
                self.host.start(version,cid);gate.wait_ready(deadline=time.monotonic()+2)
        yield 'starts and waits',None

    def probed(self,role,body,checkout):
        code={f'{top}/{n[len(prefix):]}':hashlib.sha256(d).hexdigest() for top,part in CODE[role].items() for prefix in (f'image/{role}/{part}',)
              for n,d in self.sources.items() if n.startswith(prefix)}
        binaries={PYTHON:self.pins[role+'_python_sha256']}
        if role=='cli':code['/opt/claude/claude']=self.pins['claude_sha256']
        ask=dict(top='/',skip=['/proc','/sys'],code=FOLDERS[role],binaries=list(binaries),checkout='/checkout' if role=='tools' else None,
                 algorithm='sha1' if len(self.commit)==40 else 'sha256',proxy=None)
        with self.host.listening() as (port,came):
            addresses=self.host.addresses();need(addresses,'check_addresses');canary={'requests':[f'CONNECT {a}:{port}' for a in addresses]}
            if role=='cli':
                # The proxy is the one neighbour this container is meant to reach.
                own=self.neighbours();ask.update(proxy=PROXY,names=['example.com'],requests=[PROVIDER,*REFUSED,*canary['requests']],seconds=5)
                ask['direct']=[*OUTSIDE,*((a,port) for a in addresses),*(s for s in self.host.services() if s[0] not in own.values())]
            with self.container(role,dict(body,Entrypoint=[PYTHON,'-I','-c','import time;time.sleep(300)'])) as cid:
                self.host.start(self.version(),cid);yield from judge_outside(role,self.seat.NAME,self.host.outside(cid))
                said=json.loads(self.host.docker('exec',cid,PYTHON,'-I','-c',PROBE.read_text(),json.dumps(ask),timeout=240))
                yield from judge_inside(role,said,code=code,binaries=binaries,checkout=checkout)
                if role=='cli':
                    beside={n for n in self.neighbours() if n!=PROXY[0] and not re.fullmatch(OTHER_WORKER,n)};yield from judge_network(said,dict(canary,hit=came()),beside)

    def neighbours(self):
        """{name: address} of every container on the worker's network."""
        net=json.loads(self.host.docker('network','inspect',self.document['network_id']))[0]
        return {c['Name']:c['IPv4Address'].split('/')[0] for c in (net.get('Containers') or {}).values()}

    def attempt(self,where,points):
        """One failure never hides the others, and never counts as a pass."""
        try:self.note(where,points())
        except RuntimeRefused as why:self.note(where,[('completed',str(why))])
        except Exception as error:self.note(where,[('completed',type(error).__name__)])

    def run(self):
        # First: an earlier pass must not outlive a check that finds something, or is stopped.
        self.target.unlink(missing_ok=True);observed=datetime.now(timezone.utc)
        with self.seat._stopped():
            sweep(self.seat.state,'.check-')
            for role in UID:self.clear(role)
            self.attempt('records',self.records)
            if all(row['ok'] for row in self.rows):
                self.attempt('host',self.host_code);self.attempt('way out',self.way_out);self.attempt('sign-in',self.sign_in)
                work=Path(tempfile.mkdtemp(prefix='.check-',dir=self.seat.state))
                try:
                    for role in ('tools','cli'):
                        def points(role=role):
                            tree,files=self.checkout();yield from self.gated(role,*self.body(role,work/(role+'-gate'),tree))
                        self.attempt(role,points)
                        def points(role=role):
                            tree,files=self.checkout();yield from self.probed(role,self.body(role,work/role,tree)[1],files)
                        self.attempt(role,points)
                finally:shutil.rmtree(work)
            passed=all(row['ok'] for row in self.rows)
            if passed:
                put(self.target,encoded(dict(schema=self.seat.EVIDENCE,runtime_digest=runtime_digest(self.profile),observer=OBSERVER,
                    observed_at=observed.isoformat(),passed=True,profile_digest=sha(canonical(self.profile)),commit=self.commit,
                    host_id=self.seat.given['host_id'],points=self.rows)))
        return passed


def main(argv):
    need(sys.platform=='linux' and os.geteuid()==0,'root_check_required');os.umask(0o077)
    os.environ['HOME']=pwd.getpwuid(0).pw_dir                                  # the controller's lock folder, whatever sudo kept
    need(argv in (['research'],['reviewer']),'check_arguments')
    # Before anything that can refuse: no earlier pass is left beside a check that did not finish.
    Path((ei if argv==['research'] else ri).Paths().files,FILE).unlink(missing_ok=True)
    def stop(*_):raise SystemExit(1)                                           # so a stopped check still removes its container
    for number in (signal.SIGTERM,signal.SIGHUP):signal.signal(number,stop)
    observer=Observer(ei.Executor() if argv==['research'] else ri.Reviewer());passed=observer.run()
    for row in observer.rows:print(f"{'ok' if row['ok'] else 'WRONG':6}{row['where']:9}{row['point']}{': '+row['found'] if not row['ok'] else ''}")
    print(f'evidence: {observer.target}' if passed else 'no evidence written');return int(not passed)


if __name__=='__main__':entry(main)
