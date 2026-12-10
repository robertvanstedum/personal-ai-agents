"""Read one immutable brief, replace process with fixed CLI. No shell/child."""
import fcntl
import os
import stat
import sys
from .command import CLI_ARGV

SPOOL='/run/research/brief.txt'
MAX_BRIEF=32768
# The container's network has no route out; this proxy on it reaches only the provider (docker/agent-framework-egress).
ENV={'HOME':'/work','PATH':'/opt/claude:/usr/local/bin:/usr/bin:/bin','LANG':'C.UTF-8','LC_ALL':'C.UTF-8',
     'HTTPS_PROXY':'http://minimoi-exec-egress-proxy:3128'}


def read_brief():
    if not SPOOL.startswith('/'):raise ValueError('invalid fixed spool')
    directory=os.open('/',os.O_RDONLY|os.O_DIRECTORY)
    try:
        components=SPOOL[1:].split('/')
        if any(x in ('','..','.') for x in components):raise ValueError('invalid fixed spool')
        for component in components[:-1]:
            child=os.open(component,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=directory)
            os.close(directory);directory=child
        fd=os.open(components[-1],os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=directory)
    finally:os.close(directory)
    try:
        before=os.fstat(fd)
        if (not stat.S_ISREG(before.st_mode) or before.st_nlink!=1 or before.st_size>MAX_BRIEF
                or not os.fstatvfs(fd).f_flag & os.ST_RDONLY):raise ValueError('invalid spool')
        data=bytearray()
        while len(data)<=MAX_BRIEF:
            chunk=os.read(fd,min(4096,MAX_BRIEF+1-len(data)))
            if not chunk:break
            data.extend(chunk)
        after=os.fstat(fd)
        stamp=lambda s:(s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns,s.st_nlink)
        if len(data)>MAX_BRIEF or stamp(before)!=stamp(after):raise ValueError('changed spool')
        data.decode('utf-8')
        if b'\x00' in data:raise ValueError('invalid text')
        return bytes(data)
    finally:os.close(fd)


def sealed_stdin(data):
    # Linux-only required primitive; no writable tempfile or unbounded pipe fallback.
    fd=os.memfd_create('research-brief',os.MFD_CLOEXEC|os.MFD_ALLOW_SEALING)
    try:
        view=memoryview(data)
        while view:
            count=os.write(fd,view)
            if count<=0:raise OSError('spool write failed')
            view=view[count:]
        os.lseek(fd,0,os.SEEK_SET)
        fcntl.fcntl(fd,fcntl.F_ADD_SEALS,fcntl.F_SEAL_WRITE|fcntl.F_SEAL_GROW|fcntl.F_SEAL_SHRINK|fcntl.F_SEAL_SEAL)
        if fd==0:os.set_inheritable(0,True)
        else:os.dup2(fd,0,inheritable=True)
    finally:
        if fd!=0:os.close(fd)


def main():
    if len(sys.argv)!=1:return 2
    try:
        data=read_brief();sealed_stdin(data)
        os.execve(CLI_ARGV[0],list(CLI_ARGV),dict(ENV))
    except (OSError,ValueError,AttributeError,UnicodeError):
        print('research CLI entrypoint unavailable',file=sys.stderr);return 1
