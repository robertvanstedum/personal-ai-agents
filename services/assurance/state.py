"""Durable private run state. One writer. Atomic replace. Replay set is stored."""

import fcntl
import json
import os
import time
from pathlib import Path

from .errors import ResumeError, WriterBusy

WAIT_S = 5.0


def run_dir(state_dir, run_id):
    return Path(state_dir) / run_id


def _state_path(directory):
    return Path(directory) / "state.json"


def _lock_path(directory):
    return Path(directory) / "run.lock"


def acquire_lock(directory, wait=False, timeout=None):
    Path(directory).mkdir(parents=True, exist_ok=True)
    handle = open(_lock_path(directory), "a+b")
    try:
        if wait:
            limit = WAIT_S if timeout is None else timeout
            deadline = time.monotonic() + limit
            while True:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError as exc:
                    if time.monotonic() >= deadline:
                        handle.close()
                        raise WriterBusy("writer_busy", "another process holds this run") from exc
                    time.sleep(0.01)
        else:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        handle.close()
        raise WriterBusy("writer_busy", "another process holds this run") from exc
    handle.seek(0)
    handle.truncate(0)
    handle.write(str(os.getpid()).encode("ascii"))
    handle.flush()
    os.fsync(handle.fileno())
    return handle


def release_lock(handle):
    if handle is None:
        return
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()


def atomic_write_json(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    payload = json.dumps(obj, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
    with open(tmp, "w", encoding="utf-8") as handle:
        handle.write(payload)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)
    directory = os.open(str(path.parent), os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def load_state(directory):
    path = _state_path(directory)
    if not path.is_file():
        raise ResumeError("missing_state", "run state is not present", {"path": str(path)})
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def save_state(directory, obj):
    atomic_write_json(_state_path(directory), obj)


def save_case_copy(directory, raw):
    path = Path(directory) / "case.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    with open(tmp, "wb") as handle:
        handle.write(raw)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


def load_case_copy(directory):
    path = Path(directory) / "case.json"
    with open(path, "rb") as handle:
        return handle.read()
