"""Linux root supervisor; fixed private operator configuration, no task inputs."""
import os
import signal
import stat
import sys
from .authority import Authority
from .journal import Journal
from .rpc import Server
from .service import Service
from .wire import Attach,need,directory,private_directory,decode

CONFIG='/etc/minimoi/streams.json'
REVIEWER_CONFIG='/etc/minimoi/streams-reviewer.json'
KEYS={'ownership_directory','registry_directory','evidence_directory','state_directory','docker_socket','docker_api_version'}

def configuration(path):
    parent=directory(os.path.dirname(path))
    try:
        fd=os.open(os.path.basename(path),os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=parent)
        try:
            st=os.fstat(fd);need(stat.S_ISREG(st.st_mode) and st.st_nlink==1 and st.st_uid==os.geteuid() and stat.S_IMODE(st.st_mode)==0o400 and st.st_size<=16384)
            data=os.read(fd,16385);need(len(data)==st.st_size);value=decode(data)
        finally:os.close(fd)
    finally:os.close(parent)
    need(type(value) is dict and set(value)==KEYS and all(type(v) is str and v for v in value.values()))
    paths=[value[k] for k in KEYS if k.endswith('_directory')];need(len(set(paths))==4)
    for path in paths:
        fd=private_directory(path);os.close(fd)
    return value

def compose(values):
    from services.agent_executor_operator.store import Store
    from services.agent_executor_linux.docker_api import DockerAPI
    from services.agent_executor_linux.physical import PhysicalEvidence,LinuxCgroups
    from services.agent_executor_linux.registry import FilesystemRegistry,ReadOnlyCheckoutMount
    ownership=Store(values['ownership_directory']);kernel=LinuxCgroups()
    api=DockerAPI(values['docker_socket'],version=values['docker_api_version'])
    registry=FilesystemRegistry(root=values['registry_directory'],ownership=ownership,kernel=kernel,mounts=ReadOnlyCheckoutMount())
    authority=Authority(ownership,registry,api,PhysicalEvidence(values['evidence_directory']),kernel)
    boot=kernel._boot();root=values['state_directory'];journal=Journal(root,boot)
    service=Service(authority=authority,attach=Attach(api.socket_path,api.version),journal=journal,boot=boot)
    return Server(service,os.path.join(root,'control.sock'),0)

def main():
    need(sys.platform=='linux' and os.geteuid()==0 and sys.argv[1:] in ([],['reviewer']))
    server=compose(configuration(REVIEWER_CONFIG if sys.argv[1:] else CONFIG))
    for sig in (signal.SIGTERM,signal.SIGINT):signal.signal(sig,lambda *_:server.close())
    try:server.serve()
    finally:server.drain();server.service.close()

if __name__=='__main__':main()
