"""Trusted host supplies sealed Planning snapshots, clock, and max-age.

Off unless MINIMOI_PLANNING_LOOKUP=1. Missing root or max-age fails closed.
The snapshot directory is the synthetic INIT-0035 Harbor equivalent, never
live Planning Studio git.
"""
from __future__ import annotations

import json
import os
import sqlite3
import time
from pathlib import Path

from core.shared_files.broker import Broker, Context
from core.shared_files.dropbox_adapter import AppFolder, Folder
from core.shared_files.host_lookup import Calls
from core.shared_files.planning_host import reader
from core.shared_files.planning_sources import demo
from core.shared_files.receipts import Receipts
from core.shared_files.simulation import SimulatedAppFolder

FLAG = "MINIMOI_PLANNING_LOOKUP"
ROOT_ENV = "MINIMOI_PLANNING_SNAPSHOTS"
AGE_ENV = "MINIMOI_PLANNING_MAX_AGE"
JOURNAL_ENV = "MINIMOI_PLANNING_JOURNAL"
STATE_ENV = "MINIMOI_PLANNING_ADAPTER_STATE"

_adapters = {}
_calls = None


def reset():
    global _adapters, _calls
    _adapters = {}
    _calls = None


def enabled(environ=None):
    env = os.environ if environ is None else environ
    return env.get(FLAG) == "1"


def _root(environ):
    raw = environ.get(ROOT_ENV)
    if not raw:
        raise PermissionError
    root = Path(raw)
    if not root.is_absolute() or root.resolve() != root or not root.is_dir():
        raise PermissionError
    return root


def _max_age(environ):
    raw = environ.get(AGE_ENV)
    if raw is None or raw == "":
        raise PermissionError
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise PermissionError from None
    if value <= 0:
        raise PermissionError
    return value


def kwargs(environ=None):
    """snapshots, clock, and max_age for cos_lookup/mc_lookup. Fail closed."""
    env = os.environ if environ is None else environ
    if env.get(FLAG) != "1":
        raise PermissionError
    return dict(snapshots=reader(_root(env)), clock=time.time, max_age=_max_age(env))


def journal(environ=None):
    global _calls
    env = os.environ if environ is None else environ
    if _calls is not None:
        return _calls
    path = env.get(JOURNAL_ENV)
    if not path:
        raise PermissionError
    parent = Path(path).resolve().parent
    if not parent.is_dir():
        parent.mkdir(parents=True, exist_ok=True)
    _calls = Calls(sqlite3.connect(path, check_same_thread=False))
    return _calls


def adapter(owner, environ=None):
    """Long-lived synthetic App Folder for Resolver._guard. No live Dropbox."""
    owner = str(owner)
    if not owner.strip():
        raise PermissionError
    cached = _adapters.get(owner)
    if cached is not None:
        return cached
    env = os.environ if environ is None else environ
    root = _root(env)
    # The snapshots are sealed and may be mounted read-only. The adapter keeps its own small local state (two SQLite
    # files), so a host can name a separate writable private folder for it. Unset: beside the snapshots, as before.
    state = env.get(STATE_ENV)
    work = (Path(state) if state else root / ".adapter") / owner
    try:
        work.mkdir(parents=True, exist_ok=True)
    except OSError:
        raise PermissionError from None
    folder = Folder("fixture", "App", "dir", "MiniMoi/planning-studio", "Planning")
    src = SimulatedAppFolder(folder)
    broker = Broker(seed=False, owner=owner)
    broker.grant("worker", "Planning", {"read"}, purpose="sync")
    broker.grant("MC", "Planning", {"read"})
    broker.grant("CoS", "Planning", {"read"})
    replica = sqlite3.connect(work / "replica.sqlite", check_same_thread=False)
    witness = sqlite3.connect(work / "witness.sqlite", check_same_thread=False)
    built = AppFolder(
        folder, src, broker, Context("worker", owner, purpose="sync"), replica,
        approved={"Planning": folder}, clock=time.time,
        receipts=Receipts(witness, owner, folder),
    )
    _adapters[owner] = built
    return built


def write_harbor(root, *, checked=None):
    """Write the sealed Harbor snapshots. Host overlay only.

    Existing source files keep their INIT rows. Harbor ids from demo() are
    merged in so a later refresh does not drop harbor-01.
    """
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    now = time.time() if checked is None else checked
    for source, snap in demo().items():
        path = root / (source + ".json")
        harbor = [
            {"id": row.id, "topic": row.topic, "revision": row.revision}
            for row in snap.rows
        ]
        if path.is_file():
            existing = json.loads(path.read_text())
            if type(existing) is not dict or existing.get("source") != source:
                raise ValueError
            by_id = {}
            for row in existing.get("rows") or []:
                if type(row) is dict and row.get("id"):
                    by_id[row["id"]] = row
            for row in harbor:
                by_id[row["id"]] = row
            payload = {
                "source": source,
                "version": existing.get("version") or snap.version,
                "checked": existing["checked"] if "checked" in existing else now,
                "rows": [by_id[key] for key in by_id],
            }
        else:
            payload = {
                "source": snap.source,
                "version": snap.version,
                "checked": now,
                "rows": harbor,
            }
        path.write_text(json.dumps(payload, indent=2) + "\n")
    return root
