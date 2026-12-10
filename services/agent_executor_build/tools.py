"""Fixed model-visible operations on one isolated task tree; no arbitrary exec."""
import os
import stat
from .tree import Tree,Refused,parts,sha,need
from .tests_runner import Tests

class Tools:
    def __init__(self,tree,tests):
        need(type(tree) is Tree and type(tests) is Tests);self.tree,self.tests=tree,tests
    def call(self,name,args):
        need(type(args) is dict)
        if name=='build_read':
            need(set(args)=={'path','offset','length'} and type(args['offset']) is int and args['offset']>=0
                 and type(args['length']) is int and 1<=args['length']<=2048)
            raw=self.tree.read(args['path']);text=raw.decode('utf8');start=args['offset'];end=start+args['length']
            return {'text':text[start:end],'sha256':sha(raw),'next_offset':end if end<len(text) else None}
        if name=='build_list':
            need(set(args)=={'path'});path=args['path'];parts(path,root=True)
            fd=os.dup(self.tree.fd)
            try:
                for component in parts(path,root=True):
                    child=os.open(component,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW|os.O_CLOEXEC,dir_fd=fd)
                    os.close(fd);fd=child;need(os.fstat(fd).st_dev==self.tree.device)
                rows=[]
                with os.scandir(fd) as scan:
                    for entry in scan:
                        need(len(rows)<128,'list_bound');parts(entry.name)
                        st=entry.stat(follow_symlinks=False)
                        rows.append({'name':entry.name,'kind':'directory' if stat.S_ISDIR(st.st_mode) else 'symlink' if stat.S_ISLNK(st.st_mode) else 'file'})
                return {'entries':sorted(rows,key=lambda r:r['name'])}
            finally:os.close(fd)
        if name=='build_write':
            need(set(args)=={'path','text','expected_sha256'} and type(args['text']) is str and len(args['text'].encode())<=8192)
            return {'sha256':self.tree.edit(args['path'],args['text'].encode(),args['expected_sha256'])}
        if name=='build_replace':
            need(set(args)=={'path','old','new','expected_sha256'} and all(type(args[k]) is str and len(args[k].encode())<=8192 for k in ('old','new')) and args['old'])
            raw=self.tree.read(args['path']);old=args['old'].encode();need(raw.count(old)==1,'replacement_not_unique')
            return {'sha256':self.tree.edit(args['path'],raw.replace(old,args['new'].encode(),1),args['expected_sha256'])}
        if name=='build_delete':
            need(set(args)=={'path','expected_sha256'});self.tree.delete(args['path'],args['expected_sha256']);return {'deleted':True}
        if name=='build_mkdir':
            need(set(args)=={'path'})
            with self.tree.parent(args['path']) as (fd,name):os.mkdir(name,0o700,dir_fd=fd);os.fsync(fd)
            return {'created':True}
        if name=='build_test_start':
            need(set(args)=={'name'} and type(args['name']) is str);return self.tests.start(args['name'])
        if name=='build_test_status':
            need(set(args)=={'run','offset'});return self.tests.status(args['run'],args['offset'])
        raise Refused('unknown_build_operation')
