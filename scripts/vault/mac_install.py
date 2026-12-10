#!/usr/bin/env python3
"""Install the Mac's Vault jobs and the watchdog's list from one merged commit, check them, or undo the last install.

Run it through ``scripts/vault/mac_install.sh``, which exports the commit first (docs/runbooks/mac_vault_jobs.md):

    plan     what apply would change, and what is missing. Writes nothing.
    apply    pin the code (``runtime_install.prepare``), install each job's launchd file, load it, record it, check it.
             Any failure puts back every job it had changed.
    verify   read only: each job is loaded and unchanged, its pinned code is intact, and its last run is healthy.
    undo     put back the jobs as they were before the last apply.

* **Home:** ``~/minimoi-runtime/vault-mac`` (``--home``): ``profile.json`` (paths and names, never a key), ``releases/`` and
  ``installed.json``, the record undo and verify work from. The first apply copies the profile of the runtime already installed.
* **A job installed another way** (its launchd file does not run from a pinned runtime) is never replaced by surprise: apply
  stops until it is named in ``--keep`` (leave it; remembered in the profile) or ``--replace``.
* **A running job is not interrupted:** apply and undo stop before any change while one is running, and look again just before each
  job. Only the Ask service, which always runs, is restarted.
* **An empty Vault is refused** (``--new-vault`` for a truly new one): on a new Mac the shelf is restored first, or the sync would
  carry on from a near-empty one.
* **The watchdog's list** is the repository's, without other tools' Mac jobs that have never run here. One that was watched stays.

Nothing here reads or stores a secret, grants access, or changes another tool's jobs. Exit: 0 done, 1 not healthy or failed, 2 refused.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import plistlib
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[2]
if str(SOURCE) not in sys.path:
    sys.path.insert(0, str(SOURCE))
if str(SOURCE / 'scripts/vault') not in sys.path:
    sys.path.append(str(SOURCE / 'scripts/vault'))

from core.jobs import health, registry  # noqa: E402
import runtime_install as R  # noqa: E402

LABELS = {**R.LABELS, 'cos_pull': R.COS_PULL_LABEL}
JOB_IDS = {'capture': 'memory-watch', 'index': 'memory-index', 'backup': 'vault-backup', 'watchdog': 'jobs-watchdog',
           'sync': 'vault-sync', 'mc_pull': 'vault-mc-pull', 'cos_pull': 'vault-cos-pull', 'canary': 'canary-emit'}   # 'ask' is a service
PINNED = re.compile(r'(/.+/runtime/[0-9a-f]{64})/')
RECORD = 'installed.json'


class Refused(Exception):
    """Nothing was changed. The text says why and what to do."""


def say(text):
    print(f'vault-mac: {text}', flush=True)


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write(path, data, mode=0o600):
    path = Path(path)
    tmp = path.with_name(f'.{path.name}.{os.getpid()}.tmp')
    tmp.write_bytes(data)
    tmp.chmod(mode)
    os.replace(tmp, path)


class Launchd:
    def __init__(self, binary=None):
        self.binary, self.domain = binary or os.environ.get('LAUNCHCTL') or 'launchctl', f'gui/{os.getuid()}'

    def _run(self, *args):
        return subprocess.run([self.binary, *args], capture_output=True, text=True, timeout=60)

    def state(self, label):
        """'absent' | 'running' | 'idle'"""
        done = self._run('print', f'{self.domain}/{label}')
        if done.returncode:
            return 'absent'
        return 'running' if re.search(r'^\s*state = running$', done.stdout, re.M) else 'idle'

    def unload(self, label):
        if self.state(label) == 'absent':
            return
        self._run('bootout', f'{self.domain}/{label}')
        for _ in range(50):                             # bootout returns before launchd has let go of the label
            if self.state(label) == 'absent':
                return
            time.sleep(0.2)
        raise RuntimeError(f'{label} did not unload')

    def load(self, label, plist):
        for attempt in range(5):
            self._run('bootstrap', self.domain, str(plist))
            if self.state(label) != 'absent':           # it was unloaded before, so what is loaded now is this file
                return
            time.sleep(0.5 * (attempt + 1))
        raise RuntimeError(f'{label} did not load')

    def start(self, label):
        self._run('kickstart', f'{self.domain}/{label}')


def installed_pin(plist):
    """The pinned runtime an installed launchd file runs from, or None: not installed, or installed another way."""
    try:
        args = plistlib.loads(Path(plist).read_bytes())
    except (OSError, ValueError, plistlib.InvalidFileException):
        return None
    program = args.get('ProgramArguments') or []
    if program[1:3] == ['-m', 'core.memory_ask.service']:                       # the Ask service names its code by its folder
        match = PINNED.match(str(args.get('WorkingDirectory', '')) + '/')
    else:
        match = PINNED.match(program[1]) if len(program) > 1 else None
    return Path(match.group(1)) if match else None


def load_profile(home, agents):
    """(validated profile, raw document, where it came from)."""
    own = home / 'profile.json'
    if own.is_file():
        return R.profile(own), json.loads(own.read_text()), str(own)
    for job in ('sync', 'capture'):
        pin = installed_pin(agents / f'{LABELS[job]}.plist')
        if pin and (pin / 'config/runtime.json').is_file():
            path = pin / 'config/runtime.json'
            return R.profile(path), json.loads(path.read_text()), str(path)
    raise Refused(f'no profile: copy config/vault_runtime.example.json to {own} and fill it in (runbook, A new Mac)')


def record(home):
    path = home / RECORD
    return json.loads(path.read_text()) if path.is_file() else None


def jobs_for(cfg):
    skip = set(filter(None, cfg.get('keep_jobs', '').split(',')))
    skip |= {job for job in ('mc_pull', 'cos_pull') if f'{job}_identity' not in cfg}
    return [job for job in LABELS if job not in skip]


def unwatched(cfg, before):
    """Mac jobs of other tools that have left no trace here, so the watchdog would report them as never run."""
    reg = registry.load(SOURCE / 'config/scheduled_jobs.json', services=False)
    ours, watched = set(JOB_IDS.values()), set((before or {}).get('watched', []))
    drop = []
    for job in reg.for_host('mac'):
        if job.id in ours:
            if job.id in ('vault-mc-pull', 'vault-cos-pull') and f"{job.id[6:].replace('-', '_')}_identity" not in cfg:
                drop.append(job.id)
            continue
        kind = job.evidence['kind']
        trace = Path(job.evidence['path']) if kind == 'mtime' else Path(cfg['jobs_root']) / (job.status_file or '-')
        if job.id not in watched and kind != 'none' and not trace.is_file():
            drop.append(job.id)
    return drop, [j.id for j in reg.for_host('mac') if j.id not in drop]


def missing(cfg, new_vault=False):
    """What this Mac still needs, in words. Looks only: no secret is read."""
    out = []
    try:
        R.dependency_receipt(cfg['python'])
    except (OSError, ValueError, subprocess.SubprocessError):
        out.append(f"Python with requirements-vault.txt at {cfg['python']}")
    if not os.access(cfg['age_bin'], os.X_OK):
        out.append(f"age {cfg['age_version']} at {cfg['age_bin']}")
    sessions = Path(cfg['shelf_root']) / 'sessions-raw'
    if not new_vault and not (sessions.is_dir() and any(sessions.iterdir())):
        out.append(f"the Vault itself at {cfg['shelf_root']}: restore it first (or --new-vault)")
    return out


ORPHAN = 'loaded, but its launchd file is gone, so it could not be put back; restore the file, or unload it with launchctl bootout'


def check_ready(args, lc, agents):
    """Everything that can stop an apply, before any change."""
    cfg, raw, origin = load_profile(args.home, agents)
    if args.keep:
        raw['keep_jobs'] = ','.join(sorted(set(filter(None, raw.get('keep_jobs', '').split(','))) | set(args.keep)))
    if args.replace and raw.get('keep_jobs'):
        raw['keep_jobs'] = ','.join(j for j in raw['keep_jobs'].split(',') if j not in args.replace)
    if not raw.get('keep_jobs'):
        raw.pop('keep_jobs', None)
    cfg = {k: v for k, v in {**cfg, 'keep_jobs': raw.get('keep_jobs')}.items() if v is not None}
    if Path(cfg['launch_agents']) != agents:
        raise Refused(f"the profile installs to {cfg['launch_agents']}, not {agents}")
    problems = [f'missing: {item}' for item in missing(cfg, args.new_vault)]
    for job in jobs_for(cfg):
        plist = agents / f'{LABELS[job]}.plist'
        if plist.is_symlink():
            problems.append(f'{job}: {plist} is a link')
        elif plist.is_file() and installed_pin(plist) is None and job not in args.replace:
            problems.append(f'{job}: installed another way; add --keep {job} (leave it) or --replace {job}')
        elif not plist.exists() and lc.state(LABELS[job]) != 'absent':
            problems.append(f'{job}: {ORPHAN}')
        elif job != 'ask' and lc.state(LABELS[job]) == 'running':
            problems.append(f'{job}: running now; try again when it has finished')
    return cfg, raw, origin, problems


def put(lc, agents, label, data, loaded=True):
    """Make ``data`` the installed launchd file of ``label`` (None: no such job) and load it, unless it was switched off."""
    target = agents / f'{label}.plist'
    lc.unload(label)
    if data is None:
        target.unlink(missing_ok=True)
        return
    write(target, data)
    if loaded:
        lc.load(label, target)


def put_all(lc, agents, wanted, then):
    """``wanted``: {label: (bytes or None, loaded)}, then ``then(what was there before)``, in the same form. All of it, or, on any
    failure, what was there before."""
    before = {label: ((agents / f'{label}.plist').read_bytes() if (agents / f'{label}.plist').is_file() else None,
                      lc.state(label) != 'absent') for label in wanted}
    touched = []
    try:
        for label, (data, loaded) in wanted.items():
            if label != LABELS['ask'] and lc.state(label) == 'running':
                raise RuntimeError(f'{label} started running meanwhile')
            touched.append(label)
            put(lc, agents, label, data, loaded)
        then(before)
    except BaseException as exc:
        failed = []
        for label in reversed(touched):
            try:
                put(lc, agents, label, *before[label])
            except Exception:                           # noqa: BLE001 - put back the others too
                failed.append(label)
        say(f'failed: {exc}; ' + (f"NOT put back: {', '.join(failed)}" if failed else 'every job was put back as it was'))
        raise SystemExit(1) from None


def plan(args, lc, agents):
    cfg, _, origin, problems = check_ready(args, lc, agents)
    say(f'commit {args.commit[:8]}, profile from {origin}')
    for job in jobs_for(cfg):
        plist = agents / f'{LABELS[job]}.plist'
        how = 'new' if not plist.is_file() else 'update' if installed_pin(plist) else 'replace'
        if plist.is_file() and lc.state(LABELS[job]) == 'absent':
            how = 'turn on'
        say(f'  {how:8}{job}')
    for job in filter(None, cfg.get('keep_jobs', '').split(',')):
        say(f'  keep    {job}')
    drop, watched = unwatched(cfg, record(args.home))
    say(f"watchdog: {', '.join(watched)}" + (f" (not on this Mac: {', '.join(drop)})" if drop else ''))
    for problem in problems:
        say(f'STOP {problem}')
    say('nothing was changed')
    return 2 if problems else 0


def apply(args, lc, agents):
    cfg, raw, _, problems = check_ready(args, lc, agents)
    if problems:
        raise Refused('; '.join(problems))
    before = record(args.home)
    drop, watched = unwatched(cfg, before)
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S.%fZ')
    release = args.home / 'releases' / f'{stamp}-{args.commit[:8]}'
    release.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    for folder in ('jobs_root', 'logs_root', 'launch_agents'):
        Path(cfg[folder]).mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        R.prepare(SOURCE, cfg, release, head=args.commit, drop_jobs=drop)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        say(f'failed while preparing ({type(exc).__name__}: {exc}); no job was changed')
        return 1
    # the watchdog last, so it never watches a job that is not there yet
    order = sorted(jobs_for(cfg), key=lambda job: job == 'watchdog')
    wanted = {LABELS[job]: ((release / 'candidate-plists' / f'{LABELS[job]}.plist').read_bytes(), True) for job in order}

    def remember(old):
        (release / 'replaced').mkdir(mode=0o700)
        for label, (data, _) in old.items():
            if data is not None:
                write(release / 'replaced' / f'{label}.plist', data)
        write(args.home / 'profile.json', (json.dumps(raw, indent=2) + '\n').encode())
        doc = {'schema_version': 1, 'commit': args.commit, 'installed_at': stamp, 'release': str(release), 'watched': watched,
               'jobs': {label: {'plist': hashlib.sha256(data).hexdigest(), 'replaced': old[label][0] is not None, 'was_on': old[label][1]}
                        for label, (data, _) in wanted.items()},
               'before': before}
        write(args.home / RECORD, (json.dumps(doc, indent=2) + '\n').encode())

    put_all(lc, agents, wanted, remember)
    say(f'installed {len(wanted)} jobs from {args.commit[:8]}')
    if not (Path(cfg['jobs_root']) / 'canary-emit.json').is_file() and 'canary' in order:
        lc.start(LABELS['canary'])                      # weekly: without a first run the watchdog reports "never ran"
        say('started the first canary run')
    return verify(args, lc, agents, fresh=True)


def verify(args, lc, agents, fresh=False):
    doc = record(args.home)
    if doc is None:
        raise Refused('nothing installed by this tool yet')
    release, bad = Path(doc['release']), []
    manifest = json.loads((release / 'MANIFEST.json').read_text())
    pin = Path(manifest['runtime'])
    changed = [name for name, want in manifest['runtime_file_hashes'].items() if not (pin / name).is_file() or sha(pin / name) != want]
    if changed:
        bad.append(f'pinned code changed or missing: {len(changed)} files')
    for label, want in doc['jobs'].items():
        plist = agents / f'{label}.plist'
        if not plist.is_file() or sha(plist) != want['plist']:
            bad.append(f'{label}: its launchd file was changed or removed')
        elif lc.state(label) == 'absent':
            bad.append(f'{label}: not loaded')
    say(f"installed {doc['installed_at']} from {doc['commit'][:8]}: {len(doc['jobs'])} jobs, " + ('intact' if not bad else 'NOT intact'))
    for line in bad:
        say(f'  {line}')
    cfg = json.loads((pin / 'config/runtime.json').read_text()) if (pin / 'config/runtime.json').is_file() else None
    if cfg:
        reg = registry.load(pin / 'config/scheduled_jobs.json', services=False)
        report = health.host_report(reg, 'mac', {'jobs': cfg['jobs_root']}, datetime.now(timezone.utc), None, exclude=())
        for row in report['items']:
            if row['light'] != 'green' and row['code'] != 'not_tracked':
                say(f"  last run: {row['id']} {row['code']}")
                if row['light'] == 'red' and not fresh:
                    bad.append(row['id'])
    if args.commit and args.commit != doc['commit']:
        say(f"note: {args.commit[:8]} is newer or different; plan shows what apply would change")
    return 1 if bad else 0


def undo(args, lc, agents):
    doc = record(args.home)
    if doc is None:
        raise Refused('nothing installed by this tool to undo')
    busy = [label for label in doc['jobs'] if label != LABELS['ask'] and lc.state(label) == 'running']
    if busy:
        raise Refused(f"running now: {', '.join(busy)}; try again when finished")
    orphans = [label for label in doc['jobs'] if not (agents / f'{label}.plist').exists() and lc.state(label) != 'absent']
    if orphans:
        raise Refused(f"{', '.join(orphans)}: {ORPHAN}")
    edited = [label for label, want in doc['jobs'].items()
              if (agents / f'{label}.plist').is_file() and sha(agents / f'{label}.plist') != want['plist']]
    if edited:
        raise Refused(f"changed since the install, so not undone: {', '.join(edited)}")
    replaced = Path(doc['release']) / 'replaced'

    def remember(_):
        if doc['before']:
            write(args.home / RECORD, (json.dumps(doc['before'], indent=2) + '\n').encode())
        else:
            (args.home / RECORD).unlink()

    put_all(lc, agents, {label: ((replaced / f'{label}.plist').read_bytes() if want['replaced'] else None, want['was_on'])
                         for label, want in doc['jobs'].items()}, remember)
    say(f"undone: {len(doc['jobs'])} jobs are as they were before {doc['installed_at']}")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('action', choices=('plan', 'apply', 'verify', 'undo'))
    parser.add_argument('--commit', required=True, help='set by mac_install.sh')
    parser.add_argument('--home', type=lambda p: Path(p).expanduser(), default=Path('~/minimoi-runtime/vault-mac').expanduser())
    parser.add_argument('--agents', type=lambda p: Path(p).expanduser(), default=Path('~/Library/LaunchAgents').expanduser())
    parser.add_argument('--keep', action='append', choices=sorted(LABELS), default=[])
    parser.add_argument('--replace', action='append', choices=sorted(LABELS), default=[])
    parser.add_argument('--new-vault', action='store_true')
    args = parser.parse_args(argv)
    if set(args.keep) & set(args.replace):
        parser.error('a job is either kept or replaced')
    try:
        return {'plan': plan, 'apply': apply, 'verify': verify, 'undo': undo}[args.action](args, Launchd(), args.agents)
    except Refused as exc:
        say(f'refused: {exc}')
        say('nothing was changed')
        return 2


if __name__ == '__main__':
    sys.exit(main())
