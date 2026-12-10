"""Inventory actual retained inputs; never mistake installed packages for a wheelhouse."""
import hashlib
import importlib.metadata
import json
from pathlib import Path
import platform
import sys
import sysconfig


def file_record(path):
    path = Path(path)
    data = path.read_bytes()
    return {'path': str(path.resolve()), 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}


def installation_manifest(repo, binaries, sources, retained_packages=()):
    repo, binaries = Path(repo), Path(binaries)
    distributions = []
    for dist in sorted(importlib.metadata.distributions(), key=lambda d: d.metadata.get('Name','').lower()):
        record = dist.read_text('RECORD')
        distributions.append({'name': dist.metadata.get('Name'), 'version': dist.version,
            'license_expression': dist.metadata.get('License-Expression'),
            'license_metadata': dist.metadata.get('License'),
            'record_sha256': hashlib.sha256(record.encode()).hexdigest() if record else None})
    artifacts = [file_record(p) for p in retained_packages]
    return {'schema': 'minimoi.recovery.installation-inputs.v1',
        'python': {'version': sys.version, 'platform': platform.platform(), 'executable': file_record(sys.executable),
                   'stdlib': sysconfig.get_path('stdlib'), 'dependency_mode': 'existing installed runtime, not rebuilt'},
        'loaded_native_modules': {name:file_record(module.__file__) for name,module in tuple(sys.modules.items())
            if getattr(module,'__file__',None) and Path(module.__file__).suffix in ('.so','.dylib')
            and Path(module.__file__).is_file()},
        'postgres_tools': {n: file_record(binaries/n) for n in ('postgres','initdb','pg_ctl','createdb','pg_dump','pg_restore')},
        'sources': {n: file_record(repo/n) for n in sources}, 'installed_distributions': distributions,
        'retained_package_files': artifacts,
        'gates': {'retained_upstream_offline_rebuild': 'BLOCKED', 'complete_license_notice_audit': 'BLOCKED',
                  'native_transitive_libraries_retained': 'BLOCKED', 'roles_keys_restore': 'BLOCKED'},
        'limitations': ['Distribution RECORD digest is metadata, not verification of every installed file.',
                       'No wheels/sdists/native linked-library closure inferred from an installed venv.',
                       'License metadata is inventory only; notice/redistribution obligations need review.']}
