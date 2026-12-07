"""Notice what changed in the watched planning files since a partner last looked (plan need 1).

The planning mirror is a read-only copy of the private planning repository, refreshed every five minutes. This reads it and never
writes to it. Each partner keeps its own "last seen" record, so one partner reading does not hide a change from the other.

Two steps, so a note that failed to send is reported again tomorrow:
  ``observe``      read the files and compare with the partner's last record; changes nothing on disk.
  ``acknowledge``  write the new record. The caller does this only after the note went out.

The first look has no record: it reports ``first_look`` with a count and no list, so a partner never opens with a flood.
Bounded and defensive: symlinks are not followed, files over ``FILE_MAX`` are noted as too large, at most ``FILES_MAX`` are read.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path

WATCH = ("initiatives/*/PLAN.md", "initiatives/*/handoffs/*.md")
FILES_MAX = 2000
FILE_MAX = 1_000_000
SCHEMA = 1
PARTNERS = ("cos", "mc")
_TITLE_MAX = 120


class WatchRefused(ValueError):
    """The watch will not run: bad partner, bad folder. ``code`` is a short machine word."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _title(text: str, fallback: str) -> str:
    for line in text.splitlines()[:30]:
        line = line.strip()
        if line.startswith("#"):
            return re.sub(r"\s+", " ", line.lstrip("#").strip())[:_TITLE_MAX] or fallback
    return fallback


def scan(root) -> dict[str, dict]:
    """``{relative path: {sha256, size, title}}`` for every watched file under ``root``."""
    base = Path(root)
    if not base.is_dir() or base.is_symlink():
        raise WatchRefused("watch_root_unreadable")
    found: dict[str, dict] = {}
    for pattern in WATCH:
        for path in sorted(base.glob(pattern)):
            if len(found) >= FILES_MAX:
                break
            rel = path.relative_to(base).as_posix()
            if path.is_symlink() or not path.is_file():
                continue
            try:
                size = path.stat().st_size
                if size > FILE_MAX:
                    found[rel] = {"sha256": "too-large", "size": size, "title": path.name}
                    continue
                raw = path.read_bytes()
            except OSError:
                continue
            text = raw.decode("utf-8", "replace")
            found[rel] = {"sha256": hashlib.sha256(raw).hexdigest(), "size": size, "title": _title(text, path.name)}
    return found


def _state_path(state_dir, partner: str) -> Path:
    if partner not in PARTNERS:
        raise WatchRefused("watch_partner_unknown")
    return Path(state_dir) / f"plan-watch-{partner}.json"


def _last(state_dir, partner: str) -> dict | None:
    path = _state_path(state_dir, partner)
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        raise WatchRefused("watch_state_unreadable")
    if not isinstance(record, dict) or record.get("schema") != SCHEMA or not isinstance(record.get("files"), dict):
        raise WatchRefused("watch_state_unreadable")
    return record


def observe(root, state_dir, partner: str) -> dict:
    """What changed since ``partner`` last acknowledged. ``snapshot`` is what ``acknowledge`` will record."""
    snapshot = scan(root)
    last = _last(state_dir, partner)
    if last is None:
        return {"first_look": True, "count": len(snapshot), "new": [], "changed": [], "removed": [], "snapshot": snapshot}
    before = last["files"]
    new = [p for p in snapshot if p not in before]
    changed = [p for p in snapshot if p in before and snapshot[p]["sha256"] != before[p].get("sha256")]
    removed = [p for p in before if p not in snapshot]
    return {"first_look": False, "count": len(snapshot), "new": new, "changed": changed, "removed": removed, "snapshot": snapshot}


def acknowledge(state_dir, partner: str, observation: dict, *, now: datetime | None = None) -> None:
    """Record ``observation['snapshot']`` as seen: replaced atomically (same folder, fsync, rename)."""
    path = _state_path(state_dir, partner)
    path.parent.mkdir(parents=True, exist_ok=True)
    record = {"schema": SCHEMA, "partner": partner, "taken_at": (now or datetime.now(timezone.utc)).isoformat(),
              "files": {p: {"sha256": v["sha256"], "size": v["size"]} for p, v in observation["snapshot"].items()}}
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".plan-watch-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(record, f, sort_keys=True)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        finally:
            raise
