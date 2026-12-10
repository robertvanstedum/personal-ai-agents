"""Prepare minimal contexts from retained local artifacts only. NEVER builds/pulls.

Operator command, not a tool endpoint. Resulting contexts remain unqualified.
Base Python file identity must subsequently be proved by root image inspection.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat

RELAY=('__init__.py','relay.py','entrypoint.py','command.py')
TOOLS=('__init__.py','__main__.py','files.py','protocol.py')
BARRIER=('__init__.py','common.py','helper.py')
KEYS={'cli_base','tools_base','claude_sha256','cli_python_sha256','tools_python_sha256'}


def pins(path):
    data=json.loads(Path(path).read_text())
    if set(data)!=KEYS:raise ValueError('exact external pins required')
    for key,value in data.items():
        pattern=r'[A-Za-z0-9][A-Za-z0-9._:/-]*@sha256:[0-9a-f]{64}' if key.endswith('_base') else '[0-9a-f]{64}'
        if type(value) is not str or not re.fullmatch(pattern,value):raise ValueError('immutable external pins required')
    return data


def copy_regular(source,destination,expected=None,max_bytes=1024*1024):
    fd=os.open(source,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    try:
        before=os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_nlink!=1 or before.st_size>max_bytes:raise ValueError('retained regular artifact required')
        h=hashlib.sha256();destination.parent.mkdir(parents=True,exist_ok=True)
        with destination.open('xb') as out:
            remaining=max_bytes+1
            while remaining:
                data=os.read(fd,min(65536,remaining))
                if not data:break
                h.update(data);out.write(data);remaining-=len(data)
            if remaining==0:raise ValueError('artifact bound')
        after=os.fstat(fd)
        if (before.st_ino,before.st_size,before.st_mtime_ns,before.st_ctime_ns,before.st_nlink)!=(after.st_ino,after.st_size,after.st_mtime_ns,after.st_ctime_ns,after.st_nlink):raise ValueError('artifact changed')
        if expected and h.hexdigest()!=expected:raise ValueError('artifact digest mismatch')
        return h.hexdigest()
    finally:os.close(fd)


def assemble(repo,templates,pin_file,claude,out):
    values=pins(pin_file);out=Path(out)
    # Fresh private destination only. No overwrite, cleanup of arbitrary paths,
    # environment/secret harvesting or repository-wide copy.
    out.mkdir(mode=0o700,parents=False,exist_ok=False)
    manifest={}
    try:
        def add(source,target,expected=None,cap=1024*1024):
            manifest[target]=copy_regular(Path(source),out/target,expected,cap)
        add(claude,'cli/retained/claude',values['claude_sha256'],512*1024*1024)
        for name in RELAY:add(repo/'services/agent_executor_relay'/name,'cli/relay/'+name)
        for name in ('stdio-relay','cli-entrypoint'):add(repo/'services/agent_executor_relay'/name,'cli/bin/'+name)
        add(repo/'services/__init__.py','tools/services/__init__.py')
        for name in TOOLS:add(repo/'services/agent_executor_tools'/name,'tools/services/agent_executor_tools/'+name)
        for role in ('cli','tools'):
            for name in BARRIER:add(repo/'services/agent_executor_barrier'/name,role+'/barrier/'+name)
            add(repo/'services/agent_executor_barrier'/(role+'-gated-entrypoint'),role+'/bin/'+role+'-gated-entrypoint')
            target=role+'/Dockerfile';add(templates/('Dockerfile.'+role),target)
            fixed=(out/target).read_text().replace('ARG BASE_IMAGE\n','').replace('FROM ${BASE_IMAGE}','FROM '+values[role+'_base'])
            (out/target).write_text(fixed);manifest[target]=hashlib.sha256(fixed.encode()).hexdigest()
        result={'pins':values,'files':manifest,'built':False,'qualified':False,
            'required_python_path':'/usr/local/bin/python3','verification':'root must inspect actual retained image interpreter/library/binary closure'}
        (out/'SOURCE_MANIFEST.json').write_text(json.dumps(result,indent=2)+'\n')
        return result
    except Exception:
        # Only our just-created directory, never a caller's existing tree.
        shutil.rmtree(out);raise


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--pins',required=True);parser.add_argument('--claude',required=True)
    parser.add_argument('--output',required=True);args=parser.parse_args()
    here=Path(__file__).resolve().parent
    assemble(here.parents[1],here,Path(args.pins),Path(args.claude),Path(args.output))

if __name__=='__main__':main()
