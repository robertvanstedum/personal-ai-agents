"""Exact source/WSGI preflight. Does not import portal or scheduler startup."""
import argparse
import hashlib
import importlib
import importlib.util
import json
import os
from pathlib import Path
import sys


def verify(root,manifest):
    for relative,expected in manifest['files'].items():
        p=Path(relative)
        if p.is_absolute() or '..' in p.parts:raise ValueError('invalid manifest path')
        path=root/p
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest()!=expected:
            raise RuntimeError('candidate source mismatch: '+relative)
    for name in ('flask','requests','jsonschema','referencing','psycopg2','gunicorn'):
        if importlib.util.find_spec(name) is None:raise RuntimeError('required runtime dependency absent: '+name)
        importlib.import_module(name)  # Also detects incompatible compiled dependencies.
    for name in ('services.agent_terminal_return.startup','minimoi_portal.guild_ui.conversations',
                 'minimoi_portal.guild_ui.stores','minimoi_portal.guild_ui.mc.turn_ledger'):
        importlib.import_module(name)
    for module in tuple(sys.modules.values()):
        filename=getattr(module,'__file__',None)
        if not filename:continue
        try:relative=Path(filename).resolve().relative_to(root.resolve()).as_posix()
        except ValueError:continue
        if relative.startswith(('core/','domains/','services/','minimoi_portal/','utils/')) and relative.endswith('.py'):
            if relative not in manifest['files']:raise RuntimeError('unmanifested runtime dependency: '+relative)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--serve',action='store_true');args=parser.parse_args()
    root=Path(__file__).resolve().parents[2]
    verify(root,json.loads((root/'terminal-source-manifest.json').read_text()))
    if args.serve:
        # Explicit operator opt-in remains mandatory. Factory checks all configuration.
        if os.environ.get('TERMINAL_RETURN_ENABLED')!='1':raise SystemExit('terminal return disabled')
        os.chdir(root)
        os.execv(sys.executable,[sys.executable,'-m','gunicorn','--bind','0.0.0.0:8787','--workers','1',
            '--threads','4','--timeout','30','--graceful-timeout','15',
            'services.agent_terminal_return.__main__:application()'])
