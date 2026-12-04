"""Descriptor-relative bounded reads of an operator-retained immutable checkout."""
import os
import stat
import time
from contextlib import contextmanager

MAX_FILE=262144
MAX_OUTPUT=32768
MAX_ENTRIES=512
MAX_DEPTH=12


class Refused(Exception):
    pass


def parts(path, *, directory=False):
    if type(path) is not str or len(path.encode('utf-8'))>1024:
        raise Refused('invalid_path')
    if path=='' and directory:return []
    values=path.split('/')
    if (len(values)>MAX_DEPTH or any(not x or x.startswith('.') or '\\' in x
            or ':' in x or any(ord(c)<32 or ord(c)==127 for c in x) for x in values)):
        raise Refused('invalid_path')
    return values


class Checkout:
    def __init__(self,root):
        if not os.path.isabs(root):raise Refused('invalid_root')
        # The operator path must itself contain no symlink components.
        self.fd=os.open('/',os.O_RDONLY|os.O_DIRECTORY)
        try:
            for component in parts(root[1:]):
                nxt=os.open(component,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=self.fd)
                os.close(self.fd);self.fd=nxt
            self.device=os.fstat(self.fd).st_dev
            if not os.fstatvfs(self.fd).f_flag & os.ST_RDONLY:
                raise Refused('readonly_mount_required')
        except BaseException:
            self.close();raise

    def close(self):
        if self.fd is not None:os.close(self.fd);self.fd=None

    @contextmanager
    def opened(self,path,*,directory=False):
        fd=os.dup(self.fd)
        try:
            values=parts(path,directory=directory)
            for i,component in enumerate(values):
                flags=os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK
                if directory or i<len(values)-1:flags|=os.O_DIRECTORY
                if not directory and i==len(values)-1:
                    candidate=os.stat(component,dir_fd=fd,follow_symlinks=False)
                    if (not stat.S_ISREG(candidate.st_mode) or candidate.st_nlink!=1
                            or candidate.st_size>MAX_FILE or candidate.st_dev!=self.device):
                        raise Refused('unsafe_entry')
                nxt=os.open(component,flags,dir_fd=fd)
                os.close(fd);fd=nxt
                info=os.fstat(fd)
                if info.st_dev!=self.device:raise Refused('unsafe_entry')
            info=os.fstat(fd)
            if directory:
                if not stat.S_ISDIR(info.st_mode):raise Refused('unsafe_entry')
            elif not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_size>MAX_FILE:
                raise Refused('unsafe_entry')
            yield fd
        except OSError:
            raise Refused('entry_unavailable') from None
        finally:os.close(fd)

    def read(self,path):
        with self.opened(path) as fd:
            before=os.fstat(fd);chunks=[];remaining=MAX_FILE+1
            while remaining:
                data=os.read(fd,min(remaining,16384))
                if not data:break
                chunks.append(data);remaining-=len(data)
            after=os.fstat(fd)
            stamp=lambda s:(s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns,s.st_nlink)
            if remaining==0 or stamp(before)!=stamp(after) or after.st_nlink!=1:
                raise Refused('entry_changed_or_large')
            try:text=b''.join(chunks).decode('utf-8')
            except UnicodeError:raise Refused('not_utf8_text') from None
            if '\x00' in text:raise Refused('not_utf8_text')
            return text

    def entries(self,path,budget):
        with self.opened(path,directory=True) as fd:
            found=[]
            with os.scandir(fd) as scan:
                for entry in scan:
                    budget.visit()
                    try:
                        parts(entry.name)
                        info=entry.stat(follow_symlinks=False)
                        if info.st_dev!=self.device:continue
                        kind='directory' if stat.S_ISDIR(info.st_mode) else 'file'
                        if kind=='file' and (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1):continue
                        found.append((entry.name,kind))
                    except Refused as exc:
                        if str(exc)=='time_limit':raise
                        continue
                    except (OSError,UnicodeError):continue
            return sorted(found)

    def call(self,name,args):
        if type(args) is not dict:raise Refused('invalid_arguments')
        budget=Budget()
        if name=='research_list':
            if set(args)-{'path'}:raise Refused('invalid_arguments')
            path=args.get('path','');parts(path,directory=True)
            result=[{'name':n,'kind':k} for n,k in self.entries(path,budget)]
            return {'entries':result}
        if name=='research_read':
            if set(args)-{'path','offset','length'} or 'path' not in args:raise Refused('invalid_arguments')
            offset=args.get('offset',0);length=args.get('length',8192)
            if type(offset) is not int or not 0<=offset<=MAX_FILE or type(length) is not int or not 1<=length<=8192:
                raise Refused('invalid_arguments')
            text=self.read(args['path']);end=offset+length
            return {'text':text[offset:end],'next_offset':end if end<len(text) else None}
        if name=='research_search':
            if set(args)-{'path','query'} or type(args.get('query')) is not str or not 1<=len(args['query'])<=128:
                raise Refused('invalid_arguments')
            path=args.get('path','');parts(path,directory=True)
            hits=[];stack=[(path,0)];total=0;skipped=0
            while stack:
                folder,depth=stack.pop()
                for n,k in self.entries(folder,budget):
                    child=folder+'/'+n if folder else n
                    if k=='directory':
                        if depth+1>=MAX_DEPTH:raise Refused('search_depth_limit')
                        stack.append((child,depth+1));continue
                    budget.check()
                    try:text=self.read(child)
                    except Refused as exc:
                        if str(exc)=='time_limit':raise
                        skipped+=1;continue
                    total+=len(text.encode('utf-8'))
                    if total>1048576:raise Refused('search_byte_limit')
                    for line_no,line in enumerate(text.splitlines(),1):
                        budget.check()
                        if args['query'] in line:
                            hits.append({'path':child,'line':line_no,'text':line[:256]})
                            if len(hits)>=40:return {'matches':hits,'truncated':True,'skipped_files':skipped}
            return {'matches':hits,'truncated':False,'skipped_files':skipped}
        raise Refused('unknown_tool')


class Budget:
    def __init__(self):self.end=time.monotonic()+1;self.count=0
    def check(self):
        if time.monotonic()>self.end:raise Refused('time_limit')
    def visit(self):
        self.check();self.count+=1
        if self.count>MAX_ENTRIES:raise Refused('entry_limit')
