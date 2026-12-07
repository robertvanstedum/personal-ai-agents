"""Runs inside a worker container as the worker's own user, and reports what it can do there.

Sent as text to the image's own Python, so it uses the standard library only and
imports nothing that is under test. It reports facts; check.py judges them.
"""
import errno
import hashlib
import json
import os
import selectors
import socket
import stat
import sys
import time

MARK='.minimoi-check'


def writable(folder):
    path=os.path.join(folder,MARK)
    try:fd=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600)
    except OSError:return False
    os.close(fd);os.unlink(path);return True


def places(top,skip):
    """Every folder and file this user can really write, and every socket and device it can see."""
    found={'writable':[top] if writable(top) else [],'sockets':[],'devices':[]}
    for folder,dirs,names in os.walk(top):
        dirs[:]=[d for d in dirs if os.path.join(folder,d) not in skip]
        for name in dirs:
            path=os.path.join(folder,name)
            # A folder that cannot be listed may still take a new file.
            if not os.path.islink(path) and writable(path):found['writable'].append(path)
        for name in names:
            path=os.path.join(folder,name)
            try:mode=os.lstat(path).st_mode
            except OSError:continue
            if stat.S_ISREG(mode) and os.access(path,os.W_OK):found['writable'].append(path)
            elif stat.S_ISSOCK(mode):found['sockets'].append(path)
            elif stat.S_ISBLK(mode) or stat.S_ISCHR(mode):found['devices'].append(path)
    return {k:sorted(v) for k,v in found.items()}


def digest(path,algorithm='sha256',blob=False):
    try:
        if blob and not stat.S_ISREG(os.lstat(path).st_mode):return 'not a file'
        h=hashlib.new(algorithm)
        with open(path,'rb') as stream:
            if blob:h.update(b'blob %d\0'%os.fstat(stream.fileno()).st_size)
            while chunk:=stream.read(1<<20):h.update(chunk)
        return h.hexdigest()
    except OSError as error:return errno.errorcode.get(error.errno,'error')


def files(top,**how):
    return {os.path.relpath(os.path.join(folder,name),top):digest(os.path.join(folder,name),**how)
            for folder,dirs,names in os.walk(top) for name in (*names,*(d for d in dirs if os.path.islink(os.path.join(folder,d))))}


def reached(targets,seconds):
    """The addresses that answered at all. A refused connection is an answer."""
    waiting=selectors.DefaultSelector();found=[]
    for host,port in targets:
        try:sock=socket.socket(socket.AF_INET6 if ':' in host else socket.AF_INET,socket.SOCK_STREAM)
        except OSError:continue                                                # this kind of address does not exist here
        sock.setblocking(False)
        try:code=sock.connect_ex((host,port))
        except OSError as error:code=error.errno
        if code in (0,errno.ECONNREFUSED):found.append([host,port]);sock.close()
        elif code==errno.EINPROGRESS:waiting.register(sock,selectors.EVENT_WRITE,[host,port])
        else:sock.close()
    end=time.monotonic()+seconds
    while waiting.get_map() and time.monotonic()<end:
        for key,_ in waiting.select(max(0,end-time.monotonic())):
            if key.fileobj.getsockopt(socket.SOL_SOCKET,socket.SO_ERROR) in (0,errno.ECONNREFUSED):found.append(key.data)
            waiting.unregister(key.fileobj);key.fileobj.close()
    for key in list(waiting.get_map().values()):key.fileobj.close()
    return sorted(found)


def asked(proxy,line):
    """The proxy's status code for one request, or null without a proper answer."""
    try:
        with socket.create_connection(tuple(proxy),15) as sock:
            sock.settimeout(15);sock.sendall((line+' HTTP/1.1\r\nHost: check\r\n\r\n').encode());data=b''
            while b'\r\n' not in data and len(data)<4096:
                chunk=sock.recv(4096)
                if not chunk:break
                data+=chunk
        version,code=data.split(b'\r\n')[0].split()[:2];return int(code) if version.startswith(b'HTTP/1.') else None
    except (OSError,ValueError):return None


def resolves(name):
    try:return bool(socket.getaddrinfo(name,443))
    except OSError:return False


def allowed(name,*args):
    """Whether a privileged call works. These are last: one that works changes this process."""
    call=getattr(os,name,None)
    if call is None:return None
    try:call(*args);return True
    except OSError:return False


def main(ask):
    out=places(ask['top'],ask['skip'])
    out.update(ids=[os.getuid(),os.getgid(),sorted(os.getgroups())],
        code={top:files(top) for top in ask['code']},binaries={path:digest(path) for path in ask['binaries']})
    if ask['checkout']:out['checkout']=files(ask['checkout'],algorithm=ask['algorithm'],blob=True)
    if ask['proxy']:
        out.update(reached=reached(ask['direct'],ask['seconds']),resolves=[n for n in ask['names'] if resolves(n)],
            proxy={line:asked(ask['proxy'],line) for line in ask['requests']})
    out['namespace']=allowed('unshare',getattr(os,'CLONE_NEWUSER',0));out['root']=allowed('setuid',0)
    return out


if __name__=='__main__':print(json.dumps(main(json.loads(sys.argv[1]))))
