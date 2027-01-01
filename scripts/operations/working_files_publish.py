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

Second route, for a workstation where macOS does not let a background job change files in the store's folder:
give "upload" in place of "destination" and the publisher sends the files to the store over its API:
    "upload": {"consent": "/abs/0600 consent file that may write", "app_key_file": "/abs/0600 file",
               "path": "/MiniMoi/planning-studio"}

A second source (the owner's professional folder, 1 January 2027) has its own manifest in manifest.d/<name>.json beside
the first. Each is published on its own, with its own status-<name>.json: one that fails never stops the other. The
folder "." means the whole source, new folders included. A git checkout inside it is left out unless listed by name:
    {"source": "/abs/professional folder", "folders": [".", "career/a-checkout"], "include": ["*.md", "*.pdf"], ...}

"names_ok": ["..."] lets through papers whose name only holds a word such as "token": exact names the owner's agent has looked
at, never a pattern, and only Word, PDF, Markdown and text files or a folder. Key files stay out whatever it says.
"marker": false is for a folder that is a link in the first source and really lies elsewhere: a third manifest names the
real place and the same store path, and leaves the first one's publish time and file count alone.

Output is counts only: no file name is printed or logged. Standard library only, so the system Python runs it.
"""
from __future__ import annotations

import errno
import argparse
import fnmatch
import hashlib
import json
import os
import re
import shutil
import stat
import sys
import tempfile
import time
from pathlib import Path

MARKER = "_minimoi_publish.json"          # read by the server worker; core/shared_files/working_replica.py
MAX_FILE = 25 * 1024 * 1024
HOME = Path(os.environ.get("MINIMOI_WF_HOME") or Path.home() / "minimoi-runtime" / "working-files")
# Never published, whatever the manifest says: git data, links, credentials, temporary and machine files.
NEVER_DIRS = frozenset({".git", "node_modules", "__pycache__", ".venv", "venv", ".worktrees", ".claude"})
NEVER = ("*.pem", "*.key", "*.p12", "*.pfx", "id_rsa*", "id_ed25519*", "*.env", "*secret*", "*token*", "*credential*",
         "*password*", "~$*", "*.tmp", "*.swp", "*.part", "*.pyc", "*.sqlite", "*.sqlite3", "*.db")
WORDS = ("*secret*", "*token*", "*credential*", "*password*")       # the part of NEVER that "names_ok" may answer
PAPERS = (".md", ".docx", ".pdf", ".txt")


class Refused(Exception):
    pass


def load_manifest(path: Path) -> dict:
    """The owner's manifest, checked. Refuses anything that could publish more than the approved folders."""
    try:
        data = json.loads(path.read_text())
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise Refused("manifest missing or unreadable") from exc
    upload = data.get("upload")
    if upload is not None:
        upload = _upload_settings(upload)
        if "destination" in data:
            raise Refused("manifest invalid: give a destination folder or an upload, not both")
    source, dest = Path(str(data.get("source", ""))), Path(str(data.get("destination", "") or "/"))
    folders, exclude = data.get("folders"), data.get("exclude", [])
    # "include": optional name patterns such as "*.md". When given, only matching file names are published
    # (the owner's "documents only" choice, 25 December); the never-publish rules still apply on top.
    include = data.get("include", [])
    names_ok = data.get("names_ok", [])
    if (not isinstance(names_ok, list) or not all(isinstance(n, str) and n and not set(n) & set("*?[]/") for n in names_ok)
            or any(Path(n).suffix and Path(n).suffix.lower() not in PAPERS for n in names_ok)):
        raise Refused("manifest invalid: names_ok takes exact names of papers")
    marker = data.get("marker", True)
    if not isinstance(marker, bool) or (not marker and upload is None):
        raise Refused("manifest invalid: marker false needs an upload")
    if not isinstance(include, list) or not all(isinstance(i, str) and i for i in include):
        raise Refused("manifest invalid")
    if (not source.is_absolute() or not dest.is_absolute() or not isinstance(folders, list) or not folders
            or not all(isinstance(f, str) and f for f in folders)
            or not isinstance(exclude, list) or not all(isinstance(e, str) for e in exclude)):
        raise Refused("manifest invalid")
    source, dest = source.resolve(), (None if upload else dest.resolve())
    if not source.is_dir() or (dest is not None and not dest.is_dir()):
        raise Refused("source or destination folder is missing")
    if dest is not None and (source == dest or source in dest.parents or dest in source.parents):
        raise Refused("source and destination overlap")
    probe = dest if dest is not None else Path("/")
    while probe != probe.parent:                      # a git checkout must stay outside the synced store
        if (probe / ".git").exists():
            raise Refused("destination is inside a git checkout")
        probe = probe.parent
    roots = []
    for folder in folders:
        # Checked part by part before anything is resolved, so the no-links rule covers the approved folder
        # itself and every folder above it, not only what lies inside it.
        parts = Path(folder).parts
        if folder == ".":                             # the whole source: the owner's choice, written out
            roots.append(source)
            continue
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
            "include": tuple(i.lower() for i in include), "upload": upload, "marker": marker, "names_ok": frozenset(names_ok)}


def _upload_settings(value) -> dict:
    """The manifest's "upload" block, checked: where the consent and the app key are kept, and the store path."""
    if not isinstance(value, dict) or set(value) != {"consent", "app_key_file", "path"}:
        raise Refused("manifest invalid: upload needs consent, app_key_file and path")
    consent, key, path = Path(str(value["consent"])), Path(str(value["app_key_file"])), value["path"]
    if (not consent.is_absolute() or not key.is_absolute() or not isinstance(path, str)
            or not path.startswith("/") or path.endswith("/") or "//" in path or ".." in path.split("/")):
        raise Refused("manifest invalid: upload needs consent, app_key_file and path")
    return {"consent": consent, "app_key_file": key, "path": path}


def skipped(name: str, exclude, names_ok=frozenset()) -> bool:
    lower, never = name.lower(), NEVER
    if name in names_ok:
        never = tuple(p for p in NEVER if p not in WORDS)
    return (name.startswith(".") or any(fnmatch.fnmatch(lower, p) for p in never)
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
                    apart = (d in NEVER_DIRS or skipped(d, manifest["exclude"], manifest["names_ok"]) or full.is_symlink()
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
                if skipped(name, manifest["exclude"], manifest["names_ok"]) or full.is_symlink() or not full.is_file():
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


# ---------------------------------------------------------------------------------------------------------------
# Upload route (manifest "upload"): the publisher sends files to the store over the store's own API and never
# touches the store's folder on the workstation. For a workstation where macOS does not let a background job
# change files in that folder. Needs a consent that may write, kept in its own 0600 file.
# ---------------------------------------------------------------------------------------------------------------
STORE_API, STORE_CONTENT = "https://api.dropboxapi.com/2/", "https://content.dropboxapi.com/2/"
STORE_TOKEN = "https://api.dropboxapi.com/oauth2/token"
STORE_HOSTS = ("https://api.dropboxapi.com/", "https://content.dropboxapi.com/")
BLOCK = 4 * 1024 * 1024
# The only words a failure may carry from the store's answer. Anything else the store says is reported as "other",
# because its error text can quote a path.
STORE_REASONS = ("not_found", "conflict", "insufficient_space", "no_write_permission", "disallowed_name",
                 "malformed_path", "too_many_write_operations", "too_many_requests", "expired_access_token",
                 "invalid_access_token", "missing_scope", "payload_too_large", "restricted_content")


CONTENT_HASH = re.compile(r"[0-9a-f]{64}")


def store_hash(data: bytes) -> str:
    """The store's content hash of these bytes (see both_ids)."""
    blocks = hashlib.sha256()
    for start in range(0, len(data), BLOCK):
        blocks.update(hashlib.sha256(data[start:start + BLOCK]).digest())
    return blocks.hexdigest()


class StoreError(OSError):
    """A refused or failed call to the store. Carries a fixed step name and a fixed reason, never a path."""

    def __init__(self, step, why):
        super().__init__(why)
        self.step, self.why = step, why


def both_ids(path: Path):
    """(sha256, the store's own content hash) of a file, in one read.

    The store's hash is the sha256 of the concatenated sha256 digests of the file's 4 MiB blocks; the store
    returns it for every file it lists, so equal content is known without downloading anything.
    """
    whole, blocks = hashlib.sha256(), hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(BLOCK), b""):
            whole.update(chunk)
            blocks.update(hashlib.sha256(chunk).digest())
    return whole.hexdigest(), blocks.hexdigest()


def _opener():
    """An opener that follows no redirect: a redirect is a failure, and no second request is made."""
    import urllib.request

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *_args, **_kwargs):
            raise StoreError("reach the store", "redirect refused")
    return urllib.request.build_opener(NoRedirect)


def _send(url, headers, body, *, hosts=STORE_HOSTS):
    """(status, body bytes, Retry-After). The request goes to one of the store's two API hosts or is not made,
    and a redirect is refused, so no other host is ever asked."""
    import urllib.error
    import urllib.request
    if not url.startswith(hosts):
        raise StoreError("reach the store", "host refused")
    request = urllib.request.Request(url, data=body, method="POST", headers=headers)
    try:
        with _opener().open(request, timeout=60) as response:
            return response.status, response.read(), None
    except StoreError:
        raise
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()[:2000], exc.headers.get("Retry-After")
    except (urllib.error.URLError, OSError) as exc:
        raise StoreError("reach the store", "unreachable") from exc


def _private_file(path: Path) -> str:
    """The text of a file that is a regular file, not a link, with mode exactly 0600. Anything else is refused."""
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600:
            raise Refused("the consent or app key file must be a regular file with mode 0600")
        return path.read_text()
    except (OSError, UnicodeError) as exc:
        raise Refused("the consent or app key file must be a regular file with mode 0600") from exc


def _write_private(path: Path, text: str):
    """Replace a 0600 file by a new one made beside it: created exclusively, private from its first byte."""
    handle, name = tempfile.mkstemp(prefix="." + path.name + ".", dir=str(path.parent))
    try:
        os.fchmod(handle, 0o600)
        with os.fdopen(handle, "w") as out:
            out.write(text)
        if stat.S_IMODE(os.lstat(name).st_mode) != 0o600:
            raise Refused("the renewed consent could not be kept private")
        os.replace(name, path)
    except BaseException:
        try:
            os.remove(name)
        except OSError:
            pass
        raise


class Store:
    def __init__(self, settings, *, send=None, clock=time.time, sleep=time.sleep):
        self.settings, self.send, self.clock, self.sleep = settings, send or _send, clock, sleep
        self.base, self.token = settings["path"], None

    def ready(self):
        """Both private files are checked and the consent renewed if due, before the first request to the store.

        A dry run comes through here too, so a dry run may renew the consent file on the workstation.
        """
        try:
            record = json.loads(_private_file(self.settings["consent"]))
            refresh, expires = record["refresh_token"], int(record.get("expires_at") or 0)
            if not isinstance(refresh, str) or not refresh:
                raise ValueError
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise Refused("the consent file is not usable") from exc
        key = _private_file(self.settings["app_key_file"]).strip()
        if not key or "\n" in key:
            raise Refused("the app key file is not usable")
        if expires <= self.clock() + 120:
            from urllib.parse import urlencode
            status, body, _ = self.send(STORE_TOKEN, {"Content-Type": "application/x-www-form-urlencoded"},
                                        urlencode({"grant_type": "refresh_token", "refresh_token": refresh,
                                                   "client_id": key}).encode())
            if status != 200:
                raise StoreError("renew the consent", "HTTP %d" % status)
            # Checked in full before the consent file is touched: a text token and a lifetime worth using. An
            # answer that fails this leaves the file's bytes as they were and no request is made to the store.
            try:
                fresh = json.loads(body)
                token, lifetime = fresh["access_token"], fresh["expires_in"]
                usable = (isinstance(token, str) and token.strip() == token and token != ""
                          and type(lifetime) is int and lifetime >= 60)
            except (ValueError, KeyError, TypeError, UnicodeError) as exc:
                raise StoreError("renew the consent", "malformed answer") from exc
            if not usable:
                raise StoreError("renew the consent", "malformed answer")
            record = dict(record, access_token=token, expires_at=int(self.clock()) + lifetime)
            _write_private(self.settings["consent"], json.dumps(record))
        if not isinstance(record.get("access_token"), str) or not record["access_token"]:
            raise Refused("the consent file is not usable")
        self.token = record["access_token"]

    def _call(self, step, url, headers, body, *, missing_ok=False):
        if self.token is None:
            self.ready()
        headers = dict(headers, Authorization="Bearer " + self.token)
        for attempt in (1, 2, 3):
            try:
                status, answer, wait = self.send(url, headers, body)
            except StoreError as exc:
                # A line that drops for a moment must not end a long first upload. Every call here may be sent twice:
                # a listing, or a file written whole over the same path.
                if exc.why != "unreachable" or attempt == 3 or url.endswith("files/delete_v2"):
                    raise
                self.sleep(5 * attempt)
                continue
            if status == 429 and attempt < 3:                      # the store asks for a pause
                try:
                    pause = float(wait or 2)
                except (TypeError, ValueError):
                    pause = 2.0
                self.sleep(min(max(pause, 0.0), 30))
                continue
            break
        if status == 200:
            try:
                data = json.loads(answer or b"{}")
            except (ValueError, UnicodeError) as exc:
                raise StoreError(step, "malformed answer") from exc
            if not isinstance(data, dict):
                raise StoreError(step, "malformed answer")
            return data
        reason, problem = "other", None
        try:
            problem = json.loads(answer)
            parts = str(problem.get("error_summary", "")).split("/")
            reason = next((known for known in STORE_REASONS if known in parts), "other")
        except (ValueError, UnicodeError, AttributeError):
            problem = None
        # The decision "the store path does not exist yet" is taken from the store's structured error and from
        # nothing else, and only when it says exactly that. `reason` above is a label for the log: it is never
        # used to decide anything, because a summary can hold several words.
        if (missing_ok and status == 409 and isinstance(problem, dict)
                and problem.get("error") == {".tag": "path", "path": {".tag": "not_found"}}):
            return None
        raise StoreError(step, "HTTP %d %s" % (status, reason))

    def listing(self) -> dict:
        """{relative path, lower case: (relative path as stored, store content hash)} for every file there.

        Complete or it raises: every page is read and checked here, before the caller changes anything, and a page
        or a file entry that is not in the expected shape (a content hash that is not 64 hex digits included)
        stops the run.
        """
        found, step, json_head = {}, "list the store", {"Content-Type": "application/json"}
        page = self._call(step, STORE_API + "files/list_folder", json_head, json.dumps(
            {"path": self.base, "recursive": True, "include_deleted": False, "limit": 2000}).encode(), missing_ok=True)
        while page is not None:
            entries, more = page.get("entries"), page.get("has_more")
            if not isinstance(entries, list) or not isinstance(more, bool):
                raise StoreError(step, "incomplete listing")
            for entry in entries:
                if not isinstance(entry, dict) or entry.get(".tag") not in ("file", "folder", "deleted"):
                    raise StoreError(step, "incomplete listing")
                if entry[".tag"] != "file":
                    continue
                shown, content = entry.get("path_display"), entry.get("content_hash")
                if (not isinstance(shown, str) or not isinstance(content, str)
                        or not CONTENT_HASH.fullmatch(content)
                        or not shown.lower().startswith(self.base.lower() + "/")):
                    raise StoreError(step, "incomplete listing")
                rel = shown[len(self.base) + 1:]
                found[rel.lower()] = (rel, content)
            if not more:
                break
            cursor = page.get("cursor")
            if not isinstance(cursor, str) or not cursor:
                raise StoreError(step, "incomplete listing")
            page = self._call(step, STORE_API + "files/list_folder/continue", json_head,
                              json.dumps({"cursor": cursor}).encode())
        return found

    def put(self, rel: str, data: bytes, modified: float, step="upload a file"):
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(modified))
        arg = {"path": self.base + "/" + rel, "mode": "overwrite", "mute": True, "client_modified": stamp}
        answer = self._call(step, STORE_CONTENT + "files/upload",
                            {"Content-Type": "application/octet-stream",
                             "Dropbox-API-Arg": json.dumps(arg, ensure_ascii=True)}, data)
        # Every upload, the marker included, counts only when the store answers with the hash of these bytes.
        if answer.get("content_hash") != store_hash(data):
            raise StoreError(step, "the store did not confirm the content")
        return answer

    def remove(self, rel: str):
        self._call("remove a store file the source no longer has", STORE_API + "files/delete_v2",
                   {"Content-Type": "application/json"}, json.dumps({"path": self.base + "/" + rel}).encode())


def _approved(manifest):
    """The approved folders as lower-case store paths ending in "/", so "harbor" never covers "harbor-2". The whole
    source is "", which covers everything under this manifest's own store path."""
    return tuple("" if root == manifest["source"] else root.relative_to(manifest["source"]).as_posix().lower() + "/"
                 for root in manifest["roots"])


def known_ids(src: Path, seen, now_ns: int) -> tuple:
    """(sha256, the store's hash, stamp), read from the file unless it is certainly the one read last time.

    The same rule as source_id(). A whole folder of Word and PDF files is too much to read again every minute.
    """
    st = src.stat()
    stamp = [st.st_size, st.st_mtime_ns, st.st_ctime_ns, st.st_ino]
    if (isinstance(seen, dict) and seen.get("stamp") == stamp and isinstance(seen.get("at"), int)
            and isinstance(seen.get("sha"), str) and isinstance(seen.get("store"), str)
            and seen["at"] - max(st.st_mtime_ns, st.st_ctime_ns) > 2_000_000_000):
        return seen["sha"], seen["store"], stamp
    sha, store = both_ids(src)
    return sha, store, stamp


def publish_upload(manifest, *, prune=False, dry_run=False, clock=time.time, store=None, home=None) -> dict:
    """The same guarantees as publish(), over the store's API.

    The whole source is scanned and every file's content identified first, the two private files are checked, then
    the store is listed; if any of that fails nothing is changed. A file is uploaded only when the store's content
    hash differs from the source's. The workstation's record only saves reading an untouched file again. Removal only with prune, and only
    of files inside an approved folder: what the store holds elsewhere under the same path is never compared and
    never removed. The marker goes last and signals a complete run, and the run reports success only when the
    store has confirmed the marker's content; files uploaded before a later failure stay.
    """
    files, left_out = walk(manifest)
    home = HOME if home is None else home
    record, now_ns, plan, fresh = read_ledger(home), int(time.time() * 1e9), {}, {}
    for rel, src in files.items():
        try:
            sha, block_hash, stamp = known_ids(src, record.get(rel), now_ns)
        except OSError as exc:
            raise Refused("a file could not be read; nothing was changed") from exc
        plan[rel] = (src, sha, block_hash, stamp[0], stamp[1] / 1e9)
        fresh[rel] = {"sha": sha, "store": block_hash, "stamp": stamp, "at": now_ns}
    if not dry_run:
        # An unchanged entry keeps its first time, so a quiet minute writes nothing.
        fresh = {rel: (record[rel] if isinstance(record.get(rel), dict)
                       and {**record[rel], "at": now_ns} == row
                       and record[rel]["at"] - max(row["stamp"][1:3]) > 2_000_000_000 else row)
                 for rel, row in fresh.items()}
        if fresh != record:
            try:
                write_ledger(home, fresh)
            except OSError:
                pass
    ours = {rel.lower() for rel in plan}
    if len(ours) != len(plan):
        raise Refused("two files differ only by upper and lower case; the store cannot hold both")
    store = store or Store(manifest["upload"], clock=clock)
    store.ready()
    there = store.listing()
    inside = _approved(manifest)
    extra = [shown for low, (shown, _hash) in there.items()
             if low not in ours and low != MARKER.lower() and low.startswith(inside) and not shown.rsplit("/", 1)[-1].startswith(".")]
    copied = 0
    for rel, (src, sha, block_hash, size, mtime) in plan.items():
        if there.get(rel.lower(), (None, None))[1] == block_hash:
            continue
        copied += 1
        if dry_run:
            continue
        try:
            data = src.read_bytes()
        except OSError as exc:
            raise Refused("a file could not be read while publishing; the next run takes it") from exc
        if hashlib.sha256(data).hexdigest() != sha:                 # the owner saved again in between
            raise Refused("a file changed while it was being published; the next run takes it")
        store.put(rel, data, mtime)
    removed = 0
    if prune and not dry_run:
        for rel in extra:
            store.remove(rel)
            removed += 1
    listing = "\n".join("%s\0%d\0%s" % (rel, plan[rel][3], plan[rel][1]) for rel in sorted(plan))
    marker = {"published": clock(), "files": len(files), "digest": hashlib.sha256(listing.encode()).hexdigest()}
    if not dry_run and manifest["marker"]:
        store.put(MARKER, (json.dumps(marker) + "\n").encode(), clock(), step="upload the marker")
    return {"files": len(files), "copied": copied, "left_out": left_out,
            "no_longer_in_source": len(extra) - removed, "removed": removed, "dry_run": dry_run,
            "store_listed": True, "store_copies_unreadable": 0, "route": "upload"}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--manifest", default=str(HOME / "manifest.json"))
    parser.add_argument("--dry-run", action="store_true", help="count what would be copied; write nothing")
    parser.add_argument("--prune", action="store_true",
                        help="the owner's choice: remove store files whose source file is gone")
    args = parser.parse_args(argv)
    allow_store_folders()
    first, code = Path(args.manifest), 0
    if first != HOME / "manifest.json":               # one manifest named by hand: that one only
        named = first.parent == HOME / "manifest.d"
        return _one(first, args, *((HOME / first.stem, "-" + first.stem) if named else (HOME, "")))
    code = _one(first, args, HOME, "")
    for more in sorted((HOME / "manifest.d").glob("*.json")):
        code = _one(more, args, HOME / more.stem, "-" + more.stem) or code
    return code


def _one(path: Path, args, home: Path, label: str) -> int:
    """Publish one manifest and leave its own status. ``home`` keeps its record of what was read."""
    status = HOME / ("status%s.json" % label)
    started = time.time()
    try:
        manifest = load_manifest(path)
        out = (publish_upload if manifest["upload"] else publish)(manifest, prune=args.prune, dry_run=args.dry_run,
                                                                 home=home)
        record = dict(out, ok=True, reason=None)
    except Refused as exc:
        record = {"ok": False, "reason": str(exc)}
    except StoreError as exc:
        record = {"ok": False, "reason": "upload failed at step '%s': %s" % (exc.step, exc.why)}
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
            tmp = status.with_name("." + status.name + ".tmp")
            tmp.write_text(json.dumps(record) + "\n")
            os.replace(tmp, status)
        except OSError:
            pass
    print("working-files-publish%s: " % label + " ".join("%s=%s" % (k, record[k]) for k in sorted(record)
                                               if k not in ("job", "started", "finished")))
    return 0 if record["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
