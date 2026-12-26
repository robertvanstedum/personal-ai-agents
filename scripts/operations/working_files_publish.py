#!/usr/bin/env python3
"""Publish the owner's approved working folders from the workstation to the working store. One way, copies only.

Issue 977; build spec specs/working-files-read-977.md; runbook docs/runbooks/working_files.md.

It copies each approved folder from the planning folder into the store's desktop folder, which the store's own
client then uploads. The originals stay where they are (SHARED_WORKING_FILES v0.6: before cutover the workstation
copies remain the originals). It never commits, never touches git, and never deletes in the store unless the owner
runs it with --prune.

The list of folders is the owner's approved manifest. It lives outside this repository (the code repository is
public and the folder names are not):
    ~/minimoi-runtime/working-files/manifest.json
    {"source": "/abs/planning folder", "destination": "/abs/store folder/MiniMoi/planning-studio",
     "folders": ["initiatives/INIT-..."], "exclude": ["*.zip"]}

Output is counts only: no file name is printed or logged. Standard library only, so the system Python runs it.
"""
from __future__ import annotations

import errno
import argparse
import fnmatch
import hashlib
import json
import os
import shutil
import sys
import time
from pathlib import Path

MARKER = "_minimoi_publish.json"          # read by the server worker; core/shared_files/working_replica.py
MAX_FILE = 25 * 1024 * 1024
HOME = Path(os.environ.get("MINIMOI_WF_HOME") or Path.home() / "minimoi-runtime" / "working-files")
# Never published, whatever the manifest says: git data, links, credentials, temporary and machine files.
NEVER_DIRS = frozenset({".git", "node_modules", "__pycache__", ".venv", "venv", ".worktrees", ".claude"})
NEVER = ("*.pem", "*.key", "*.p12", "*.pfx", "id_rsa*", "id_ed25519*", "*.env", "*secret*", "*token*", "*credential*",
         "*password*", "~$*", "*.tmp", "*.swp", "*.part", "*.pyc", "*.sqlite", "*.sqlite3", "*.db")


class Refused(Exception):
    pass


def load_manifest(path: Path) -> dict:
    """The owner's manifest, checked. Refuses anything that could publish more than the approved folders."""
    try:
        data = json.loads(path.read_text())
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise Refused("manifest missing or unreadable") from exc
    source, dest = Path(str(data.get("source", ""))), Path(str(data.get("destination", "")))
    folders, exclude = data.get("folders"), data.get("exclude", [])
    # "include": optional name patterns such as "*.md". When given, only matching file names are published
    # (the owner's "documents only" choice, 25 December); the never-publish rules still apply on top.
    include = data.get("include", [])
    if not isinstance(include, list) or not all(isinstance(i, str) and i for i in include):
        raise Refused("manifest invalid")
    if (not source.is_absolute() or not dest.is_absolute() or not isinstance(folders, list) or not folders
            or not all(isinstance(f, str) and f for f in folders)
            or not isinstance(exclude, list) or not all(isinstance(e, str) for e in exclude)):
        raise Refused("manifest invalid")
    source, dest = source.resolve(), dest.resolve()
    if not source.is_dir() or not dest.is_dir():
        raise Refused("source or destination folder is missing")
    if source == dest or source in dest.parents or dest in source.parents:
        raise Refused("source and destination overlap")
    probe = dest
    while probe != probe.parent:                      # a git checkout must stay outside the synced store
        if (probe / ".git").exists():
            raise Refused("destination is inside a git checkout")
        probe = probe.parent
    roots = []
    for folder in folders:
        root = (source / folder).resolve()
        if source not in root.parents or not root.is_dir() or root.is_symlink():
            raise Refused("an approved folder is missing or lies outside the source")
        roots.append(root)
    return {"source": source, "destination": dest, "roots": roots, "exclude": tuple(exclude),
            "include": tuple(i.lower() for i in include)}


def skipped(name: str, exclude) -> bool:
    lower = name.lower()
    return (name.startswith(".") or any(fnmatch.fnmatch(lower, p) for p in NEVER)
            or any(fnmatch.fnmatch(name, p) for p in exclude) or any(ord(c) < 32 for c in name) or "\\" in name)


def walk(manifest):
    """(relative path, source file) for every file to publish, and how many were left out."""
    files, left_out = {}, 0
    for root in manifest["roots"]:
        for here, dirs, names in os.walk(root, followlinks=False):
            keep = []
            for d in sorted(dirs):
                full = Path(here) / d
                if d in NEVER_DIRS or skipped(d, manifest["exclude"]) or full.is_symlink() or (full / ".git").exists():
                    left_out += 1
                else:
                    keep.append(d)
            dirs[:] = keep
            for name in sorted(names):
                full = Path(here) / name
                if skipped(name, manifest["exclude"]) or full.is_symlink() or not full.is_file():
                    left_out += 1
                    continue
                wanted = manifest.get("include") or ()
                if wanted and not any(fnmatch.fnmatch(name.lower(), pattern) for pattern in wanted):
                    left_out += 1
                    continue
                if full.stat().st_size > MAX_FILE:
                    left_out += 1
                    continue
                files[full.relative_to(manifest["source"]).as_posix()] = full
    return files, left_out


def same(a: Path, b: Path) -> bool:
    try:
        sa, sb = a.stat(), b.stat()
    except OSError:
        return False
    return sa.st_size == sb.st_size and int(sa.st_mtime) == int(sb.st_mtime)


def allow_store_folders():
    """Let this process open folders the store keeps online-only. macOS only; does nothing elsewhere.

    A job started by launchd may not make macOS fetch an online-only folder, and creating a file inside one then
    fails with EDEADLK, while the same script in a terminal works. The system call below turns that fetching on
    for this process alone. A failure here is ignored: the copy then fails as before and says so.
    """
    if sys.platform != "darwin":
        return
    try:
        import ctypes
        # IOPOL_TYPE_VFS_MATERIALIZE_DATALESS_FILES = 3, IOPOL_SCOPE_PROCESS = 0, ..._ON = 2
        ctypes.CDLL(None, use_errno=True).setiopolicy_np(3, 0, 2)
    except Exception:
        pass


def publish(manifest, *, prune=False, dry_run=False, clock=time.time) -> dict:
    """Copy what changed, then write the marker. Guarantees a file appears in the store folder whole or not at
    all (copy beside, then rename), and that nothing outside the destination is written."""
    files, left_out = walk(manifest)
    dest = manifest["destination"]
    copied = 0
    for rel, src in files.items():
        target = dest / rel
        if dest not in target.resolve().parents:
            raise Refused("a path would leave the destination")
        if same(src, target):
            continue
        copied += 1
        if dry_run:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name("." + target.name + ".publishing")
        try:
            shutil.copy2(src, tmp)
            os.replace(tmp, target)
        except OSError:
            # Leave nothing half-made in the store folder: the copy beside the target is ours to remove.
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise
    extra = []
    for root in manifest["roots"]:
        there = dest / root.relative_to(manifest["source"])
        if there.is_dir():
            for here, _dirs, names in os.walk(there):
                for name in names:
                    full = Path(here) / name
                    rel = full.relative_to(dest).as_posix()
                    if rel not in files and not name.startswith("."):
                        extra.append(full)
    removed = 0
    if prune and not dry_run:
        for full in extra:
            full.unlink()
            removed += 1
    listing = "\n".join("%s\0%d\0%d" % (rel, src.stat().st_size, int(src.stat().st_mtime))
                        for rel, src in sorted(files.items()))
    marker = {"published": clock(), "files": len(files), "digest": hashlib.sha256(listing.encode()).hexdigest()}
    if not dry_run:
        tmp = dest / ("." + MARKER + ".publishing")
        tmp.write_text(json.dumps(marker) + "\n")
        os.replace(tmp, dest / MARKER)
    return {"files": len(files), "copied": copied, "left_out": left_out,
            "no_longer_in_source": len(extra) - removed, "removed": removed, "dry_run": dry_run}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--manifest", default=str(HOME / "manifest.json"))
    parser.add_argument("--dry-run", action="store_true", help="count what would be copied; write nothing")
    parser.add_argument("--prune", action="store_true",
                        help="the owner's choice: remove store files whose source file is gone")
    args = parser.parse_args(argv)
    status = HOME / "status.json"
    started = time.time()
    try:
        allow_store_folders()
        out = publish(load_manifest(Path(args.manifest)), prune=args.prune, dry_run=args.dry_run)
        record = dict(out, ok=True, reason=None)
    except Refused as exc:
        record = {"ok": False, "reason": str(exc)}
    except OSError as exc:
        # The error's name and code only: a path could carry a private file name into a status file or a log.
        code = errno.errorcode.get(exc.errno, str(exc.errno)) if exc.errno else "no code"
        record = {"ok": False, "reason": "copy failed: %s (%s)" % (type(exc).__name__, code)}
    record.update(job="working-files-publish", started=started, finished=time.time())
    if not args.dry_run:
        try:
            HOME.mkdir(parents=True, exist_ok=True)
            tmp = status.with_name(".status.json.tmp")
            tmp.write_text(json.dumps(record) + "\n")
            os.replace(tmp, status)
        except OSError:
            pass
    print("working-files-publish: " + " ".join("%s=%s" % (k, record[k]) for k in sorted(record)
                                               if k not in ("job", "started", "finished")))
    return 0 if record["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
