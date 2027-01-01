"""Read-only partner shelf and search coverage. See specs/partner-recovery-p2.md."""
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sqlite3

PROVIDERS = ("minimoi-mc", "minimoi-cos")


def _regular(path):
    if path.resolve(strict=False) != path.absolute() or not path.is_file():
        raise ValueError("expected a regular local file")
    return path.stat()


def _fingerprint(path, observed):
    stat = _regular(path)
    observed[path] = stat
    with path.open("rb") as stream:
        sha = hashlib.sha256()
        for block in iter(lambda: stream.read(262144), b""):
            sha.update(block)
    return sha.digest()


def _coverage(db, rid, provider, rel, digest):
    row = db.execute("SELECT provider, rel, edition_hash, file_sha256, state, chunks, kind, canary "
                     "FROM records WHERE record_id=?", (rid,)).fetchone()
    if not row:
        return "absent"
    source, path, edition, sha, state, count, kind, canary = row
    if (source, path, kind, canary) != (provider, rel, "session", 0):
        return "identity_mismatch"
    if state != "indexed":
        return "not_indexed"
    if sha != digest.hex():
        return "different_bytes"
    # A record row can outlive missing passages. FTS membership alone cannot prove a useful answer.
    total, matching = db.execute(
        "SELECT count(*), sum(CASE WHEN c.rel=? AND c.edition_hash=? AND c.canary=0 "
        "AND f.rowid IS NOT NULL THEN 1 ELSE 0 END) FROM chunks c LEFT JOIN fts f ON f.rowid=c.id "
        "WHERE c.record_id=?", (rel, edition, rid)).fetchone()
    return "aligned" if total and total == matching == count else "passage_gap"


def check(shelf, index, restored=None):
    """Count partner files against a local index and optional unpacked copy. Never return text or grant access."""
    shelf = shelf.resolve(strict=True)
    if not (shelf / "sessions-raw").is_dir():
        raise ValueError("missing shelf")
    if restored is not None:
        restored = restored.resolve(strict=True)
        if not (restored / "sessions-raw").is_dir() or restored.samefile(shelf):
            raise ValueError("expected a separate restored shelf")
    catalogue = shelf / "_ledger/source_index.json"
    dirty = catalogue.with_name("index.dirty")
    if dirty.exists():
        raise ValueError("shelf needs reconciliation")
    observed = {catalogue: _regular(catalogue)}
    entries = json.loads(catalogue.read_bytes())
    seen, folders, report, absent = set(), set(), {}, set()
    if index.is_symlink():
        raise ValueError("use the actual index")
    index = index.resolve(strict=True)
    if any(Path(str(index) + suffix).exists() for suffix in ("-wal", "-shm", "-journal")):
        raise ValueError("use the idle single-file index")
    observed[index] = _regular(index)
    with closing(sqlite3.connect(index.as_uri() + "?mode=ro", uri=True)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        for provider in PROVIDERS:
            search, copies = Counter(), Counter()
            indexed = {row[0] for row in db.execute(
                "SELECT record_id FROM records WHERE provider=? AND kind='session' AND canary=0", (provider,))}
            for row in entries.values():
                if row["kind"] != "session" or row["provider"] != provider:
                    continue
                rid, folder = row["id"], row["dir"]
                if (not isinstance(rid, str) or not rid or rid in seen or folder in folders
                        or not folder or folder in (".", "..") or Path(folder).name != folder):
                    raise ValueError("ambiguous catalogue")
                folders.add(folder)
                seen.add(rid)
                indexed.discard(rid)
                rel = Path("sessions-raw") / folder / (folder + ".md")
                current = shelf / rel
                if not current.exists():
                    absent.add(current)
                    search["missing_file"] += 1
                    continue
                digest = _fingerprint(current, observed)
                search[_coverage(db, rid, provider, str(rel), digest)] += 1
                if restored is None:
                    copies["unchecked"] += 1
                elif not (restored / rel).exists():
                    absent.add(restored / rel)
                    copies["missing"] += 1
                elif current.samefile(restored / rel):
                    raise ValueError("copy aliases source")
                elif _fingerprint(restored / rel, observed) == digest:
                    copies["same_bytes"] += 1
                else:
                    copies["different_bytes"] += 1
            report[provider] = dict(catalogued=sum(search.values()), search=dict(search),
                                    index_only=len(indexed), copy=dict(copies))
    # A moving shelf would give false reassurance about the end of the run.
    for path, before in observed.items():
        now = _regular(path)
        if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                now.st_dev, now.st_ino, now.st_size, now.st_mtime_ns, now.st_ctime_ns):
            raise ValueError("input changed")
    if dirty.exists() or any(path.exists() for path in absent):
        raise ValueError("shelf changed")
    return dict(observed_utc=datetime.now(timezone.utc).isoformat(), partners=report,
                scope="Local current files and keyword row membership only. Role access, recall and full restore untested.")
