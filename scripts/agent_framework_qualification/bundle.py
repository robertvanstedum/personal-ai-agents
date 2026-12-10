"""Prepare/verify a small offline bundle. No Docker, AWS, installs or downloads."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import tarfile

FILES = ('bundle.py', 'probe.py', 'qualify.py')
HEX = re.compile(r'[0-9a-f]{64}')


def sha(data):
    return hashlib.sha256(data).hexdigest()


def validate_manifest(manifest, files):
    if manifest.get('schema') != 'minimoi.isolation.bundle.v1' or not HEX.fullmatch(manifest.get('candidate_sha256', '')):
        raise ValueError('invalid bundle identity')
    if set(manifest.get('files', {})) != set(FILES) or set(files) != set(FILES):
        raise ValueError('unexpected bundle paths')
    if any(sha(files[name]) != manifest['files'][name] for name in FILES):
        raise ValueError('bundle digest mismatch')


def verify_directory(root):
    root = Path(root)
    if any((root / name).is_symlink() for name in (*FILES, 'manifest.json')):
        raise ValueError('symlinks prohibited')
    manifest = json.loads((root / 'manifest.json').read_text())
    validate_manifest(manifest, {name: (root / name).read_bytes() for name in FILES})
    return manifest


def prepare(output, candidate_sha256):
    if not HEX.fullmatch(candidate_sha256):
        raise ValueError('candidate SHA256 required')
    root = Path(__file__).resolve().parent
    files = {name: (root / name).read_bytes() for name in FILES}
    manifest = {'schema': 'minimoi.isolation.bundle.v1', 'candidate_sha256': candidate_sha256,
                'files': {name: sha(data) for name, data in files.items()},
                'linux_qualification': 'NOT RUN', 'requires': 'Linux local Docker; reviewed local Python image digest; no pulls'}
    files['manifest.json'] = (json.dumps(manifest, sort_keys=True, indent=2) + '\n').encode()
    # Exclusive destination; deterministic archive bytes, no symlinks, bounded size.
    with Path(output).open('xb') as stream, tarfile.open(fileobj=stream, mode='w') as archive:
        for name, data in sorted(files.items()):
            item = tarfile.TarInfo(name)
            item.size, item.mode, item.mtime = len(data), 0o644, 0
            archive.addfile(item, io.BytesIO(data))
    return manifest


def verify_archive(path, destination=None):
    files = {}
    with tarfile.open(path, mode='r:') as archive:
        members = archive.getmembers()
        if len(members) != 4:
            raise ValueError('unexpected member count')
        for member in members:
            if member.name not in (*FILES, 'manifest.json') or not member.isfile() or member.size > 250000 or member.name in files:
                raise ValueError('unsafe bundle member')
            files[member.name] = archive.extractfile(member).read()
    manifest = json.loads(files.pop('manifest.json'))
    validate_manifest(manifest, files)
    if destination is not None:
        target = Path(destination)
        target.mkdir(mode=0o700, exist_ok=False)
        for name, data in files.items():
            (target / name).write_bytes(data)
        (target / 'manifest.json').write_text(json.dumps(manifest, sort_keys=True, indent=2) + '\n')
    return manifest


def verify_result(path, manifest, expected_image):
    # Checks consistency/binding, not origin. Operator must first authenticate
    # the archive digest via the reviewed handoff and retain host run custody.
    import qualify as q
    report = json.loads(Path(path).read_text())
    if (report.get('schema') != 'minimoi.isolation.evidence.v1'
            or report.get('candidate_sha256') != manifest['candidate_sha256']
            or report.get('code_sha256') != manifest['files']
            or report.get('bundle_sha256') != q.digest(manifest)
            or report.get('image_id') != expected_image or not q.IMAGE.fullmatch(expected_image)):
        raise ValueError('evidence identity mismatch')
    statuses = ('PASS', 'FAIL', 'BLOCKED', 'NOT RUN')
    checks = report.get('checks', {})
    if set(checks) != set(q.CHECKS) or any(c.get('status') not in statuses for c in checks.values()):
        raise ValueError('evidence check set invalid')
    counts = {s: sum(c['status'] == s for c in checks.values()) for s in statuses}
    if counts != report.get('counts') or report.get('overall') not in statuses:
        raise ValueError('evidence counts invalid')
    if report['overall'] == 'PASS':
        if counts['PASS'] != len(q.CHECKS) or report.get('platform') != 'Linux':
            raise ValueError('false qualification pass')
        configs = report.get('configuration', {})
        probes = report.get('probes', {})
        if set(configs) != {'executor', 'publisher'} or set(probes) != set(configs):
            raise ValueError('missing role evidence')
        if configs['executor']['id'] == configs['publisher']['id']:
            raise ValueError('duplicate container identity')
        for role in configs:
            q.validate_container(configs[role], expected_image, report['run_id'], role)
            q.validate_probe(probes[role], role)
        host_ns = report.get('host_namespaces', {})
        if set(host_ns) != {'pid', 'mnt', 'net'} or any(
                len({host_ns[key], probes['executor']['namespaces'][key], probes['publisher']['namespaces'][key]}) != 3
                for key in host_ns):
            raise ValueError('namespace separation evidence invalid')
        termination = checks['descendant_termination'].get('roles', {})
        if set(termination) != set(configs) or any(
                type(row.get('host_processes_observed')) is not int or row['host_processes_observed'] < 3
                or row.get('all_original_processes_gone') is not True for row in termination.values()):
            raise ValueError('descendant evidence incomplete')
        if checks['effective_configuration'].get('config_sha256') != q.digest(configs):
            raise ValueError('effective configuration digest mismatch')
        removals = checks['cleanup'].get('containers', [])
        if any(r.get('cid') != configs.get(r.get('role'), {}).get('id') for r in removals):
            raise ValueError('cleanup identity mismatch')
        if len(removals) != 2 or {r.get('role') for r in removals} != set(configs) or any(r.get('removed') is not True for r in removals):
            raise ValueError('cleanup evidence incomplete')
    return {'overall': report['overall'], 'counts': counts, 'identity_consistent': True,
            'origin': 'operator custody required; not a signed attestation'}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    prep = commands.add_parser('prepare')
    prep.add_argument('--output', required=True)
    prep.add_argument('--candidate-sha256', required=True)
    verify = commands.add_parser('verify')
    verify.add_argument('archive')
    verify.add_argument('--extract-to')
    receipt = commands.add_parser('verify-result')
    receipt.add_argument('result')
    receipt.add_argument('--bundle', required=True)
    receipt.add_argument('--expected-image', required=True)
    args = parser.parse_args()
    if args.command == 'verify-result':
        result = verify_result(args.result, verify_archive(args.bundle), args.expected_image)
        print(json.dumps(result, sort_keys=True, indent=2))
        return 0 if result['overall'] == 'PASS' else 2
    result = (prepare(args.output, args.candidate_sha256) if args.command == 'prepare'
              else verify_archive(args.archive, args.extract_to))
    print(json.dumps(result, sort_keys=True, indent=2))


if __name__ == '__main__':
    raise SystemExit(main())
