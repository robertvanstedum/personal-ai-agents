#!/usr/bin/env python3
"""Prepare a pinned local Vault runtime and candidate plists; never installs jobs or grants.
``scripts/vault/mac_install.py`` installs what this prepares (docs/runbooks/mac_vault_jobs.md).

prepare --config PROFILE --out NEW_DIRECTORY
run-job --config PROFILE --job capture|index|backup|watchdog (operator activation only)

The Vault incremental sync's Mac job (``vault-sync``, 17 Oct 2026) is pinned here too: its candidate plist runs
``<pin>/scripts/vault/vault_sync.py run --execute`` every 2 h (``StartInterval`` 7200) and at load (``RunAtLoad``: launchd runs a
missed interval once on wake). It is not a ``run-job`` (that runner admits only the 00:00-06:00 window and holds the batch lock for a
heavy job); the sync takes the shared lock itself without waiting and bounds its own daytime work.

The production MC pull (``vault-mc-pull``, 17 Oct 2026) is pinned the same way, with ``scripts/vault/vault_mc_pull.py run --execute
--identity <spec>`` every 2 h and at load. It is the one Vault job that reads the PRIVATE identity, so its plist exists only when the profile
names one: the optional key ``mc_pull_identity`` holds a SPEC (``file:`` | ``keychain:`` | ``ssm:`` | ``cmd:``), validated here and never
key text; without it no mc-pull plist is written and the MANIFEST limitations say so. The shared environment still carries no identity
variable. With ``mc_pull_identity`` (and only then: nothing else feeds the folder) the pinned shelf config gains the ``minimoi-mc``
source (kind ``mc``, rooted at ``~/minimoi-staging/mc-export``, the pull's watch folder). It still captures nothing until the owner
approves it (``moi approve-source minimoi-mc``), and until then the nightly memory-watch shows ``minimoi-mc`` yellow (``not_approved``);
the MANIFEST limitations say so. Without the key the source is not configured, so memory-watch is not turned yellow every night by a
source that nothing feeds.

The production CoS pull (``vault-cos-pull``, 11 Nov 2026, #509) follows the same rule with its own optional key ``cos_pull_identity`` (a
spec; usually the same identity as ``mc_pull_identity``): with it, the candidate ``com.vanstedum.minimoi-vault-cos-pull.plist`` runs
``scripts/vault/vault_cos_pull.py run --execute --identity <spec>`` every 2 h and at load, and the shelf config gains the ``minimoi-cos``
source (kind ``cos``, rooted at ``~/minimoi-staging/cos-export``), which captures nothing until ``moi approve-source minimoi-cos``.
Without it, neither exists.

The weekly Vault canary (``canary-emit``, 7 Dec 2026) is pinned too: its candidate ``com.vanstedum.minimoi-canary-emit.plist`` runs
``<pin>/scripts/jobs/canary_emit.py`` on Sundays at 12:00. Like the sync it is not a ``run-job``: it is one small write by day, outside
the 00:00-06:00 window. Production's Monday check (``fn-chat-vault``) looks for what it wrote.
"""
from __future__ import annotations
import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import shlex
import shutil
import subprocess
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

ROOTS = ('core/memory_shelf', 'core/memory_index', 'core/memory_ask', 'core/memory_backup', 'core/memory_sync', 'core/vault_t1', 'core/jobs', 'core/grok_build_capture')
FILES = ('core/__init__.py', 'core/agent_turns/__init__.py', 'core/agent_turns/writer.py',
         'utils/__init__.py', 'utils/credential_scrub.py', 'utils/payment_scrub.py',
         'scripts/moi', 'scripts/jobs/watchdog.py', 'scripts/jobs/canary_emit.py', 'scripts/vault/backup.py',
         'scripts/vault/runtime_install.py', 'scripts/vault/query_suite.py',
         'scripts/vault/assets.py', 'scripts/vault/vault_sync.py', 'scripts/vault/vault_mc_pull.py', 'scripts/vault/vault_cos_pull.py',
         'scripts/vault/aws_keychain_credentials.py', 'scripts/vault/check_s3_access.py', 'scripts/vault/publish_production.py',
         'core/memory_index/embedder_probe.json',      # the index job refuses to embed without it (#660)
         'requirements-vault.txt')
LABELS = {'capture': 'com.vanstedum.minimoi-memory-watch', 'index': 'com.vanstedum.minimoi-memory-index',
          'backup': 'com.vanstedum.minimoi-vault-backup', 'watchdog': 'com.vanstedum.minimoi-jobs-watchdog',
          'ask': 'com.vanstedum.minimoi-vault-ask', 'sync': 'com.vanstedum.minimoi-vault-sync',
          'mc_pull': 'com.vanstedum.minimoi-vault-mc-pull', 'canary': 'com.vanstedum.minimoi-canary-emit'}
SYNC_INTERVAL_S = 7200
MC_WATCH = 'minimoi-staging/mc-export'          # under the home folder; == core/memory_sync/mc_pull.py DEFAULT_WATCH
COS_WATCH = 'minimoi-staging/cos-export'        # under the home folder; == core/memory_sync/cos_pull.py DEFAULT_WATCH
# Optional agents beyond LABELS: written only when the profile names their identity spec.
COS_PULL_LABEL = 'com.vanstedum.minimoi-vault-cos-pull'
INTERVAL_JOBS = ('sync', 'mc_pull')
CANARY_AT = {'Weekday': 0, 'Hour': 12, 'Minute': 0}      # Sunday noon on the Mac: the same Sunday in UTC, which is the canary's day
TIMES = {'capture': (0, 15), 'index': (2, 30), 'backup': (4, 30), 'watchdog': (9, 0)}
KEYS = {'python', 'shelf_root', 'inbox_root', 'jobs_root', 'logs_root', 'ask_registry',
        'age_bin', 'age_version', 'backup_dest', 'public_recipient', 'launch_agents'}
OPTIONAL_KEYS = {'mc_pull_identity', 'cos_pull_identity', 'aws_profile', 'aws_principal_arn', 'aws_keychain_service', 'keep_jobs'}
IDENTITY_SPEC = re.compile(r'(file|keychain|ssm|cmd):\S[^\r\n]{0,500}')
# The Mac Vault jobs' own AWS principal (18 Oct 2026): all three or none. Names only, never keys: the keys stay in the Keychain.
AWS_KEYS = ('aws_profile', 'aws_principal_arn', 'aws_keychain_service')
AWS_FORMATS = {'aws_profile': re.compile(r'[A-Za-z0-9_-]{1,64}'),
               'aws_principal_arn': re.compile(r'arn:aws:iam::[0-9]{12}:user/[A-Za-z0-9+=,.@_/-]{1,128}'),     # an IAM user only
               'aws_keychain_service': re.compile(r'[A-Za-z0-9._-]{1,128}')}
ACCESS_KEY_LIKE = re.compile(r'(AKIA|ASIA)[A-Z0-9]{16}')
AWS_REGION = 'us-east-1'


def identity_spec_ok(spec):
    """Where the private identity is, never the key itself (== core/memory_sync/mc_pull.py identity_spec_ok, kept stdlib-only here)."""
    if not isinstance(spec, str) or not IDENTITY_SPEC.fullmatch(spec) or 'AGE-SECRET-KEY' in spec.upper():
        return False
    return not spec.startswith('file:') or Path(spec[5:]).is_absolute()     # launchd expands no ~; fetch_identity reads the path as given


def profile(path):
    doc = json.loads(Path(path).read_text())
    if not isinstance(doc, dict) or set(doc) - OPTIONAL_KEYS != KEYS or not all(isinstance(v, str) and v for v in doc.values()):
        raise ValueError('invalid_profile')
    if 'mc_pull_identity' in doc and not identity_spec_ok(doc['mc_pull_identity']):
        raise ValueError('invalid_mc_pull_identity')
    if 'cos_pull_identity' in doc and not identity_spec_ok(doc['cos_pull_identity']):
        raise ValueError('invalid_cos_pull_identity')
    if 'keep_jobs' in doc and set(doc['keep_jobs'].split(',')) - set(LABELS) - {'cos_pull'}:
        raise ValueError('invalid_keep_jobs')           # jobs mac_install.py leaves as they are, e.g. "backup"
    present = [k for k in AWS_KEYS if k in doc]
    if present and len(present) != len(AWS_KEYS):
        raise ValueError('aws_settings_incomplete')
    for k in present:
        if not AWS_FORMATS[k].fullmatch(doc[k]) or ACCESS_KEY_LIKE.search(doc[k]):
            raise ValueError('invalid_aws_settings')
    for k in KEYS - {'age_version', 'backup_dest', 'public_recipient'}:
        doc[k] = str(Path(doc[k]).expanduser())
        if not Path(doc[k]).is_absolute():
            raise ValueError('path_not_absolute')
    if not doc['backup_dest'].startswith('s3://') or not re.fullmatch(r'age1[0-9a-z]{58}', doc['public_recipient']):
        raise ValueError('invalid_backup_settings')
    return doc


def runtime_files(repo):
    files = [repo / r for r in FILES]
    for r in ROOTS + ('scripts/memory',):
        files.extend((repo / r).glob('*.py'))
    return sorted(set(files))


def commands(pin, cfg, job):
    py = cfg['python']
    if job == 'ask':
        return [py, '-m', 'core.memory_ask.service', '--host', '127.0.0.1', '--port', '8771',
                '--shelf-root', cfg['shelf_root'], '--registry', cfg['ask_registry']]
    if job == 'sync':
        return [py, str(pin / 'scripts/vault/vault_sync.py'), 'run', '--execute']
    if job == 'mc_pull':
        return [py, str(pin / 'scripts/vault/vault_mc_pull.py'), 'run', '--execute', '--identity', cfg['mc_pull_identity']]
    if job == 'cos_pull':
        return [py, str(pin / 'scripts/vault/vault_cos_pull.py'), 'run', '--execute', '--identity', cfg['cos_pull_identity']]
    if job == 'canary':
        return [py, str(pin / 'scripts/jobs/canary_emit.py')]
    paths = {'capture': 'scripts/memory/daily_watch.py', 'index': 'scripts/memory/index_job.py',
             'watchdog': 'scripts/jobs/watchdog.py', 'backup': 'scripts/vault/backup.py'}
    result = [py, str(pin / paths[job])]
    if job == 'backup':
        result += ['run', '--execute']
    return result


def environment(pin, cfg):
    return {'PYTHONPATH': str(pin), 'PYTHONDONTWRITEBYTECODE': '1', 'MOI_PYTHON': cfg['python'],
            'MOI_CONFIG': str(pin / 'config/memory_shelf.json'), 'MINIMOI_JOBS_ROOT': cfg['jobs_root'],
            'MINIMOI_JOBS_REGISTRY': str(pin / 'config/scheduled_jobs.json'),
            'MOI_SHELF_ROOT': cfg['shelf_root'], 'MOI_VAULT_BACKUP_DEST': cfg['backup_dest'],
            'VAULT_BACKUP_AGE_RECIPIENT': cfg['public_recipient'], 'MOI_AGE_BIN': cfg['age_bin'],
            'MOI_AGE_VERSION': cfg['age_version'], 'MOI_RESERVE_GIB': '5', 'MOI_VAULT_PUBLISH_DEST': cfg['backup_dest'],
            # the watchdog's report also reaches production MC, via the Vault bucket's health/mac/ prefix (FF-19)
            'MINIMOI_JOBS_HEALTH_PUSH': cfg['backup_dest'],
            'PATH': '/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin'}


def dependency_receipt(python):
    code = "import sys,sqlite3,json,importlib.metadata as m; import yaml,sqlite_vec,flask; print(json.dumps({'python':sys.version.split()[0],'sqlite':sqlite3.sqlite_version,'packages':{p:m.version(p) for p in ['Flask','PyYAML','sqlite-vec']}}))"
    done = subprocess.run([python, '-I', '-B', '-c', code], capture_output=True, text=True, timeout=30, check=True,
                          env={**os.environ, 'PYTHONDONTWRITEBYTECODE': '1'})
    result = json.loads(done.stdout)
    if result['packages'] != {'Flask': '3.1.3', 'PyYAML': '6.0.3', 'sqlite-vec': '0.1.9'}:
        raise ValueError('dependency_pin_mismatch')
    return result


def prepare(repo, cfg, out, head=None, drop_jobs=()):
    """``head``: the commit of an exported source tree (no git there). ``drop_jobs``: registry ids this Mac does not run, left out
    of the watchdog's list so it raises no alarm about them."""
    repo, out = Path(repo).resolve(), Path(out).expanduser().absolute()
    if '_working' in out.parts or out.is_relative_to(repo):
        raise ValueError('runtime_must_be_outside_repository_and_working')
    if out.exists() or out.is_symlink():
        raise ValueError('output_exists')
    receipt = dependency_receipt(cfg['python'])
    files = runtime_files(repo)
    if any(not p.is_file() or p.is_symlink() for p in files):
        raise ValueError('source_missing_or_link')
    hashes = {str(p.relative_to(repo)): hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
    registry_bytes = (repo / 'config/scheduled_jobs.json').read_bytes()
    input_hashes = {'config/scheduled_jobs.json': hashlib.sha256(registry_bytes).hexdigest()}
    head = head or subprocess.run(['git', '-C', str(repo), 'rev-parse', 'HEAD'], check=True, capture_output=True, text=True).stdout.strip()
    inputs = {'files': hashes, 'profile': cfg, 'inputs': input_hashes, 'dependencies': receipt}
    if drop_jobs:
        inputs['drop_jobs'] = sorted(drop_jobs)
    tree = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()
    out.mkdir(mode=0o700, parents=True)
    pin = out / 'runtime' / tree
    pin.mkdir(mode=0o700, parents=True)
    for src in files:
        dst = pin / src.relative_to(repo)
        dst.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        shutil.copyfile(src, dst)
        if hashlib.sha256(dst.read_bytes()).hexdigest() != hashes[str(src.relative_to(repo))]:
            raise ValueError('source_changed')
        dst.chmod(0o500 if src.name == 'moi' else 0o400)
    config = pin / 'config'
    config.mkdir(mode=0o700)
    sources = {'claude-code': {'kind': 'claude-code', 'root': str(Path.home() / '.claude/projects'), 'never_copy': []},
               'codex': {'kind': 'codex', 'root': str(Path.home() / '.codex/sessions'), 'never_copy': []}}
    if 'mc_pull_identity' in cfg:                           # only the mc pull feeds this folder: no pull, no source (no nightly yellow)
        sources['minimoi-mc'] = {'kind': 'mc', 'root': str(Path.home() / MC_WATCH), 'never_copy': []}
    if 'cos_pull_identity' in cfg:                          # likewise: only the cos pull feeds this folder
        sources['minimoi-cos'] = {'kind': 'cos', 'root': str(Path.home() / COS_WATCH), 'never_copy': []}
    shelf = {'schema_version': 1, 'shelf_root': cfg['shelf_root'], 'inbox_root': cfg['inbox_root'],
             'repo_root': str(pin), 'headroom': {'min_free_bytes': 5 << 30}, 'never_copy': [], 'sources': sources}
    (config / 'memory_shelf.json').write_text(json.dumps(shelf, indent=2) + '\n')
    (config / 'runtime.json').write_text(json.dumps(cfg, indent=2) + '\n')
    if 'aws_profile' in cfg:                                # the Vault jobs' own principal: a profile, never a key
        helper = pin / 'scripts/vault/aws_keychain_credentials.py'
        (config / 'aws_config').write_text(
            f"[profile {cfg['aws_profile']}]\nregion = {AWS_REGION}\n"
            f"credential_process = {shlex.quote(cfg['python'])} -I -B {shlex.quote(str(helper))} "
            f"--service {shlex.quote(cfg['aws_keychain_service'])}\n")
    registry = json.loads(registry_bytes)
    registry['jobs'] = [r for r in registry['jobs'] if r['id'] not in set(drop_jobs)]
    for job in ('capture', 'index', 'backup', 'watchdog'):
        job_id = {'capture': 'memory-watch', 'index': 'memory-index', 'backup': 'vault-backup', 'watchdog': 'jobs-watchdog'}[job]
        h, minute = TIMES[job]
        row = next((r for r in registry['jobs'] if r['id'] == job_id), None)
        if row is None:
            row = {'id': job_id, 'name': job_id, 'host': 'mac', 'expected_every_s': 86400,
                   'missed_after_s': 180000, 'stuck_after_s': 7200, 'status_file': job_id + '.json',
                   'owner': 'robert', 'runbook': 'docs/vault/RECOVERY.md'}
            registry['jobs'].append(row)
        row['schedule'] = {'text': f'daily {h:02}:{minute:02} Chicago', 'kind': 'daily',
                           'at': f'{h:02}:{minute:02}', 'tz': 'America/Chicago'}
    (config / 'scheduled_jobs.json').write_text(json.dumps(registry, indent=2) + '\n')
    candidates, previous = out / 'candidate-plists', out / 'previous-plists'
    candidates.mkdir(mode=0o700); previous.mkdir(mode=0o700)
    originals = {}
    for job, label in LABELS.items():
        if job == 'mc_pull' and 'mc_pull_identity' not in cfg:
            continue                                        # no identity spec in the profile: no mc-pull agent at all
        old = Path(cfg['launch_agents']) / (label + '.plist')
        originals[label] = old.is_file()
        if old.is_symlink():
            raise ValueError('existing_plist_is_link')
        if old.is_file():
            shutil.copyfile(old, previous / old.name)
            (previous / old.name).chmod(0o600)
        args = commands(pin, cfg, job) if job in ('ask', 'canary') + INTERVAL_JOBS else [cfg['python'], str(pin / 'scripts/vault/runtime_install.py'),
                    'run-job', '--config', str(config / 'runtime.json'), '--job', job]
        doc = {'Label': label, 'ProgramArguments': args, 'WorkingDirectory': str(pin),
               'EnvironmentVariables': environment(pin, cfg),
               'StandardOutPath': str(Path(cfg['logs_root']) / (label + '.log')),
               'StandardErrorPath': str(Path(cfg['logs_root']) / (label + '.log'))}
        if job == 'ask':
            doc.update({'RunAtLoad': True, 'KeepAlive': True, 'ThrottleInterval': 15})
        elif job in INTERVAL_JOBS:
            doc.update({'RunAtLoad': True, 'StartInterval': SYNC_INTERVAL_S})
        elif job == 'canary':
            doc.update({'RunAtLoad': False, 'StartCalendarInterval': CANARY_AT})
        else:
            h, minute = TIMES[job]; doc.update({'RunAtLoad': False, 'StartCalendarInterval': {'Hour': h, 'Minute': minute}})
        (candidates / (label + '.plist')).write_bytes(plistlib.dumps(doc))
    if 'cos_pull_identity' in cfg:                          # the production CoS pull: same shape as the mc pull's agent
        old = Path(cfg['launch_agents']) / (COS_PULL_LABEL + '.plist')
        if old.is_symlink():
            raise ValueError('existing_plist_is_link')
        originals[COS_PULL_LABEL] = old.is_file()
        if old.is_file():
            shutil.copyfile(old, previous / old.name)
            (previous / old.name).chmod(0o600)
        doc = {'Label': COS_PULL_LABEL, 'ProgramArguments': commands(pin, cfg, 'cos_pull'), 'WorkingDirectory': str(pin),
               'EnvironmentVariables': environment(pin, cfg),
               'StandardOutPath': str(Path(cfg['logs_root']) / (COS_PULL_LABEL + '.log')),
               'StandardErrorPath': str(Path(cfg['logs_root']) / (COS_PULL_LABEL + '.log')),
               'RunAtLoad': True, 'StartInterval': SYNC_INTERVAL_S}
        (candidates / (COS_PULL_LABEL + '.plist')).write_bytes(plistlib.dumps(doc))
    manifest = {'format': 'vault-runtime/1', 'source_commit': head, 'source_files': hashes, 'source_inputs': input_hashes, 'source_tree': tree,
                'runtime': str(pin), 'dependency_receipt': receipt,
                'runtime_file_hashes': {str(p.relative_to(pin)): hashlib.sha256(p.read_bytes()).hexdigest() for p in pin.rglob('*') if p.is_file()},
                'previous_plists_present': originals, 'installed': False,
                'limitations': ['launchd calendar uses Mac timezone; verify America/Chicago before installation',
                                'busy batch skips that scheduled run; no automatic retry',
                                'Rooms source absent pending verified mapping', 'consumer retrieval curated only',
                                'existing shared venv is not immutable; retain dependency receipt',
                                'source approvals, Ask grants/tokens and installed jobs unchanged',
                                (f"S3 as {cfg['aws_principal_arn']} only: profile {cfg['aws_profile']}, keys from Keychain service "
                                 f"{cfg['aws_keychain_service']} via credential_process; any other caller identity is refused"
                                 if 'aws_profile' in cfg else
                                 'S3 uses the default AWS credential chain: the profile has no aws_profile'),
                                *(['vault-mc-pull reads the private identity named by mc_pull_identity (a spec, not the key)',
                                   'minimoi-mc source configured; it captures nothing until approved, and memory-watch shows minimoi-mc '
                                   'yellow (not_approved) until `moi approve-source minimoi-mc`']
                                  if 'mc_pull_identity' in cfg else
                                  ['vault-mc-pull plist not written and minimoi-mc source not configured: the profile has no '
                                   'mc_pull_identity']),
                                *(['vault-cos-pull reads the private identity named by cos_pull_identity (a spec, not the key)',
                                   'minimoi-cos source configured; it captures nothing until approved, and memory-watch shows minimoi-cos '
                                   'yellow (not_approved) until `moi approve-source minimoi-cos`']
                                  if 'cos_pull_identity' in cfg else
                                  ['vault-cos-pull plist not written and minimoi-cos source not configured: the profile has no '
                                   'cos_pull_identity'])]}
    (out / 'MANIFEST.json').write_text(json.dumps(manifest, indent=2) + '\n')
    for p in config.iterdir():
        p.chmod(0o400)
    for d in sorted((p for p in pin.rglob('*') if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
        d.chmod(0o500)
    pin.chmod(0o500)
    return manifest


def run_job(cfg, job, pin=None):
    pin = Path(pin or Path(__file__).resolve().parents[2])
    if job != 'watchdog' and datetime.now(ZoneInfo('America/Chicago')).hour >= 6:
        print(json.dumps({'job': job, 'state': 'skipped', 'reason': 'outside_window'})); return 1
    jobs = Path(cfg['jobs_root']); jobs.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(jobs / 'vault-batch.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        if job != 'watchdog':
            try: fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                result = {'job': job, 'state': 'skipped', 'reason': 'batch_busy', 'retry': False, 'at': datetime.now(ZoneInfo('America/Chicago')).isoformat()}
                temp = jobs / f'.{job}-admission-{os.getpid()}.tmp'
                temp.write_text(json.dumps(result) + '\n'); temp.chmod(0o600)
                os.replace(temp, jobs / f'{job}-admission.json')
                print(json.dumps(result)); return 1
        env = os.environ.copy(); env.update(environment(pin, cfg))
        if job != 'watchdog':
            admitted = datetime.now(ZoneInfo('America/Chicago'))
            if admitted.hour >= 6:
                print(json.dumps({'job': job, 'state': 'skipped', 'reason': 'outside_window'})); return 1
            env['MOI_BATCH_DEADLINE_EPOCH'] = str(admitted.replace(hour=6, minute=0, second=0, microsecond=0).timestamp())
        return subprocess.run(commands(pin, cfg, job), cwd=pin, env=env, pass_fds=(fd,) if job != 'watchdog' else ()).returncode
    finally:
        os.close(fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('prepare', 'run-job')); parser.add_argument('--config', required=True)
    parser.add_argument('--out'); parser.add_argument('--job', choices=tuple(TIMES))
    args = parser.parse_args(); cfg = profile(args.config)
    if args.action == 'prepare':
        if not args.out: parser.error('--out required')
        result = prepare(Path(__file__).resolve().parents[2], cfg, args.out)
        print(json.dumps({'prepared': True, 'installed': False, 'source_commit': result['source_commit'], 'source_tree': result['source_tree']}))
        return 0
    if not args.job: parser.error('--job required')
    return run_job(cfg, args.job)

if __name__ == '__main__':
    sys.exit(main())
