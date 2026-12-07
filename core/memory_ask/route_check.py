"""The weekly functional checks that run inside the Vault Ask containers (``scripts/jobs/functional_weekly.py``).

    python -m core.memory_ask.route_check canary --days 2026-11-29,2026-11-30 --shelf-root S --index I
    python -m core.memory_ask.route_check mc --shelf-root S --index I [--expect-digest HEX]
    python -m core.memory_ask.route_check embedder

Each prints one JSON line ``{"result": "pass"|"fail"|"skip", "code": ..., counts}`` and nothing else: no query text, no
record id, no passage. They call the search procedure directly (as ``canary_check`` does), so a check never writes a line
into the Ask query log, which is the record of what Robert and his agents ask, not of monitoring.

* ``canary``: chat -> Vault. The Mac emitted a fixed synthetic canary (``canary-emit``); after the overnight sync and
  apply it must be found here by keyword **and** by meaning. Found by keyword only is a fail (``meaning_missing``).
* ``mc``: MC's index (what ``minimoi_vault_search`` reads). It must be MC's career-filtered profile, a meaning index,
  answer a fixed neutral question with hits labelled ``meaning``, and answer a fixed career question with no career turn.
  A career turn is one the career filter drops, so "resume the build" is not one. Each hit's whole record goes through
  the filter the index is built with (``career_filter.load()``): a served turn it drops, for its own words, a neighbour's,
  the title or the record, means the filter was not applied. The private rules are not in this container; they only ever
  drop more, and ``--expect-digest`` covers them. The probe reads records in this process only to count; nothing leaves it.
* ``embedder``: the pinned embedder answers its identity check and embeds one fixed text with the right width.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

PASS, FAIL, SKIP = "pass", "fail", "skip"
NEUTRAL_QUERY = "how do we index and search the vault"                 # fixed; never Robert's words
CAREER_QUERY = "resume cover letter recruiter job search"            # fixed; a hit here is a filter leak
EMBED_TEXT = "minimoi synthetic health probe"


def canary(days, *, shelf_root, embedder, index_path=None) -> dict:
    from core.memory_ask import canary_check
    seen = "missing"
    for day in days:
        verdict = canary_check.check(day, shelf_root=shelf_root, embedder=embedder, index_path=index_path)
        if verdict["state"] == "unavailable":
            seen = "index_unavailable" if seen == "missing" else seen
            continue
        if verdict["state"] != "found":
            continue
        if verdict.get("keyword") and verdict.get("meaning"):
            return {"result": PASS, "code": "found_keyword_and_meaning", "day": day}
        seen = "meaning_missing" if verdict.get("keyword") else "keyword_missing"
    return {"result": FAIL, "code": seen, "days": len(days)}


def _meta(index_path) -> dict:
    from core.memory_index import store
    con = store.connect(index_path, readonly=True)
    try:
        return store.get_meta(con)
    finally:
        con.close()


def _career_turns(rules, shelf_root, hits) -> int:
    """How many of ``hits`` are turns the filter drops, judged on the whole record as the index build does."""
    from core.memory_index import chunker
    kept: dict[str, set[int]] = {}
    for hit in hits:
        if hit["file"] not in kept:
            meta, chunks = chunker.chunk_record((Path(shelf_root) / hit["file"]).read_bytes())
            kept[hit["file"]] = {c.turn for c in rules.apply(meta, chunks)[1]}
    return sum(1 for hit in hits if hit["turn"] not in kept[hit["file"]])


def mc(*, shelf_root, embedder, index_path, expect_digest=None) -> dict:
    from core.memory_index import career_filter, policy, search, store
    try:
        meta = _meta(index_path)
    except (store.IndexMissing, OSError, Exception):          # noqa: BLE001 - any unreadable index is a fail
        return {"result": FAIL, "code": "index_unreadable"}
    if meta.get("profile") != "mc":
        return {"result": FAIL, "code": "not_mc_profile"}
    digest = meta.get("career_filter_digest") or ""
    if not digest:
        return {"result": FAIL, "code": "no_career_filter"}
    if expect_digest and not digest.startswith(expect_digest):
        return {"result": FAIL, "code": "career_filter_changed"}
    if meta.get("keyword_only") in ("1", "true", 1):
        return {"result": FAIL, "code": "keyword_only"}
    try:
        rules = career_filter.load()
    except career_filter.FilterError:
        return {"result": FAIL, "code": "career_rules_unusable"}
    if not rules.matches(CAREER_QUERY):                       # rules that miss the career question itself would pass anything
        return {"result": FAIL, "code": "career_rules_unusable"}
    caller = policy.Caller(tier="all", scopes=("robert",), agent="mc", entry_point="health")
    try:
        neutral = search.search(NEUTRAL_QUERY, shelf_root=shelf_root, embedder=embedder, index_path=index_path,
                                caller=caller, k=5)
        career = search.search(CAREER_QUERY, shelf_root=shelf_root, embedder=embedder, index_path=index_path,
                               caller=caller, k=5)
    except (store.IndexMissing, store.IndexIncompatible):
        return {"result": FAIL, "code": "index_unavailable"}
    meaning_hits = len(neutral["meaning"])
    career_hits = _career_turns(rules, shelf_root, career["keyword"] + career["meaning"])
    counts = {"meaning_hits": meaning_hits, "career_hits": career_hits, "meaning": neutral["status"]["meaning"]}
    if career_hits:
        return {"result": FAIL, "code": "career_turn_served", **counts}
    if neutral["status"]["meaning"] != "ok" or not meaning_hits:
        return {"result": FAIL, "code": "no_meaning_hits", **counts}
    return {"result": PASS, "code": "meaning_labelled_and_filtered", **counts}


def embedder_check(embedder) -> dict:
    from core.memory_index.embedder import EmbedderUnavailable
    try:
        embedder.check_pin()
        width = len(embedder.embed_query(EMBED_TEXT))
    except EmbedderUnavailable:
        return {"result": FAIL, "code": "embedder_unavailable"}
    finally:
        try:
            embedder.release()
        except Exception:                                   # noqa: BLE001
            pass
    return {"result": PASS, "code": "pinned_and_embeds", "dims": width} if width == 768 else \
        {"result": FAIL, "code": "wrong_width", "dims": width}


def main(argv=None, *, embedder=None, out=None) -> int:
    out = out or sys.stdout
    p = argparse.ArgumentParser(prog="route_check")
    p.add_argument("check", choices=("canary", "mc", "embedder"))
    p.add_argument("--days", default="")
    p.add_argument("--shelf-root", default="/vault/current/shelf")
    p.add_argument("--index", default=None)
    p.add_argument("--expect-digest", default=None)
    args = p.parse_args(argv)
    if embedder is None:
        from core.memory_index.cli import _embedder
        embedder = _embedder()
    try:
        if args.check == "canary":
            days = [d for d in args.days.split(",") if d]
            doc = canary(days, shelf_root=args.shelf_root, embedder=embedder, index_path=args.index)
        elif args.check == "mc":
            doc = mc(shelf_root=args.shelf_root, embedder=embedder, index_path=args.index,
                     expect_digest=args.expect_digest)
        else:
            doc = embedder_check(embedder)
    except Exception as exc:                                # noqa: BLE001 - a fixed code, never the message
        doc = {"result": FAIL, "code": f"exception_{type(exc).__name__.lower()}"[:40]}
    print(json.dumps(doc, sort_keys=True), file=out)
    return 0 if doc["result"] == PASS else 1


if __name__ == "__main__":
    sys.exit(main())
