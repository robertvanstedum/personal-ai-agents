"""Tutor JSON transactions for INIT-2026-0036 Language, shared by native and partner writers."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import stat
import tempfile


@contextmanager
def session_lock(folder: Path, name: str, *, hidden=True):
    """Serialize cooperating local writers across replacement. Never lock across a tutor call."""
    folder.mkdir(parents=True, exist_ok=True)
    # Lock a stable inode. A lock on the JSON file disappears on replacement.
    # The shared Portuguese page writer uses a visible .json.lock sidecar.
    sidecar = f".{name}.lock" if hidden else f"{name}.lock"
    fd = os.open(folder / sidecar, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def read_document(path: Path) -> dict:
    """Read a complete JSON object. Missing or damaged history is never an empty success."""
    if path.is_symlink():
        raise ValueError("Linked session history")
    with path.open(encoding="utf-8") as src:
        data = json.load(src)
    if not isinstance(data, dict):
        raise ValueError("Invalid session history")
    return data


def write_document(path: Path, data: dict, *, mode: int | None = 0o600):
    """Publish a JSON document atomically under the caller's session lock. Private to this account by default.

    ``mode=None`` rewrites an existing file and leaves its readers as they are.
    """
    if mode is None:
        mode = stat.S_IMODE(path.stat().st_mode)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".session-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            os.fchmod(out.fileno(), mode)
            json.dump(data, out, ensure_ascii=False, indent=2, allow_nan=False)
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        Path(tmp).unlink(missing_ok=True)
