"""The hosts' copy of the note register (specs/mm13-path2.md, section 17).

The agents write notes on the owner's Mac. The Mac's supervision sync (scripts/mc_host/supervision_sync.py, notes_up) carries
those files to each host's portal, which keeps them here so that Master Craftsman can read them. The Mac's file stays the
record; this is a copy, and it carries the time it was last compared, so an old or unfinished copy can be told from a current one.

    <Guild folder>/mc-notes/notes-<YYYY-MM>-mac.jsonl     the Mac's lines, byte for byte
    <Guild folder>/mc-notes/synced-mac.json               when the Mac last compared, and what it held then

Notes are private: they go from the owner's Mac to his own portal over the sync's authenticated path and nowhere else.
"""
from __future__ import annotations

import fcntl
import json
import os
import re
import secrets
from datetime import datetime, timezone
from pathlib import Path

from . import register as R

SOURCE = "mac"
MARK = f"synced-{SOURCE}.json"
FILES_MAX = 120                       # ten years of months
TEXT_MAX = 160 * 1024                 # note lines in one call; the portal's door bounds the whole body
_NAME = re.compile(rf"^notes-\d{{4}}-(0[1-9]|1[0-2])-{SOURCE}\.jsonl$")


class Refused(ValueError):
    """A call from the Mac that is not one. Nothing was written."""


def folder(beside=None, environ=None) -> Path | None:
    """The register's folder in this process: $MINIMOI_MC_NOTES_DIR, else ``mc-notes`` in the Guild folder ``beside``,
    where the Mac keeps it too. None when neither is known: never a guessed place."""
    named = (os.environ if environ is None else environ).get("MINIMOI_MC_NOTES_DIR")
    if named:
        return Path(os.path.expanduser(named))
    return Path(beside) / "mc-notes" if beside else None


def _clean(files) -> list[dict]:
    if type(files) is not list or not 0 < len(files) <= FILES_MAX:
        raise Refused("notes_invalid")
    for f in files:
        if (type(f) is not dict or set(f) != {"name", "size", "offset", "text"} or type(f["name"]) is not str
                or not _NAME.match(f["name"]) or type(f["text"]) is not str
                or any(type(f[k]) is not int or f[k] < 0 for k in ("size", "offset"))):
            raise Refused("notes_invalid")
    if len({f["name"] for f in files}) != len(files) or sum(len(f["text"].encode("utf-8", "replace")) for f in files) > TEXT_MAX:
        raise Refused("notes_invalid")
    return files


def _follows(last: bytes, lines: list[bytes]) -> bool:
    """Whether each line is a note chained to the one before it, as register.verify reads the file."""
    prev = R._sha(last) if last else ""
    for raw in lines:
        try:
            doc = json.loads(raw)
        except ValueError:
            return False
        if (not raw.endswith(b"\n") or len(raw) > R.LINE_MAX or not isinstance(doc, dict) or doc.get("prev") != prev
                or not R.valid_id(doc.get("id"))):
            return False
        prev = R._sha(raw)
    return True


def _take(path: Path, f: dict) -> dict:
    """Append what follows this copy. A line is never changed: lines that do not follow are left out and said."""
    fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        have = os.fstat(fd).st_size
        last = R._last_line(fd)
        if have and os.pread(fd, 1, have - 1) != b"\n":          # a write cut short here: its half line comes again
            have -= len(last) - 1                                # _last_line adds the missing line end
            os.ftruncate(fd, have)
            last = R._last_line(fd)
        problem = "shorter_on_the_mac" if f["size"] < have else None
        data = f["text"].encode("utf-8")
        if data and f["offset"] == have and problem is None:
            if have + len(data) > f["size"] or not _follows(last, data.splitlines(keepends=True)):
                problem = "does_not_follow"
            else:
                while data:
                    data = data[os.write(fd, data):]
                os.fsync(fd)
                have = os.fstat(fd).st_size
    finally:
        os.close(fd)
    return {"size": f["size"], "have": have, "problem": problem}


def receive(root, files, now: datetime | None = None) -> dict:
    """One call from the Mac: ``files`` lists every register file it holds as {"name", "size", "offset", "text"}, the text
    being whole lines from that byte on, or "". Returns {name: {"have": bytes here, "problem": word or None}}; the Mac
    goes on from ``have``. Repeating a call adds nothing twice."""
    files, root = _clean(files), Path(root)
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = os.open(root / ".synced-mac.lock", os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        held = {f["name"]: _take(root / f["name"], f) for f in files}
        mark = {"at": (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ"), "files": held}
        tmp = root / f".{MARK}.{secrets.token_hex(4)}"
        try:
            with open(tmp, "x", encoding="utf-8") as out:
                out.write(json.dumps(mark, sort_keys=True))
                out.flush()
                os.fsync(out.fileno())
            os.replace(tmp, root / MARK)
        finally:
            tmp.unlink(missing_ok=True)
    finally:
        os.close(lock)
    return {name: {"have": h["have"], "problem": h["problem"]} for name, h in held.items()}


def compared(root) -> dict | None:
    """{"at", "behind", "problem"}: when the Mac last compared this copy, whether lines were still to come, and whether
    a file no longer follows the Mac's. None when no comparison is recorded or its record cannot be read."""
    try:
        doc = json.loads((Path(root) / MARK).read_text("utf-8"))
        at = datetime.strptime(doc["at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
        files = doc["files"].values()
        return {"at": at, "behind": any(f["have"] < f["size"] for f in files), "problem": any(f["problem"] for f in files)}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def arrived(root) -> bool:
    """Whether any of the Mac's note files is in this folder."""
    return any(_NAME.match(p.name) for p in R._files(Path(root)))
