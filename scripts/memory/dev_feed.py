#!/usr/bin/env python3
"""Bounded Dev chat ingestion and citation verification. No model/network calls.

Requires explicit operator paths. CoS history and current MC exports are read
only. Each run replays snapshots through the shelf's idempotent edition writer.
This is chat coverage, not a claim to ingest Records or task/work journals.

``--mc-index-path`` (#594): after the full index is published, the same admitted records are indexed again into Master Craftsman's
index with the career filter (``core/memory_index/career_filter.py``; generic rules from the repository plus
``--career-rules-private`` when given), checked (profile and digest) and published atomically. Its outcome is reported under
``mc_index`` and never fails the feed: CoS's Ask must not stop because MC's index could not be built (MC's then keeps the last
filtered one, or has none).
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone, timedelta
import fcntl
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys
import time
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from core.jobs import status
from core.memory_shelf import cos, mc, codes, fsio, ledger, record
from core.memory_shelf.bundle import from_parsed
from core.memory_shelf.shelf import Result, Shelf, ShelfBusy
from core.memory_index import career_filter, indexer, mc_index, store, resolver, policy

MAX_FILES = 4000  # Same per-source cap as the Dev host operator.
MAX_SECONDS = 240
EMBED_ADMISSION_SECONDS = 600  # Larger Dev inventories, within the 1800s embedded worker timeout.
MIN_FREE = 1024 ** 3
JOB = SimpleNamespace(id="dev-memory-feed", status_file="dev-memory-feed.json", host="dev")


def utc():
    return datetime.now(timezone.utc)


class InventoryLimit(cos.Refused):
    """The Dev snapshot cannot be admitted in full."""


class ReceiptMismatch(RuntimeError):
    """The current shelf record cannot substantiate the proposed source receipt."""


def check_recovery(shelf):
    """Refuse a crash rebuild that would drop or reassign a previously catalogued conversation."""
    with shelf.lock():
        if not shelf._dirty.exists() or not shelf.index_path.exists():
            return
        saved = fsio.read_json(shelf.index_path)
        if not isinstance(saved, dict):
            raise ReceiptMismatch
        try:
            rebuilt = shelf.index()
            if any(rebuilt[key]["id"] != entry["id"] or rebuilt[key]["dir"] != entry["dir"]
                   for key, entry in saved.items()):
                raise ReceiptMismatch
        except (OSError, KeyError, ValueError, TypeError):
            raise ReceiptMismatch from None


def verified_edition(shelf, bundle, result, *, existing=None):
    """Verify the exact record and retained edition. An earlier version needs normal ingestion."""
    try:
        entry = existing if existing is not None else shelf.index()[bundle.key]
        if Path(entry["dir"]).name != entry["dir"] or entry["dir"] in ("", ".", ".."):
            raise ReceiptMismatch
        main = shelf.main_path(entry)
        if main.is_symlink() or main.parent.is_symlink():
            raise ReceiptMismatch
        meta, body = record.load(record.read(main))
        # Never let a stale catalogue route one conversation's write to a different record.
        folder = main.parent / "editions"
        if (meta["source"] != bundle.key or not entry["id"] == result.record_id == meta["id"]
                or type(meta["edition"]) is not int or meta["edition"] < 1
                or folder.is_symlink() or not folder.is_dir()):
            raise ReceiptMismatch
        if existing is not None and (meta["source_hash"] != bundle.source_hash or
                                     meta["normalized"]["normalizer"] != bundle.meta["normalized"]["normalizer"]):
            return None
        digest = hashlib.sha256(bundle.edition).hexdigest()
        if meta["source_hash"] != bundle.source_hash or meta["edition_hash"] != digest or body != bundle.body:
            raise ReceiptMismatch
        path = folder / f"{meta['edition']}--{digest[:12]}.jsonl"
        if cos.snapshot(path, len(bundle.edition)) != bundle.edition:
            raise ReceiptMismatch
        return digest
    except (OSError, ValueError, TypeError, KeyError):
        raise ReceiptMismatch from None


def admit(shelf, bundle):
    """Reverify one Dev source under the shelf lock. Never reuse a prior feed receipt."""
    with shelf.lock():
        if shelf.headroom():
            raise ReceiptMismatch
        # Each normal ingestion rewrites the full catalogue. Only an exact, clean replay can skip that write.
        if shelf._dirty.exists():
            check_recovery(shelf)
        if shelf.index_path.exists():
            index = fsio.read_json(shelf.index_path)
            entry = index.get(bundle.key) if isinstance(index, dict) else None
            if entry is not None:
                result = Result(codes.UNCHANGED, bundle.key, entry["id"])
                digest = verified_edition(shelf, bundle, result, existing=entry)
                if digest is not None and not shelf._dirty.exists():
                    norm = bundle.meta["normalized"]
                    coverage = norm.get("coverage") or {}
                    ledger.record(shelf, "dev", bundle.ledger_key or bundle.key[:16], result.outcome,
                                  record_id=result.record_id, turns=norm.get("turns", 0),
                                  redacted_turns=norm.get("redacted_turns", 0), omitted=norm.get("omitted"),
                                  flags=coverage.get("flags"), gap=coverage.get("gap"), now=shelf.now())
                    return result, digest
        result = shelf.ingest(bundle)
        if result.outcome not in codes.OK_OUTCOMES:
            raise ReceiptMismatch
        return result, verified_edition(shelf, bundle, result)


def mc_inventory(root):
    receipt = json.loads(cos.snapshot(root / "feed-export.json", 1024 * 1024))
    age = (utc() - datetime.fromisoformat(receipt["completed_at"].replace("Z", "+00:00"))).total_seconds()
    if receipt.get("schema") != "minimoi.dev-mc-export/1" or receipt.get("status") != "ok" or not 0 <= age <= 600:
        raise cos.Refused("export_stale")
    files = receipt["files"]
    if isinstance(files, dict) and len(files) > MAX_FILES:
        raise InventoryLimit("export_inventory")
    if not isinstance(files, dict) or any(not mc.wanted(n) or not n.startswith("dev--") for n in files):
        raise cos.Refused("export_inventory")
    return files


def verify(shelf_root, index_path, limit=20):
    """Resolve a rotating sample of actual index rows against source editions."""
    con = store.connect(index_path, readonly=True)
    try:
        total = con.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        if not total:
            return {"checked": 0, "failed": 0, "chunks": 0}
        offset = int(time.time() // 300) * limit % total
        cols = "chunk_id,record_id,edition_hash,turn,speaker,rel,start_line,end_line,text_hash,scope"
        rows = con.execute(f"SELECT {cols} FROM chunks ORDER BY id LIMIT ? OFFSET ?", (limit, offset)).fetchall()
        failures = 0
        for row in rows:
            hit, gap = resolver.resolve(Path(shelf_root), dict(zip(cols.split(','), row)),
                                        policy.Caller(tier="all", scopes=("robert",)), "keyword")
            failures += int(hit is None or gap is not None)
        return {"checked": len(rows), "failed": failures, "chunks": total}
    finally:
        con.close()


SEED_BUDGET_S = 150          # #660: one time-boxed slice of the meaning seed per run (the CPU embeds ~1 chunk/s on Dev)


def _embedder(url):
    if not url:
        return None
    from core.memory_index.embedder import OllamaEmbedder
    return OllamaEmbedder(url)


def build_mc_index(shelf_root, mc_index_path, record_ids, career_rules_private=None, min_free=MIN_FREE, embedder=None,
                   donor_path=None) -> dict:
    """Index ``record_ids`` into a fresh career-filtered candidate, verify it, publish it over ``mc_index_path``. With ``embedder``
    (#660) a meaning index whose kept chunks borrow the just-published full index's vectors (``donor_path``); the career filter runs
    before any vector is taken, so no career turn is embedded or kept."""
    try:
        career = career_filter.load(None, career_rules_private)
    except career_filter.FilterError as exc:
        return {"code": exc.code}
    target = Path(mc_index_path)
    candidate = target.with_name(".dev-feed-mc-" + secrets.token_hex(8) + ".sqlite")
    try:
        out = indexer.update(shelf_root, embedder, index_path=candidate, keyword_only=embedder is None, min_free_bytes=min_free,
                             only=list(record_ids), career=career, donor_path=donor_path if embedder is not None else None)
        if out.get("code") != "ok":
            return {"code": out.get("code")}
        reason = mc_index.verify(candidate, career, "keyword" if embedder is None else "meaning")
        if reason:
            return {"code": reason}
        os.replace(candidate, target)
        return {"code": "ok", "indexed": out.get("indexed", 0), "held": out.get("held", {}),
                "career_turns_excluded": out.get("career_turns_excluded", 0), "career_filter": career.digest[:12],
                "kind": "keyword" if embedder is None else "meaning", "embedded_chunks": out.get("embedded_chunks", 0)}
    except Exception:
        return {"code": "mc_index_failed"}
    finally:
        candidate.unlink(missing_ok=True)
        candidate.with_name(candidate.name + ".lock").unlink(missing_ok=True)


def run(*, cos_root, mc_root, shelf_root, index_path, jobs_root, min_free=MIN_FREE, mc_index_path=None,
        career_rules_private=None, embedder_url=None, embedder=None):
    jobs_root = Path(jobs_root)
    jobs_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    # Never overwrite another live run's status or take its lock.
    with open(jobs_root / ".dev-memory-feed.lock", "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {"state": "busy"}
        running = status.start_run(jobs_root, JOB, secrets.token_hex(12), utc())
        started = time.monotonic()
        counts, errors, receipts = Counter(), Counter(), []
        mc_built = {"code": "not_configured"} if not mc_index_path else {"code": "not_run"}
        emb = embedder if embedder is not None else _embedder(embedder_url)     # #660: meaning indexes when configured
        admission_seconds = EMBED_ADMISSION_SECONDS if emb is not None else MAX_SECONDS
        seed_report = None
        shelf = Shelf(shelf_root, min_free_bytes=min_free, min_free_fraction=None)
        candidate = Path(index_path).with_name(".dev-feed-" + secrets.token_hex(8) + ".sqlite")
        try:
            check_recovery(shelf)
            checkpoint_path = jobs_root / "dev-memory-cursors.json"
            checkpoints = json.loads(cos.snapshot(checkpoint_path, 1024 * 1024)) if checkpoint_path.exists() else {}
            candidates = []
            for family, root, pattern in (("cos", Path(cos_root) / "conversations", "*.json"),
                                          ("mc", Path(mc_root), "dev--*.json")):
                if not root.is_dir() or root.is_symlink():
                    errors[family + "_missing"] += 1
                    continue
                if family == "mc":
                    try:
                        inventory = mc_inventory(root)
                        found = [root / name for name in sorted(inventory)]
                    except InventoryLimit:
                        raise
                    except (OSError, ValueError, KeyError, TypeError):
                        errors["mc_export_invalid"] += 1
                        continue
                else:
                    found = sorted(root.glob(pattern))
                if len(found) > MAX_FILES:
                    raise InventoryLimit("file_limit")
                if not found:
                    errors[family + "_empty"] += 1
                candidates.extend((family, path) for path in found)
            for family, path in candidates:
                if time.monotonic() - started > admission_seconds:
                    raise InventoryLimit("run_deadline")
                counts[family + "_seen"] += 1
                try:
                    if family == "cos":
                        parsed, raw = cos.read(Path(cos_root), path.stem, checkpoint=checkpoints.get(path.stem))
                    else:
                        raw = cos.snapshot(path)
                        if hashlib.sha256(raw).hexdigest() != inventory[path.name]:
                            raise cos.Refused("export_changed")
                        parsed = mc.parse([raw])
                        if parsed.source_id != path.stem.replace("--", ":", 1):
                            raise cos.Refused("bad_identity")
                    if not parsed.turns:
                        counts[family + "_empty"] += 1
                        continue
                    digest = hashlib.sha256(raw).hexdigest()
                    key = f"{parsed.provider}:{parsed.source_id}"
                    bundle = from_parsed(parsed, digest, len(raw), key=key, title="Dev conversation",
                                         origin="watch:dev", created=utc().isoformat().replace("+00:00", "Z"))
                    try:
                        result, digest_on_shelf = admit(shelf, bundle)
                    except (OSError, ValueError, TypeError, KeyError, ShelfBusy):
                        errors[family + "_ingest"] += 1
                        raise ReceiptMismatch from None
                    counts[family + "_consumed"] += 1
                    dialogue_expected = bool(policy.retrievable_turns(parsed.turns))
                    if not dialogue_expected:
                        counts[family + "_evidence_only"] += 1
                    receipts.append({"source": key, "source_sha256": digest, "record_id": result.record_id,
                                     "edition_hash": digest_on_shelf, "dialogue_expected": dialogue_expected,
                                     "outcome": result.outcome})
                    if family == "cos":
                        checkpoints[path.stem] = parsed.manifest["cos_journal_checkpoint"]
                        status.write_json_atomic(jobs_root, checkpoint_path.name, checkpoints)
                except cos.Refused as exc:
                    if str(exc) == "private":
                        counts["cos_private"] += 1
                    elif str(exc) == "uat":              # the automatic UAT's own chats: a deliberate exclusion, not an error
                        counts["cos_uat"] += 1
                    else:
                        errors[family + "_refused"] += 1
                except (OSError, ValueError, TypeError, KeyError):
                    errors[family + "_unreadable"] += 1
            # Build a new derived index containing only this run's admitted source
            # set. Removed/private/refused records remain evidence on the shelf,
            # but cannot remain in retrieval. Atomic publication avoids a window
            # in which an update temporarily reintroduces historical exclusions.
            # With the embedder (#660), as production's seed: a persistent seed index gains vectors one time-boxed slice per run
            # (each record its own transaction, never deleted), and the published index stays keyword-only until the seed covers
            # every admitted record. Then each fresh candidate borrows the seed's vectors, so only new text is ever embedded.
            ids = [r["record_id"] for r in receipts]
            meaning, donor = False, None
            if emb is not None:
                seed_path = Path(index_path).with_name(".meaning-seed.sqlite")
                seed = indexer.update(shelf_root, emb, index_path=seed_path, only=ids, min_free_bytes=min_free,
                                      budget_s=SEED_BUDGET_S)
                seed_report = {k: seed.get(k) for k in ("code", "embedded_chunks", "reused_vectors", "seconds")}
                meaning, donor = seed.get("code") == "ok", seed_path
                if seed.get("code") not in ("ok", indexer.BUDGET_SPENT):
                    errors["meaning_seed_" + str(seed.get("code"))[:24]] += 1
            indexed = indexer.update(shelf_root, emb if meaning else None, index_path=candidate, keyword_only=not meaning,
                                     min_free_bytes=min_free, only=ids, donor_path=donor if meaning else None)
            if indexed.get("code") != "ok" or indexed.get("held"):
                errors["index_not_ready"] += 1
            con = store.connect(candidate, readonly=True)
            try:
                for receipt in receipts:
                    row = con.execute("SELECT edition_hash,state,chunks FROM records WHERE record_id=?",
                                      (receipt["record_id"],)).fetchone()
                    if not row or row[0] != receipt["edition_hash"] or (receipt["dialogue_expected"] and row[2] == 0):
                        errors["receipt_not_indexed"] += 1
            finally:
                con.close()
            checked = verify(shelf_root, candidate)
            if not checked["chunks"] or checked["failed"]:
                errors["citation_not_ready"] += 1
            os.replace(candidate, index_path)
            if mc_index_path and not errors:
                mc_built = build_mc_index(shelf_root, mc_index_path, [r["record_id"] for r in receipts],
                                          career_rules_private, min_free, embedder=emb if meaning else None,
                                          donor_path=Path(index_path))
        except (InventoryLimit, ReceiptMismatch) as exc:
            if isinstance(exc, ReceiptMismatch):
                errors["receipt_mismatch"] += 1
            else:
                errors["run_deadline" if str(exc) == "run_deadline" else "file_limit"] += 1
            indexed, checked = {}, {}
            # Previously public turns may now be private. Retire both derived indexes until rebuilt.
            for target in (index_path, mc_index_path):
                if target:
                    path = Path(target)
                    try:
                        os.replace(path, path.with_name("." + path.name + ".withdrawn"))
                    except FileNotFoundError:
                        pass
                    except OSError:
                        errors["withdraw_failed"] += 1
        except Exception:
            # No raw exceptions or content in operational status.
            errors["run_failed"] += 1
            indexed, checked = {}, {}
        finally:
            candidate.unlink(missing_ok=True)
            # Only our own per-run lock artifact, never source/shelf evidence.
            candidate.with_name(candidate.name + ".lock").unlink(missing_ok=True)
        state = "failed" if errors else "ok"
        report = {"schema": "minimoi.dev-memory-feed/1", "at": utc().isoformat(), "state": state,
                  "coverage": "cos_turns_and_mc_exports_only", "counts": dict(counts), "errors": dict(errors),
                  "index": indexed, "verification": checked, "receipts": receipts, "mc_index": mc_built,
                  "meaning_seed": seed_report,
                  "pruning": "disabled_no_source_or_edition_deletion"}
        status.write_json_atomic(jobs_root, "dev-memory-feed-report.json", report)
        status.finish_run(jobs_root, JOB, running, state=state, now=utc(), exit_code=int(bool(errors)),
                          summary="Dev chat capture and citation check", results={
                              "capture": "failed" if errors else "ok", "coverage": "chat_only",
                              "pruning": "disabled", "errors": str(sum(errors.values()))},
                          next_due_by=utc() + timedelta(minutes=10), success=not errors)
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("cos-root", "mc-root", "shelf-root", "index-path", "jobs-root"):
        parser.add_argument("--" + name, required=True, type=Path)
    parser.add_argument("--mc-index-path", type=Path, help="also publish MC's career-filtered index here (#594)")
    parser.add_argument("--career-rules-private", type=Path, help="the host's private career rules (0600, never in git)")
    parser.add_argument("--embedder-url", help="#660: the pinned embedder (http://vault-embedder:11434): meaning indexes")
    args = parser.parse_args()
    os.umask(0o077)
    result = run(**vars(args))
    print(json.dumps({"state": result["state"], "counts": result.get("counts", {}), "errors": result.get("errors", {}),
                      "mc_index": result.get("mc_index", {}).get("code")}))
    return 0 if result["state"] == "ok" else 1


if __name__ == "__main__":
    raise SystemExit(main())
