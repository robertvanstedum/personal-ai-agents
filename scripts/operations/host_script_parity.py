#!/usr/bin/env python3
"""Host scripts match the deployed commit, or someone hears about it (#505, #506).

``config/host_scripts.json`` lists every script a production host runs from outside an image. On the deploy runner,
``bundle`` writes a tar.gz holding the files to ship (under their repo paths) and ``HOST_SCRIPTS.json``: for EVERY
listed entry, the sha256 it must have at this commit. On the host, as root:

  * ``install --from <extracted bundle>`` puts each shipped file in place by rename (an existing file keeps its owner
    and mode; a new one gets the listed mode, root-owned) and saves the manifest beside this tool.
  * ``check`` compares every listed host file with the manifest. A mismatch or a missing file exits 1, and with
    ``--notify`` sends one Telegram line (an alert means action is needed). It also reads the units in ``UNITS``: one that
    runs a copy other than the shipped script counts as a mismatch (issue 1061: a stale operator's copy went unseen).
  * ``install-cron`` adds the daily check to root's crontab once (marker ``# minimoi-host-script-parity``), and installs
    the scheduled-jobs watchdog and daily health check (/etc/cron.d/minimoi-jobs-health, FF-19 #537) when the deploy has
    shipped their tools, so every deploy keeps them in place; and MC's read-only planning copy every 5 minutes
    (/etc/cron.d/minimoi-planning-mirror, #587) when the deploy has shipped scripts/operations/planning_mirror.sh; and MC's
    Vault index every 15 minutes (/etc/cron.d/minimoi-vault-mc-index, #848) on a host that has one; and the nightly refresh
    of MC's repository copy (/etc/cron.d/minimoi-mc-repo-refresh) on a host that has a copy.

Two parts (28 Nov 2026): the bundle travels base64 inside one SSM command each, and AWS refuses a command over ~97 KB. An
entry with ``"part": 2`` (the jobs tools) ships in a second bundle (``bundle --part 2``), installed by its own SSM command
before part 1 (``install --part 2``). Every part carries the full manifest and this tool; ``install`` puts in place only its
own part's files. Without ``--part``, one bundle holds everything (tests, a manual install).
Why: the deploy copied a fixed list of scripts, so the hand-installed backup script stayed old and the CoS store had no
backup in production (#505). Standard library only; nothing here reads file contents beyond hashing.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import urllib.parse
import urllib.request
from pathlib import Path

FORMAT = "host-scripts/1"
MANIFEST_NAME = "HOST_SCRIPTS.json"
DEFAULT_MANIFEST = "/opt/minimoi/scripts/" + MANIFEST_NAME
CRON_MARKER = "# minimoi-host-script-parity"
CRON_LINE = ("20 5 * * * /usr/bin/python3 -I -B /opt/minimoi/scripts/host_script_parity.py check --notify "
             ">> /opt/minimoi/logs/host_script_parity.log 2>&1 " + CRON_MARKER)
TELEGRAM_CHAT_ID = "8379221702"
JOBS_HEALTH_INSTALLER = "/opt/minimoi/jobs-tools/scripts/jobs/install_host_watchdog.sh"
PLANNING_MIRROR = "/opt/minimoi/scripts/planning_mirror.sh"
VAULT_MC_INDEX = "/opt/minimoi/scripts/vault_mc_index.sh"
VAULT_MC_INDEX_EXITS = {0: "installed", 3: "not_set_up", 4: "refused"}
MC_REPO_REFRESH = "/opt/minimoi/scripts/mc_repo_refresh.sh"
MC_REPO_REFRESH_EXITS = {0: "installed", 3: "not_set_up"}


# systemd units an operator installs once, and the shipped script each must run. A host without the unit is fine.
UNITS = {"/etc/systemd/system/minimoi-team-repository-health.service":
         "/opt/minimoi/jobs-tools/scripts/jobs/planning_health.py"}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 16), b""):
            h.update(block)
    return h.hexdigest()


def load_config(path: Path) -> list[dict]:
    cfg = json.loads(path.read_text())
    if cfg.get("format") != FORMAT:
        raise SystemExit(f"unexpected format in {path}")
    hosts = [e["host"] for e in cfg["entries"]]
    if len(hosts) != len(set(hosts)):
        raise SystemExit("duplicate host path in config")
    return cfg["entries"]


def build_manifest(repo: Path, entries: list[dict], commit: str) -> dict:
    files = {}
    for e in entries:
        src = repo / e["repo"]
        if not src.is_file():
            raise SystemExit(f"listed repo file missing: {e['repo']}")
        files[e["host"]] = {"repo": e["repo"], "sha256": sha256_file(src), "ship": bool(e.get("ship")),
                            "mode": e.get("mode", "0755"), "part": int(e.get("part", 1))}
    return {"format": FORMAT, "commit": commit, "files": files}


def _plain(info: tarfile.TarInfo) -> tarfile.TarInfo:
    """No owner names or times in the bundle: the host extracts with --no-same-owner and install rewrites every file, so
    they carry nothing (and the bundle is the same for the same files)."""
    info.uid = info.gid = 0
    info.uname = info.gname = ""
    info.mtime = 0
    return info


SELF = "scripts/operations/host_script_parity.py"


def bundle(repo: Path, config: Path, commit: str, out: Path, part: int | None = None) -> dict:
    entries = load_config(config)
    manifest = build_manifest(repo, entries, commit)
    raw = json.dumps(manifest, indent=2, sort_keys=True).encode()
    # xz, not gzip: the deploy sends this base64 inside one SSM command (AWS refuses ~97 KB), and xz is ~13 KB smaller
    # (#587). The host extracts it with tar -xJf (.github/workflows/deploy.yml); Amazon Linux 2023 ships xz.
    with tarfile.open(out, "w:xz") as tar:
        info = tarfile.TarInfo(MANIFEST_NAME)
        info.size, info.mode = len(raw), 0o644
        tar.addfile(info, io.BytesIO(raw))
        names = []
        for e in entries:
            if e.get("ship") and (part is None or int(e.get("part", 1)) == part):
                names.append(e["repo"])
        if part is not None and SELF not in names:
            names.append(SELF)                        # every part needs the tool to install itself
        for name in dict.fromkeys(names):
            tar.add(repo / name, arcname=name, recursive=False, filter=_plain)
    return manifest


def install(src: Path, manifest_out: Path, part: int | None = None) -> dict:
    manifest = json.loads((src / MANIFEST_NAME).read_text())
    if manifest.get("format") != FORMAT:
        raise SystemExit("unexpected manifest format")
    installed = []
    for host, f in sorted(manifest["files"].items()):
        if not f["ship"] or (part is not None and int(f.get("part", 1)) != part):
            continue
        body = src / f["repo"]
        if sha256_file(body) != f["sha256"]:
            raise SystemExit(f"bundle file does not match its manifest: {f['repo']}")
        dest = Path(host)
        dest.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=f".{dest.name}.", dir=str(dest.parent))
        with os.fdopen(fd, "wb") as out, open(body, "rb") as inp:
            out.write(inp.read())
        if dest.exists():
            st = dest.stat()
            os.chmod(tmp, st.st_mode & 0o7777)
            if os.geteuid() == 0:
                os.chown(tmp, st.st_uid, st.st_gid)
        else:
            os.chmod(tmp, int(f["mode"], 8))
        os.replace(tmp, dest)
        installed.append(host)
    manifest_out.parent.mkdir(parents=True, exist_ok=True)
    tmp = manifest_out.with_name(manifest_out.name + ".tmp")
    tmp.write_text(json.dumps(manifest, indent=2, sort_keys=True))
    os.chmod(tmp, 0o644)
    os.replace(tmp, manifest_out)
    return {"installed": installed, "commit": manifest["commit"]}


def unit_runs(unit: Path, script: str) -> bool:
    """True when the unit's effective ExecStart (its drop-ins read last, as systemd does) runs ``script``."""
    texts = [unit.read_text(errors="replace")]
    texts += [p.read_text(errors="replace") for p in sorted(Path(f"{unit}.d").glob("*.conf"))]
    commands = []
    for line in "\n".join(texts).splitlines():
        key, sep, value = line.strip().partition("=")
        if sep and key.strip() == "ExecStart":
            commands = commands + [value.split()] if value.strip() else []        # an empty one clears the earlier ones
    return bool(commands) and all(script in words for words in commands)


def check(manifest_path: Path, units: dict | None = None) -> dict:
    manifest = json.loads(manifest_path.read_text())
    mismatched, missing = [], []
    for host, f in sorted(manifest["files"].items()):
        p = Path(host)
        if not p.is_file():
            missing.append(host)
        elif sha256_file(p) != f["sha256"]:
            mismatched.append(host)
    for unit, script in (UNITS if units is None else units).items():
        if Path(unit).is_file() and not unit_runs(Path(unit), script):
            mismatched.append(unit)
    return {"ok": not (mismatched or missing), "commit": manifest.get("commit"), "checked": len(manifest["files"]),
            "mismatched": mismatched, "missing": missing}


OPS_BOT_PARAMS = ("/minimoi/production/ops_telegram_bot_token", "/minimoi/production/telegram_bot_token")


def notify(result: dict) -> None:
    token = ""
    for param in OPS_BOT_PARAMS:                       # the one ops bot (WS3 C0.5) first, then the current bot
        token = subprocess.run(["aws", "ssm", "get-parameter", "--name", param,
                                "--with-decryption", "--query", "Parameter.Value", "--output", "text",
                                "--region", "us-east-1"], capture_output=True, text=True).stdout.strip()
        if token:
            break
    if not token:
        return
    names = [os.path.basename(h) for h in result["mismatched"] + result["missing"]]
    text = (f"⚠️ Host scripts differ from the deployed commit {str(result['commit'])[:8]}: "
            f"{len(result['mismatched'])} changed, {len(result['missing'])} missing ({', '.join(names[:8])}). "
            "See /opt/minimoi/logs/host_script_parity.log.")
    data = urllib.parse.urlencode({"chat_id": TELEGRAM_CHAT_ID, "text": text}).encode()
    try:
        urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage", data=data, timeout=20).read()
    except OSError:
        pass


def install_cron() -> str:
    current = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
    lines = current.stdout.splitlines() if current.returncode == 0 else []
    if any(CRON_MARKER in line for line in lines):
        return "present"
    subprocess.run(["crontab", "-"], input="\n".join(lines + [CRON_LINE]) + "\n", text=True, check=True)
    return "added"


def install_jobs_health(installer: str = JOBS_HEALTH_INSTALLER) -> str:
    """The jobs watchdog's cron file, rewritten from the shipped installer each deploy. Never fatal to the deploy."""
    if not os.path.isfile(installer):
        return "not_shipped"
    done = subprocess.run(["/bin/sh", installer, "ec2"], capture_output=True, text=True)
    return "installed" if done.returncode == 0 else "failed"


def install_planning_mirror(script: str = PLANNING_MIRROR) -> str:
    """MC's read-only planning copy (#587): its cron file, rewritten from the shipped script each deploy. Never fatal."""
    if not os.path.isfile(script):
        return "not_shipped"
    done = subprocess.run(["/bin/bash", script, "install", "ec2"], capture_output=True, text=True)
    return "installed" if done.returncode == 0 else "failed"


def install_vault_mc_index(script: str = VAULT_MC_INDEX) -> str:
    """MC's Vault index job (#848), rewritten from the shipped script each deploy. Never fatal: on "refused" or "failed" the
    schedule that was there keeps running, and the reason goes to the deploy's log."""
    if not os.path.isfile(script):
        return "not_shipped"
    done = subprocess.run(["/bin/bash", script, "install"], capture_output=True, text=True)
    result = VAULT_MC_INDEX_EXITS.get(done.returncode, "failed")
    if result in ("refused", "failed"):
        print(done.stdout.strip()[-300:])
    return result


def install_mc_repo_refresh(script: str = MC_REPO_REFRESH) -> str:
    """The nightly refresh of MC's repository copy: its cron file, rewritten from the shipped script each deploy, and the
    earlier refresh line taken out of the judgment cron file. Never fatal."""
    if not os.path.isfile(script):
        return "not_shipped"
    done = subprocess.run(["/bin/bash", script, "install-cron"], capture_output=True, text=True)
    return MC_REPO_REFRESH_EXITS.get(done.returncode, "failed")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("bundle")
    b.add_argument("--repo", default=".")
    b.add_argument("--config", default="config/host_scripts.json")
    b.add_argument("--commit", required=True)
    b.add_argument("--out", required=True)
    b.add_argument("--part", type=int, choices=(1, 2), default=None)
    i = sub.add_parser("install")
    i.add_argument("--from", dest="src", required=True)
    i.add_argument("--part", type=int, choices=(1, 2), default=None)
    i.add_argument("--manifest", default=DEFAULT_MANIFEST)
    c = sub.add_parser("check")
    c.add_argument("--manifest", default=DEFAULT_MANIFEST)
    c.add_argument("--notify", action="store_true")
    sub.add_parser("install-cron")
    a = ap.parse_args(argv)
    if a.cmd == "bundle":
        m = bundle(Path(a.repo), Path(a.config), a.commit, Path(a.out), a.part)
        print(json.dumps({"files": len(m["files"]), "shipped": sum(f["ship"] for f in m["files"].values())}))
        return 0
    if a.cmd == "install":
        print(json.dumps(install(Path(a.src), Path(a.manifest), a.part)))
        return 0
    if a.cmd == "check":
        res = check(Path(a.manifest))
        print(json.dumps(res, sort_keys=True))
        if not res["ok"] and a.notify:
            notify(res)
        return 0 if res["ok"] else 1
    print(json.dumps({"cron": install_cron(), "jobs_health": install_jobs_health(),
                      "planning_mirror": install_planning_mirror(), "vault_mc_index": install_vault_mc_index(),
                      "mc_repo_refresh": install_mc_repo_refresh()}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
