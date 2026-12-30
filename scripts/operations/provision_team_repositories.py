#!/usr/bin/env python3
"""Operator-only private repository checkouts/config. Does not activate services.

Run on the selected host with its existing seat binding file. Token comes from SSM
and is written only to a 0600 writer-only secret file, never logged or passed in argv.
Review the five destination roles below before activation. No public-repo writes.
"""
from __future__ import annotations
import argparse
import base64
import json
import os
from pathlib import Path
import subprocess
import tempfile

REPOS = (
    ('platform','personal-ai-agents',False,'build','Platform source and documentation; code changes require the reviewed public build path.'),
    ('planning','minimoi-planning',True,'planning','Formal INIT records and specifications. Use Planning Studio tools for writes.'),
    ('private','mini-moi-private',True,'documents','Private memory, intent and working documents shared by the core team.'),
    ('studio','minimoi-planning-studio',True,'documents','Exploratory ideas, research and evidence. Saving does not create an official INIT.'),
    ('lab','mini-moi-prototype-lab',True,'build','Private product and integration prototypes. Read here; no native lab build/write route is installed by this connection.'),
)


def run(cmd, *, env=None, timeout=180):
    p=subprocess.run(cmd,capture_output=True,env=env,timeout=timeout)
    if p.returncode:raise RuntimeError('repository_provision_command_failed')
    return p.stdout


def atomic(path, data):
    path=Path(path)
    with tempfile.NamedTemporaryFile(dir=path.parent,delete=False) as f:
        os.chmod(f.name,0o600);f.write(data);f.flush();os.fsync(f.fileno());temp=f.name
    os.replace(temp,path)


def provision(args):
    if args.environment not in ('dev','prod'):raise ValueError('invalid environment')
    bindings=json.loads(Path(args.bindings).read_text())
    leads=[b for b in bindings if b.get('seat') in ('cos','mc') and b.get('origin')=='agent' and b.get('environment')==args.environment and not b.get('revoked_at')]
    principals={b['principal'] for b in leads}
    if len(principals)!=1 or {b['seat'] for b in leads}!={'cos','mc'}:raise ValueError('owner_binding_ambiguous')
    principal=next(iter(principals))
    root=Path(args.root).resolve();secret=Path(args.secrets).resolve()
    # Re-running never replaces a secret/config silently. Operator reviews and resumes explicitly.
    if secret.exists():raise ValueError('secret_directory_already_exists')
    token=run(['aws','ssm','get-parameter','--region','us-east-1','--name',args.token_parameter,'--with-decryption','--query','Parameter.Value','--output','text']).decode().strip()
    if not token or any(c.isspace() for c in token):raise ValueError('credential_unavailable')
    env={k:v for k,v in os.environ.items() if not k.startswith('GIT_')}
    env.update(GIT_TERMINAL_PROMPT='0',GIT_ASKPASS='/bin/false',GIT_CONFIG_COUNT='1',GIT_CONFIG_KEY_0='http.https://github.com/.extraheader',GIT_CONFIG_VALUE_0='AUTHORIZATION: basic '+base64.b64encode(('x-access-token:'+token).encode()).decode())
    root.mkdir(parents=True,exist_ok=True,mode=0o700)
    configs=[]
    for alias,name,private,mode,purpose in REPOS:
        local=root/alias;remote='https://github.com/robertvanstedum/'+name+'.git'
        # Every commit, no file contents: the writer finds its receipts by reading the whole history, and Git brings a file
        # when it is read. A copy cut with --depth later met commits whose parents it did not hold (issue 1061).
        if not local.exists():run(['git','clone','--quiet','--filter=blob:none','--no-checkout','--branch','main',remote,str(local)],env=env,timeout=1800)
        else:
            if run(['git','-C',str(local),'remote','get-url','origin'],env=env).decode().strip()!=remote:raise ValueError('checkout_destination_mismatch')
        configs.append({'alias':alias,'repository':'robertvanstedum/'+name,'purpose':purpose,'private':private,'write_mode':mode,
                        'checkout':'/data/team-repositories/'+alias,'branch':'main','token_file':'/run/secrets/planning-writer/team-token'})
    secret.mkdir(parents=True,mode=0o700)
    atomic(secret/'team-token',token.encode())
    doc={'principal':principal,'environment':args.environment,'repositories':configs}
    atomic(secret/'repositories.json',(json.dumps(doc,indent=2)+'\n').encode())
    planning=next(c for c in configs if c['alias']=='planning')
    spec={k:planning[k] for k in ('repository','checkout','branch','token_file')}|{'principal':principal,'environment':args.environment}
    atomic(secret/'config.json',(json.dumps(spec,indent=2)+'\n').encode())
    print(json.dumps({'status':'provisioned_not_activated','repositories':len(configs),'environment':args.environment}))


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--environment',required=True,choices=['dev','prod'])
    for option in ('root','secrets','bindings','token-parameter'):p.add_argument('--'+option,required=True)
    a=p.parse_args()
    try:provision(a)
    except Exception:
        print(json.dumps({'status':'failed','code':'provisioning_incomplete_no_services_changed'}));raise SystemExit(1)
