"""Source-only build context; never invokes Docker, installs, or accesses network.

Requires operator-supplied pinned image inventory {image, files:{path:sha256}}.
All conservative local import dependencies must match reviewed source. Existing
base files outside the explicit overlay allowlist are never silently replaced.
"""
import argparse
import ast
import hashlib
import json
from pathlib import Path
import re
import shutil

ROOT=Path(__file__).resolve().parents[2]
ENTRY=('services.agent_terminal_return.startup','services.agent_terminal_return.__main__',
       'core.model_routes.runtime_proof', 'services.partnership_tasks.terminal_return',
       'minimoi_portal.guild_ui.conversations','minimoi_portal.guild_ui.stores','minimoi_portal.guild_ui.mc.turn_ledger')
OVERLAYS={'core/lead_wake/publication.py','services/partnership_tasks/terminal_return.py'}


def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()


def closure(root=ROOT):
    """Top-level AST import closure plus deferred imports on the receiver call path.

Includes schema resources explicitly. Runtime preflight/smoke complement static
analysis; this is not a claim that arbitrary dynamic imports are resolved.
"""
    found=set();pending=list(ENTRY)
    def locate(name):
        path=root/Path(*name.split('.'))
        if path.with_suffix('.py').is_file():return path.with_suffix('.py')
        if (path/'__init__.py').is_file():return path/'__init__.py'
    while pending:
        module=pending.pop();path=locate(module)
        if path is None or path in found:continue
        found.add(path)
        parts=module.split('.')
        pending.extend('.'.join(parts[:i]) for i in range(1,len(parts)))
        package=parts if path.name=='__init__.py' else parts[:-1]
        tree=ast.parse(path.read_text())
        class Imports(ast.NodeVisitor):
            def __init__(self):self.nodes=[]
            def visit_Import(self,node):self.nodes.append(node)
            def visit_ImportFrom(self,node):self.nodes.append(node)
            def visit_FunctionDef(self,node):
                if module in ('services.agent_terminal_return.startup','core.lead_wake.hosts',
                              'core.lead_wake.publication','core.lead_wake.transport',
                              'services.partnership_tasks.client'):
                    self.generic_visit(node)
            visit_AsyncFunctionDef=visit_FunctionDef
        visitor=Imports();visitor.visit(tree)
        for node in visitor.nodes:
            if isinstance(node,ast.Import):pending.extend(a.name for a in node.names)
            elif isinstance(node,ast.ImportFrom):
                prefix=package[:len(package)-node.level+1] if node.level else []
                name='.'.join(prefix+([node.module] if node.module else []))
                if name:pending.append(name)
                pending.extend('.'.join(filter(None,(name,a.name))) for a in node.names if a.name!='*')
    for folder in ('contracts/cos/v1','contracts/partnership/v1'):
        found.update((root/folder).glob('*.schema.json'))
    return sorted(p.relative_to(root).as_posix() for p in found)


def package(base,output,root=ROOT):
    image=base.get('image','')
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._:/-]*@sha256:[0-9a-f]{64}',image):
        raise ValueError('operator-provided digest-pinned base image required')
    inventory=base.get('files')
    if not isinstance(inventory,dict):raise ValueError('base source hash inventory required')
    paths=closure(root)
    paths+=['scripts/agent_terminal_return/smoke.py','scripts/agent_terminal_return/preflight.py']
    expected={p:sha(root/p) for p in sorted(set(paths))}
    overlay=[];conflicts=[]
    for p,h in expected.items():
        prior=inventory.get(p)
        allowed=p in OVERLAYS or p.startswith(('services/agent_terminal_return/','scripts/agent_terminal_return/'))
        if prior==h:continue
        if prior is not None and not allowed:conflicts.append(p)
        else:overlay.append(p)
    if conflicts:raise ValueError('base dependency differs; owner reconciliation required: '+', '.join(conflicts))
    if output.exists():raise ValueError('fresh output directory required')
    output.mkdir(parents=True)
    for p in overlay:
        dest=output/'overlay'/p;dest.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(root/p,dest)
    manifest=dict(base_image=image,files=expected,overlay={p:expected[p] for p in overlay},
                  base_inventory_sha256=hashlib.sha256(json.dumps(base,sort_keys=True).encode()).hexdigest())
    (output/'source-manifest.json').write_text(json.dumps(manifest,indent=2,sort_keys=True)+'\n')
    (output/'Dockerfile').write_text('FROM '+image+'\nWORKDIR /app\nCOPY overlay/ /app/\nCOPY source-manifest.json /app/terminal-source-manifest.json\nENV TERMINAL_RETURN_ENABLED=0 PYTHONDONTWRITEBYTECODE=1\nENTRYPOINT ["python", "-m", "scripts.agent_terminal_return.preflight", "--serve"]\n')
    return manifest


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--base-inventory',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True);args=parser.parse_args()
    result=package(json.loads(args.base_inventory.read_text()),args.output)
    print(json.dumps(dict(required=len(result['files']),overlay=len(result['overlay']),image=result['base_image'])))
