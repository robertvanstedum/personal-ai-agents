"""German session dates, sequences and publication for INIT-2026-0036 Language.

Use append_session or hold session_lock while appending. next_session_id alone reserves nothing.
"""
from contextlib import contextmanager
from datetime import datetime
import fcntl
import json
import os
from pathlib import Path
import re
import secrets


def validate_session_date(date_str: str) -> str:
    """Validate a calendar date before it is used in any session or lesson path."""
    message = "Session date must be a real calendar date in YYYY-MM-DD format."
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", date_str):
        raise ValueError(message)
    try:
        datetime.strptime(date_str, "%Y-%m-%d")
    except ValueError as error:
        raise ValueError(message) from error

    return date_str


def next_session_id(date_str: str, sessions_dir: Path) -> str:
    """Return date_NNN using the highest numeric suffix, with three digits minimum."""
    validate_session_date(date_str)
    pattern = re.compile(re.escape(date_str) + r"_([0-9]+)")
    highest = 0
    for path in sessions_dir.glob(f"{date_str}_*.json"):
        match = pattern.fullmatch(path.stem)
        if match:
            highest = max(highest, int(match.group(1)))
    return f"{date_str}_{highest + 1:03d}"


def session_sort_key(path: Path) -> tuple[str, int, str]:
    """Order date_NNN sessions numerically, with deterministic legacy-name fallback.

    Does not read or rename files. Date ordering remains lexical for ISO dates;
    nonconforming names keep their full filename as their primary sort key.
    """
    match = re.fullmatch(r"([0-9]{4}-[0-9]{2}-[0-9]{2}_)([0-9]+)", path.stem)
    if match:
        return match.group(1), int(match.group(2)), path.name
    return path.name, -1, path.name


@contextmanager
def session_lock(folder: Path):
    """Lock the whole sequence. The standalone importer must work without the application package."""
    folder.mkdir(parents=True, exist_ok=True)
    fd = os.open(folder / ".sessions.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def append_locked(folder: Path, data: dict, *, prefix: str = "session_", mode: int = 0o600) -> Path:
    """Allocate under the caller's lock and publish a complete new file without replacing an old one."""
    stem = next_session_id(data["date"], folder)
    path = folder / f"{stem}.json"
    data["session_id"] = prefix + stem
    tmp = folder / f".session-{secrets.token_hex(8)}"
    fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(data, out, ensure_ascii=False, indent=2, allow_nan=False)
            out.flush()
            os.fsync(out.fileno())
        os.link(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
    directory = os.open(folder, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    return path


def append_session(folder: Path, data: dict, *, prefix: str = "session_", mode: int = 0o600) -> Path:
    """Serialize numbering and publication with partner sessions. No provider call holds this lock."""
    validate_session_date(data["date"])
    with session_lock(folder):
        return append_locked(folder, data, prefix=prefix, mode=mode)
