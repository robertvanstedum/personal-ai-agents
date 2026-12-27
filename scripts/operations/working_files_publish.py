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
        # Checked part by part before anything is resolved, so the no-links rule covers the approved folder
        # itself and every folder above it, not only what lies inside it.
        parts = Path(folder).parts
        if Path(folder).is_absolute() or not parts or any(part in ("..", ".") for part in parts):
            raise Refused("an approved folder is missing or lies outside the source")
        root = source
        for part in parts:
            root = root / part
            if root.is_symlink():
                raise Refused("an approved folder is a link or lies behind one")
        if not root.is_dir():
            raise Refused("an approved folder is missing or lies outside the source")
        roots.append(root)
    return {"source": source, "destination": dest, "roots": roots, "exclude": tuple(exclude),
            "include": tuple(i.lower() for i in include)}


def skipped(name: str, exclude) -> bool:
    lower = name.lower()
    return (name.startswith(".") or any(fnmatch.fnmatch(lower, p) for p in NEVER)
            or any(fnmatch.fnmatch(name, p) for p in exclude) or any(ord(c) < 32 for c in name) or "\\" in name)


def _unreadable(_error):
    raise Refused("a folder could not be read; nothing was changed")


def walk(manifest):
    """(relative path, source file) for every file to publish, and how many were left out.

    Guarantees the scan is complete or the run stops: a folder that is missing or cannot be read raises, so a
    half-seen source can never be taken for "the owner removed these files" (os.walk on its own skips such a
    folder silently).
    """
    files, left_out = {}, 0
    for root in manifest["roots"]:
        if root.is_symlink() or not root.is_dir():
            raise Refused("an approved folder is missing; nothing was changed")
        for here, dirs, names in os.walk(root, followlinks=False, onerror=_unreadable):
            keep = []
            for d in sorted(dirs):
                full = Path(here) / d
                try:                        # a folder left out by name is never looked into
                    apart = (d in NEVER_DIRS or skipped(d, manifest["exclude"]) or full.is_symlink()
                             or (full / ".git").exists())
                except OSError as exc:      # before Python 3.12 a folder that may not be entered raises here
                    raise Refused("a folder could not be read; nothing was changed") from exc
                if apart:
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
                try:
                    size = full.stat().st_size
                except OSError as exc:
                    raise Refused("a file could not be read; nothing was changed") from exc
                if size > MAX_FILE:
                    left_out += 1
                    continue
                files[full.relative_to(manifest["source"]).as_posix()] = full
    return files, left_out


LEDGER = "published.json"                 # beside the manifest: what this workstation last published, by content


def content_id(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def read_ledger(home: Path) -> dict:
    try:
        data = json.loads((home / LEDGER).read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {}                         # lost or damaged: every file is compared by content again


def write_ledger(home: Path, ledger: dict) -> None:
    home.mkdir(parents=True, exist_ok=True)
    tmp = home / ("." + LEDGER + ".tmp")
    tmp.write_text(json.dumps(ledger, sort_keys=True))
    os.replace(tmp, home / LEDGER)


def source_id(src: Path, seen, now_ns: int) -> tuple:
    """(content id, stamp) of a source file. Reads the file unless it is certainly the one read last time.

    Size and time alone cannot tell a quick edit from no edit: two saves within a second, or an edit whose time
    was set back, look the same. A file is skipped without reading only when its size, its modification time,
    its change time and its file number all match what was recorded, and the record was made more than two
    seconds after that change time. Anything else is read and compared by content.
    """
    st = src.stat()
    stamp = [st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino]
    if (isinstance(seen, dict) and seen.get("stamp") == stamp and isinstance(seen.get("sha"), str)
            and isinstance(seen.get("at"), int) and seen["at"] - max(st.st_mtime_ns, st.st_ctime_ns) > 2_000_000_000):
        return seen["sha"], stamp
    return content_id(src), stamp


def in_store(target: Path, sha: str, size: int, seen, unread=None) -> bool:
    """Whether the store folder already holds this content at this path."""
    try:
        there = target.stat()
    except OSError:
        return False
    if target.is_symlink() or there.st_size != size:
        return False
    if isinstance(seen, dict) and seen.get("sha") == sha and seen.get("stored") == [there.st_size, there.st_mtime_ns]:
        return True                        # the copy this workstation put there, untouched since
    try:
        return content_id(target) == sha   # no record, or the copy changed: compare the content itself
    except OSError:
        if unread is not None:
            unread.append(1)               # counted, never named
        return False                       # cannot be read here (kept online-only): publish it again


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


def store_listing(manifest, files):
    """Store files under the approved folders that the source no longer has. Raises if the store cannot be listed."""
    extra, dest = [], manifest["destination"]
    for root in manifest["roots"]:
        there = dest / root.relative_to(manifest["source"])
        if there.is_dir():
            for here, _dirs, names in os.walk(there, onerror=_unreadable):
                for name in names:
                    full = Path(here) / name
                    if full.relative_to(dest).as_posix() not in files and not name.startswith("."):
                        extra.append(full)
    return extra


def publish(manifest, *, prune=False, dry_run=False, clock=time.time, home=None) -> dict:
    """Copy what changed, then write the marker. A refused file operation carries the step it was in (.step)."""
    at = {"step": "start"}
    try:
        return _publish(manifest, at, prune=prune, dry_run=dry_run, clock=clock, home=home)
    except OSError as exc:
        exc.step = at["step"]
        raise


def _publish(manifest, at, *, prune, dry_run, clock, home) -> dict:
    """The work of publish(); `at` names the step under way, for the failure report.

    Guarantees, in this order: the whole source is scanned and every file's content identified before anything is
    written, so a scan that fails changes nothing (no copy, no removal, no new marker); a file appears in the
    store folder whole or not at all (copy beside, then rename); nothing outside the destination is written; a
    file is removed from the store only with prune, and only after a complete scan of both sides.
    """
    home = HOME if home is None else home
    at["step"] = "scan the source"
    files, left_out = walk(manifest)
    dest = manifest["destination"]
    ledger, now_ns = read_ledger(home), int(clock() * 1e9)
    plan = {}
    for rel, src in files.items():
        target = dest / rel
        if dest not in target.resolve().parents:
            raise Refused("a path would leave the destination")
        try:
            sha, stamp = source_id(src, ledger.get(rel), now_ns)
        except OSError as exc:
            raise Refused("a file could not be read; nothing was changed") from exc
        plan[rel] = (src, target, sha, stamp)
    at["step"] = "list the store folder"
    try:
        extra, listed = store_listing(manifest, files), True
    except (Refused, OSError):
        if prune:
            raise Refused("the store folder could not be listed, so nothing was removed or changed")
        # Not asked to remove anything: count from this workstation's own record instead, and say so.
        extra, listed = [dest / rel for rel in ledger if rel not in files], False
    copied, fresh, unread = 0, {}, []
    try:
        for rel, (src, target, sha, stamp) in plan.items():
            at["step"] = "compare with the store copy"
            if in_store(target, sha, stamp[0], ledger.get(rel), unread):
                there = target.stat()
                fresh[rel] = {"sha": sha, "stamp": stamp, "at": now_ns, "stored": [there.st_size, there.st_mtime_ns]}
                continue
            copied += 1
            if dry_run:
                continue
            at["step"] = "make a folder in the store"
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp = target.with_name("." + target.name + ".publishing")
            try:
                at["step"] = "write a new copy beside the store copy"
                shutil.copy2(src, tmp)
                at["step"] = "read the new copy back"
                if content_id(tmp) != sha:                 # the owner saved again while it was being copied
                    raise Refused("a file changed while it was being copied; the next run takes it")
                at["step"] = "replace the store copy with the new copy"
                os.replace(tmp, target)
            except (OSError, Refused):
                # Leave nothing half-made in the store folder: the copy beside the target is ours to remove.
                try:
                    os.remove(tmp)
                except OSError:
                    pass
                raise
            there = target.stat()
            fresh[rel] = {"sha": sha, "stamp": stamp, "at": now_ns, "stored": [there.st_size, there.st_mtime_ns]}
    finally:
        if not dry_run and fresh:
            # Kept even when a later copy fails, so the next run does not read every file again. Entries for
            # files not reached this run stay as they were.
            try:
                write_ledger(home, dict(ledger, **fresh))
            except OSError:
                pass
    removed = 0
    if prune and not dry_run:
        at["step"] = "remove a store file the source no longer has"
        for full in extra:
            full.unlink()
            removed += 1
        try:
            write_ledger(home, {k: v for k, v in dict(ledger, **fresh).items() if k in files})
        except OSError:
            pass
    # Content identity, not size and time: two different texts of the same length never share a digest.
    listing = "\n".join("%s\0%d\0%s" % (rel, plan[rel][3][0], plan[rel][2]) for rel in sorted(plan))
    marker = {"published": clock(), "files": len(files), "digest": hashlib.sha256(listing.encode()).hexdigest()}
    if not dry_run:
        tmp = dest / ("." + MARKER + ".publishing")
        at["step"] = "write the new marker beside the old one"
        tmp.write_text(json.dumps(marker) + "\n")
        at["step"] = "replace the marker"
        os.replace(tmp, dest / MARKER)
    return {"files": len(files), "copied": copied, "left_out": left_out,
            "no_longer_in_source": len(extra) - removed, "removed": removed, "dry_run": dry_run,
            "store_listed": listed, "store_copies_unreadable": len(unread)}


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
        # The step is one of the fixed phrases in publish(), so it names the operation and still no path.
        record = {"ok": False, "reason": "copy failed at step '%s': %s (%s)"
                                         % (getattr(exc, "step", "start"), type(exc).__name__, code)}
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
