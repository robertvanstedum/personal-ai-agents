"""Prepare/verify explicitly selected retained inputs. Never download or install.

A verified bundle proves byte retention only. Native runtime closure, licenses,
platform compatibility and an OS-isolated rebuild remain separate blocked gates.
"""
import argparse
import hashlib
import json
from pathlib import Path
import shutil

SCHEMA = 'minimoi.retained-bootstrap-inputs.v1'
ROLES = {'source', 'wheel', 'python-runtime', 'postgres-runtime', 'license'}
MAX_BYTES = 64 * 1024 * 1024


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def prepare(spec_path, destination):
    spec_path, destination = Path(spec_path), Path(destination)
    spec = json.loads(spec_path.read_text())
    if set(spec) != {'platform', 'inputs'} or not isinstance(spec['platform'], str) or not spec['platform']:
        raise ValueError('explicit target platform required')
    if not isinstance(spec['inputs'], list) or not spec['inputs']:
        raise ValueError('explicit retained inputs required')
    checked, total = [], 0
    for entry in spec['inputs']:
        if set(entry) != {'path', 'role', 'sha256'} or entry['role'] not in ROLES:
            raise ValueError('invalid retained input')
        path = Path(entry['path'])
        if not path.is_absolute() or path.is_symlink() or path.resolve() != path or not path.is_file():
            raise ValueError('canonical regular retained input required')
        total += path.stat().st_size
        if total > MAX_BYTES:
            raise ValueError('bounded preparation budget exceeded')
        if digest(path) != entry['sha256']:
            raise ValueError('input digest mismatch')
        if entry['role'] == 'wheel' and path.suffix != '.whl':
            raise ValueError('wheel must be a retained .whl file')
        checked.append((path, entry))
    destination.mkdir(mode=0o700, parents=True, exist_ok=False)
    try:
        records = []
        for index, (path, entry) in enumerate(checked):
            # Preserve wheel basename for a future offline installer; index dirs
            # prevent collisions without trusting a supplied destination path.
            relative = f'inputs/{index}/{path.name}'
            target = destination/relative
            target.parent.mkdir(parents=True)
            shutil.copyfile(path, target)
            if digest(target) != entry['sha256']:
                raise ValueError('input changed during capture')
            records.append(dict(path=relative, role=entry['role'],sha256=digest(target),bytes=target.stat().st_size))
        roles = {r['role'] for r in records}
        manifest = dict(schema=SCHEMA, platform=spec['platform'], inputs=records,
            bytes=total, retention='PASS', rebuild='BLOCKED',
            missing_roles=sorted(ROLES-roles),
            remaining_gates=['transitive dependency closure','native ABI and shared-library closure',
                'license and notice review','independent OS network-denied clean bootstrap',
                'source containment and separately retained installation epoch/keys'])
        (destination/'manifest.json').write_text(json.dumps(manifest,indent=2)+'\n')
        verify(destination)
        return manifest
    except BaseException:
        shutil.rmtree(destination)
        raise


def verify(bundle):
    bundle = Path(bundle)
    manifest = json.loads((bundle/'manifest.json').read_text())
    if manifest.get('schema') != SCHEMA or manifest.get('rebuild') != 'BLOCKED':
        raise ValueError('invalid or overclaimed retained manifest')
    if (not isinstance(manifest.get('platform'),str) or not manifest['platform']
            or manifest.get('retention')!='PASS' or not isinstance(manifest.get('inputs'),list)
            or not manifest['inputs']):
        raise ValueError('invalid retained inventory')
    if manifest.get('missing_roles') != sorted(ROLES-{item['role'] for item in manifest['inputs']}):
        raise ValueError('incorrect missing roles')
    expected = {'manifest.json'}
    total = 0
    for item in manifest['inputs']:
        relative = Path(item['path'])
        if relative.is_absolute() or '..' in relative.parts or len(relative.parts)!=3 or relative.parts[0]!='inputs':
            raise ValueError('unsafe retained path')
        if item['path'] in expected or item['role'] not in ROLES:
            raise ValueError('duplicate or invalid input')
        expected.add(item['path'])
        path = bundle/relative
        if any(p.is_symlink() for p in (path,path.parent,bundle/'inputs')) or not path.is_file():
            raise ValueError('nonregular retained input')
        total += path.stat().st_size
        if total > MAX_BYTES or path.stat().st_size != item['bytes'] or digest(path)!=item['sha256']:
            raise ValueError('retained input digest/size mismatch')
    actual = set()
    for path in bundle.rglob('*'):
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise ValueError('nonregular bundle entry')
        if path.is_file():
            actual.add(path.relative_to(bundle).as_posix())
    if actual != expected or total != manifest['bytes']:
        raise ValueError('bundle inventory mismatch')
    return manifest


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest='command',required=True)
    prep=sub.add_parser('prepare');prep.add_argument('spec');prep.add_argument('destination')
    check=sub.add_parser('verify');check.add_argument('bundle')
    args=parser.parse_args()
    result=prepare(args.spec,args.destination) if args.command=='prepare' else verify(args.bundle)
    print(json.dumps(result,indent=2))


if __name__=='__main__':
    main()
