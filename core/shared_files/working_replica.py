"""The server's private copy of the owner's working files: current versions only, read from the working store.

Implements the reading half of SHARED_WORKING_FILES v0.6 ("Read from the cloud independently"), as narrowed by the
fast-follow plan of 25 December 2026 (issue 977): one workspace, read only, from copies. The build spec is
specs/working-files-read-977.md.

DEPARTURE from v0.6, owner-approved 25 December: this keeps the current version of each file, not every revision.
The originals stay on the owner's workstation, so nothing is lost when a revision is replaced here. The retained
history, the receipts journal and the independent backup (dropbox_adapter.py, receipts.py, archive.py) are not used
by this path and are still required before the store becomes the original.

One pass either publishes a complete, verified index or changes nothing. A failed pass never removes a file.
"""
from __future__ import annotations

import json
import os
import re
import time
from hashlib import sha256
from pathlib import Path

from .dropbox_adapter import CursorExpired, Folder, Gap

SCHEMA = 1
INDEX, STATUS, BLOBS = "index.json", "status.json", "blobs"
MARKER = "_minimoi_publish.json"       # written by the workstation publisher; never served as a file
MAX_FILE = 25 * 1024 * 1024            # larger files are listed, marked held, and not copied
KEEP_REPLACED = 900                    # how long a replaced reference still leads to its document (issue 1004)
FULL_EVERY = 6 * 3600                  # a complete listing replaces the incremental one this often
FETCHED = "fetched.json"               # bytes already verified by a pass that stopped before the end
_BLOCK = 4 * 1024 * 1024
_HEX = re.compile(r"^[0-9a-f]{64}$")


def content_hash(data: bytes) -> str:
    """The store's own content hash: SHA-256 over the SHA-256 of each 4 MiB block."""
    joined = b"".join(sha256(data[i:i + _BLOCK]).digest() for i in range(0, len(data), _BLOCK))
    return sha256(joined).hexdigest()


def reference(folder_id: str, file_id: str, rev: str) -> str:
    """Opaque name of one exact revision. It grants nothing; the reader checks permission on every use."""
    return "wf1-" + sha256("\0".join((folder_id, file_id, rev)).encode()).hexdigest()[:24]


def _safe(relative: str) -> bool:
    parts = relative.split("/")
    return (bool(relative) and all(p and not p.startswith(".") and "\\" not in p for p in parts)
            and not any(ord(c) < 32 for c in relative))


def _atomic(path: Path, text: str, mode=0o644):
    tmp = path.with_name("." + path.name + ".tmp")
    tmp.write_text(text)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def load_index(root) -> dict | None:
    """The last published index, or None if there has never been one. Refuses (Gap) a damaged one."""
    return parse_index(index_text(root))


def index_text(root) -> str | None:
    """Always reopen the published file, even during a single lookup."""
    path = Path(root) / INDEX
    if not path.is_file():
        return None
    try:
        return path.read_text()
    except (OSError, UnicodeError) as exc:
        raise Gap from exc


def parse_index(text: str | None) -> dict | None:
    if text is None:
        return None
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise Gap from exc
    if (not isinstance(data, dict) or data.get("schema") != SCHEMA or not isinstance(data.get("files"), list)
            or not isinstance(data.get("checked"), (int, float)) or isinstance(data.get("checked"), bool)):
        raise Gap
    return data


def _record(folder: Folder, entry: dict, prefix: str):
    """One provider file entry as an index row, or None when it lies outside the folder or is unsafe to serve."""
    lower, display = entry.get("path_lower"), entry.get("path_display")
    ident, rev, size, digest = entry.get("id"), entry.get("rev"), entry.get("size"), entry.get("content_hash")
    if not all(isinstance(v, str) and v for v in (lower, display, ident, rev, digest)):
        raise Gap
    if type(size) is not int or size < 0 or not _HEX.match(digest):
        raise Gap
    if not lower.startswith(prefix) or len(display) != len(lower):
        return None
    relative = display[len(prefix):]
    if not _safe(relative):
        return None
    return {"id": ident, "rev": rev, "path": relative, "size": size, "hash": digest,
            "modified": entry.get("server_modified"), "client_modified": entry.get("client_modified"),
            "ref": reference(folder.folder_id, ident, rev)}


def _listing(transport, folder, cursor, known):
    """Apply every page to a copy of the known rows. Returns (rows by lowercase path, cursor). All pages or Gap."""
    rows = dict(known)
    seen, last, done = set(), None, False
    for entries, nxt, more in transport.pages(folder, cursor):
        if nxt in seen:
            raise Gap
        seen.add(nxt)
        for entry in entries:
            tag, lower = entry.get(".tag"), entry.get("path_lower")
            if not isinstance(lower, str) or not lower:
                raise Gap
            if tag == "file":
                rows[lower] = entry
            elif tag == "deleted":
                for key in [k for k in rows if k == lower or k.startswith(lower + "/")]:
                    del rows[key]
            elif tag != "folder":
                raise Gap
        last, done = nxt, not more
    if not done or not last:
        raise Gap
    return rows, last


def _publisher(blob: bytes):
    """What the workstation said about its last publish. Anything malformed is None, never a guess."""
    try:
        data = json.loads(blob.decode())
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    published, count, digest = data.get("published"), data.get("files"), data.get("digest")
    if (type(published) not in (int, float) or published <= 0 or type(count) is not int or count < 0
            or not isinstance(digest, str) or not _HEX.match(digest)):
        return None
    return {"published": float(published), "files": count, "digest": digest}


def _replaced(prior, files, at):
    """References of revisions this pass or a recent one replaced: old reference -> the file's store id and when.

    A reference is a one-way name, so without this the reader cannot tell "the document changed a moment ago" from
    "no such document". It holds only files that are still in the index, under the same store id.
    """
    if not prior:
        return {}
    ids, refs = {f["id"] for f in files}, {f["ref"] for f in files}
    kept = {ref: row for ref, row in (prior.get("replaced") or {}).items() if at - row["at"] < KEEP_REPLACED}
    kept.update((f["ref"], {"id": f["id"], "at": at}) for f in prior["files"])
    return {ref: row for ref, row in kept.items() if row["id"] in ids and ref not in refs}


class CatchingUp(Exception):
    """The time for this pass is up and files remain. What was fetched is kept for the next pass."""


def _fetched(root):
    """{(id, rev): {"hash", "sha256"}} of an unfinished pass. Anything unreadable is nothing: it is fetched again."""
    try:
        rows = json.loads((root / FETCHED).read_text())
        return {(r["id"], r["rev"]): r for r in rows if _HEX.match(r["hash"]) and _HEX.match(r["sha256"])}
    except (OSError, UnicodeError, ValueError, TypeError, KeyError):
        return {}


def sync(transport, folder: Folder, root, *, owner: str, clock=time.time, max_file=MAX_FILE, seconds=None) -> dict:
    """One pass. Guarantees: the index on disk is replaced only by a complete listing in which every copied file
    matched the provider's id, revision, size and content hash; a failure leaves the previous index and its files
    in place and records only a reason code. Refuses a replica bound to another owner, account or folder.
    It reads the store and writes only under root. It never writes to the store.
    With ``seconds`` a pass stops fetching after about that long, reports "catching-up", and the next one goes on from
    there; the index is still published only when every file is there.
    """
    root = Path(root)
    if not root.is_absolute() or not root.is_dir() or not isinstance(owner, str) or not owner.strip():
        raise PermissionError
    now = clock()
    try:
        summary = _pass(transport, folder, root, owner, now, max_file, clock, seconds)
    except CatchingUp:
        reason = "catching-up"
    except PermissionError:
        reason = "access-unverified"
    except (Gap, CursorExpired, KeyError, ValueError, TypeError, AttributeError):
        reason = "listing-incomplete"
    except OSError:
        reason = "refresh-failed"
    else:
        _atomic(root / STATUS, json.dumps({"attempted": now, "ok": True, "reason": None}) + "\n")
        return summary
    _atomic(root / STATUS, json.dumps({"attempted": now, "ok": False, "reason": reason}) + "\n")
    return {"ok": False, "reason": reason}


def _pass(transport, folder, root, owner, now, max_file, clock, seconds=None):
    binding = {"owner": owner, "account": folder.account, "folder_id": folder.folder_id,
               "workspace": folder.workspace, "root": folder.root}
    prior = load_index(root)
    if prior is not None and any(prior.get(k) != v for k, v in binding.items()):
        raise PermissionError
    transport.enroll(folder)   # account, folder identity, not shared, no links: PermissionError otherwise
    cursor = prior.get("cursor") if prior else None
    if prior and now - (prior.get("full_at") or 0) >= FULL_EVERY:
        cursor = None
    known = {} if cursor is None else dict(prior.get("entries") or {})
    try:
        entries, cursor_out = _listing(transport, folder, cursor, known)
    except CursorExpired:
        if cursor is None:
            raise
        cursor, known = None, {}
        entries, cursor_out = _listing(transport, folder, None, {})
    prefix = "/" + folder.root.casefold() + "/"
    blobs = root / BLOBS
    blobs.mkdir(mode=0o755, exist_ok=True)
    begun, have = _fetched(root), {(f["id"], f["rev"]): f for f in (prior["files"] if prior else ()) if f.get("sha256")}
    have, until = {**begun, **have}, None if seconds is None else time.monotonic() + seconds
    files, excluded, publisher, copied = [], 0, None, 0
    for lower in sorted(entries):
        row = _record(folder, entries[lower], prefix)
        if row is None:
            excluded += 1
            continue
        marker = row["path"] == MARKER   # read on every pass, so the publish time is never an old one
        if row["size"] > max_file and not marker:
            row["held"] = "too-large"
            files.append(row)
            continue
        old = have.get((row["id"], row["rev"]))
        if old and old["hash"] == row["hash"] and (blobs / old["sha256"]).is_file() and not marker:
            row["sha256"] = old["sha256"]
        else:
            if until is not None and time.monotonic() > until and not marker:
                _atomic(root / FETCHED, json.dumps(list(begun.values())))
                raise CatchingUp
            meta, data = transport.fetch(row["rev"])
            if (meta.get("id") != row["id"] or meta.get("rev") != row["rev"] or len(data) != row["size"]
                    or content_hash(data) != row["hash"]):
                raise Gap
            if marker:
                publisher = _publisher(data)
                continue
            name = sha256(data).hexdigest()
            target = blobs / name
            if not target.is_file():
                tmp = blobs / ("." + name + ".tmp")
                tmp.write_bytes(data)
                os.chmod(tmp, 0o644)
                os.replace(tmp, target)
            row["sha256"] = name
            copied += 1
            if until is not None:
                begun[(row["id"], row["rev"])] = {k: row[k] for k in ("id", "rev", "hash", "sha256")}
                if copied % 10 == 0:         # a pass that is cut off loses at most the last few
                    _atomic(root / FETCHED, json.dumps(list(begun.values())))
        if marker:
            continue
        files.append(row)
    transport.enroll(folder)   # access is checked again before anything is published
    index = dict(binding, schema=SCHEMA, checked=now, cursor=cursor_out,
                 full_at=now if cursor is None else (prior or {}).get("full_at", now),
                 publisher=publisher, excluded=excluded, files=files, entries=entries,
                 replaced=_replaced(prior, files, clock()))   # timed at the swap: a pass can be longer than the window
    _atomic(root / INDEX, json.dumps(index, separators=(",", ":")) + "\n")
    (root / FETCHED).unlink(missing_ok=True)
    keep = {f["sha256"] for f in files if f.get("sha256")}
    for path in blobs.iterdir():
        if path.name not in keep:
            try:
                path.unlink()
            except OSError:
                pass
    return {"ok": True, "files": len(files), "copied": copied, "excluded": excluded,
            "held": sum(1 for f in files if f.get("held")), "full": cursor is None}
