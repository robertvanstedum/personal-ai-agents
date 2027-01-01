"""Regular-file reads, never_copy, symlink refusal, atomic publish, disk floor."""
from __future__ import annotations

import errno
import fnmatch
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
from pathlib import Path

from core.grok_build_capture.codes import (
    DISK_LOW,
    NEVER_COPY,
    NOT_REGULAR,
    READ_FAILED,
    SYMLINK_ESCAPE,
    UNSTABLE,
)
from core.grok_build_capture.limits import LimitError, check_line, check_source_size

FILE_MODE, DIR_MODE = 0o600, 0o700


class FsError(OSError):
    def __init__(self, code: str):
        self.code = code
        super().__init__(code)


def glob_match(pattern: str, path: str) -> bool:
    """Match a glob where ``**`` spans path segments and ``*`` stays inside one."""
    parts, out, i = pattern, [], 0
    while i < len(parts):
        if parts[i:i + 3] == "**/":
            out.append("(?:.*/)?")
            i += 3
        elif parts[i:i + 2] == "**":
            out.append(".*")
            i += 2
        elif parts[i] == "*":
            out.append("[^/]*")
            i += 1
        elif parts[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(parts[i]))
            i += 1
    return re.fullmatch("".join(out), path) is not None


def never_copied(rel: str, entries: tuple[str, ...]) -> bool:
    """True when ``rel`` must not be opened. Applied to the relative path before any open."""
    rel = rel.replace("\\", "/").lstrip("./")
    parts = [p for p in rel.split("/") if p]
    name = parts[-1] if parts else rel
    for entry in entries:
        e = entry.strip().strip("/")
        if not e:
            continue
        if rel == e or rel.startswith(e + "/") or ("/" not in e and e in parts):
            return True
        if glob_match(e, rel) or glob_match(e, name) or fnmatch.fnmatch(name, e):
            return True
        lowered = name.lower()
        token = e.replace("*", "").lower()
        if token and token in lowered and any(ch in e for ch in "*?"):
            if fnmatch.fnmatch(lowered, e.lower()) or glob_match(e.lower(), lowered):
                return True
    return False


def ensure_dir(path: Path) -> None:
    missing, probe = [], Path(path)
    while not probe.exists() and probe != probe.parent:
        missing.append(probe)
        probe = probe.parent
    for folder in reversed(missing):
        try:
            os.mkdir(folder, DIR_MODE)
        except FileExistsError:
            pass
        os.chmod(folder, DIR_MODE)


def check_headroom(path: Path, min_free_bytes: int | None) -> str | None:
    probe = Path(path)
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    try:
        usage = shutil.disk_usage(probe)
    except OSError:
        return DISK_LOW
    if min_free_bytes is not None and usage.free < min_free_bytes:
        return DISK_LOW
    return None


def _is_under(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def inspect_regular(path: Path, root: Path) -> os.stat_result:
    """lstat ``path``. Refuse symlinks, non-regular files, and any escape from ``root``."""
    root = root.resolve()
    try:
        st = path.lstat()
    except OSError as exc:
        raise FsError(READ_FAILED) from exc
    if stat.S_ISLNK(st.st_mode):
        raise FsError(SYMLINK_ESCAPE)
    if not stat.S_ISREG(st.st_mode):
        raise FsError(NOT_REGULAR)
    try:
        resolved = path.resolve()
    except OSError as exc:
        raise FsError(SYMLINK_ESCAPE) from exc
    if not _is_under(resolved, root):
        raise FsError(SYMLINK_ESCAPE)
    # Refuse a symlink anywhere between the file and the resolved root. Platform
    # prefixes such as macOS /var -> /private/var sit above the root and are not escapes.
    cursor = path if path.is_absolute() else path.resolve()
    try:
        cursor = Path(os.path.abspath(path))
    except OSError as exc:
        raise FsError(READ_FAILED) from exc
    root_abs = Path(os.path.abspath(root))
    while True:
        try:
            pst = cursor.lstat()
        except OSError as exc:
            raise FsError(READ_FAILED) from exc
        if stat.S_ISLNK(pst.st_mode):
            target = cursor.resolve()
            if cursor == path or (not _is_under(target, root) and target != root):
                raise FsError(SYMLINK_ESCAPE)
        if cursor == root or cursor == root_abs or cursor == cursor.parent:
            break
        try:
            if cursor.resolve() == root:
                break
        except OSError:
            pass
        cursor = cursor.parent
    return st


def walk_regular(root: Path, never_copy: tuple[str, ...]) -> list[tuple[str, Path, os.stat_result | None, str | None]]:
    """Yield relative paths under ``root``. never_copy paths are listed with a skip code and are not opened.

    Symlink directories are not entered. A symlink file is reported as ``symlink_escape`` and is not followed.
    """
    found: list[tuple[str, Path, os.stat_result | None, str | None]] = []
    if not root.is_dir() or root.is_symlink():
        return found
    root_resolved = root.resolve()
    for base, dirs, files in os.walk(root, followlinks=False):
        base_path = Path(base)
        kept = []
        for name in sorted(dirs):
            child = base_path / name
            rel = child.relative_to(root).as_posix()
            if never_copied(rel, never_copy) or never_copied(rel + "/x", never_copy):
                found.append((rel, child, None, NEVER_COPY))
                continue
            try:
                st = child.lstat()
            except OSError:
                continue
            if stat.S_ISLNK(st.st_mode):
                found.append((rel, child, None, SYMLINK_ESCAPE))
                continue
            if not _is_under(child.resolve(), root_resolved) and child.resolve() != root_resolved:
                found.append((rel, child, None, SYMLINK_ESCAPE))
                continue
            kept.append(name)
        dirs[:] = kept
        for name in sorted(files):
            path = base_path / name
            rel = path.relative_to(root).as_posix()
            if never_copied(rel, never_copy):
                found.append((rel, path, None, NEVER_COPY))
                continue
            try:
                st = path.lstat()
            except OSError:
                found.append((rel, path, None, READ_FAILED))
                continue
            if stat.S_ISLNK(st.st_mode):
                found.append((rel, path, None, SYMLINK_ESCAPE))
                continue
            if not stat.S_ISREG(st.st_mode):
                found.append((rel, path, None, NOT_REGULAR))
                continue
            try:
                resolved = path.resolve()
            except OSError:
                found.append((rel, path, None, SYMLINK_ESCAPE))
                continue
            if not _is_under(resolved, root_resolved):
                found.append((rel, path, None, SYMLINK_ESCAPE))
                continue
            found.append((rel, path, st, None))
    return found


def read_stable(path: Path, root: Path, *, ceiling: int, line_limit: int | None = None,
                jsonl: bool = False) -> tuple[bytes, str, os.stat_result]:
    """Read a regular file after never_copy. Size/mtime change during the read is ``unstable``.

    never_copy must already have been applied by the caller. This function still refuses
    to follow a symlink.
    """
    before = inspect_regular(path, root)
    check_source_size(before.st_size, ceiling)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(path, flags)
    except OSError as exc:
        code = SYMLINK_ESCAPE if exc.errno in (errno.ELOOP, errno.EMLINK) else READ_FAILED
        raise FsError(code) from exc
    try:
        chunks, total = [], 0
        while True:
            piece = os.read(fd, 1 << 20)
            if not piece:
                break
            total += len(piece)
            if total > ceiling:
                raise LimitError("source_over_ceiling")
            chunks.append(piece)
        data = b"".join(chunks)
    finally:
        os.close(fd)
    after = inspect_regular(path, root)
    if after.st_size != before.st_size or after.st_mtime_ns != before.st_mtime_ns or after.st_size != len(data):
        raise FsError(UNSTABLE)
    if jsonl and line_limit is not None:
        for raw in data.splitlines(keepends=True):
            check_line(len(raw), line_limit)
    digest = hashlib.sha256(data).hexdigest()
    return data, digest, after


def write_atomic(path: Path, data: bytes) -> None:
    ensure_dir(path.parent)
    fd, name = tempfile.mkstemp(prefix=f".{path.name}.tmp-", dir=path.parent)
    tmp = Path(name)
    try:
        os.write(fd, data)
        os.fsync(fd)
        os.close(fd)
        fd = -1
        os.chmod(tmp, FILE_MODE)
        os.replace(tmp, path)
        os.chmod(path, FILE_MODE)
        dir_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    finally:
        if fd >= 0:
            os.close(fd)
        tmp.unlink(missing_ok=True)


def write_json(path: Path, doc: object) -> None:
    write_atomic(path, (json.dumps(doc, ensure_ascii=False, sort_keys=True, indent=1) + "\n").encode("utf-8"))


def read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return default
