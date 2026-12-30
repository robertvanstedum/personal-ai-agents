#!/usr/bin/env python3
"""Make one Scan for the web page that asked for it (research_routes.api_research_generate_scan).

Serves specs/curator-scan-reads-article-2026-12-30.md. The request file holds an article ID and the owner's words. The
article itself is resolved here, from Curator's stores. The last line printed is the result, which the status route reads.
"""

import argparse
import json
import sys
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from domains.curator import article_store
from domains.curator.article_reader import NotRead
from domains.curator.curator_feedback import generate_scan, regenerate_scans_index


def _update_history(article, output_path: str) -> None:
    """Best-effort compatibility update for the legacy history index."""
    history_path = REPO_ROOT / "curator_history.json"
    if not history_path.exists():
        return

    try:
        history = json.loads(history_path.read_text())
        item = history.setdefault(article.hash_id, {})
        for key in ("title", "url", "source", "category"):
            item.setdefault(key, getattr(article, key))
        item["bookmarked"] = True
        item["deep_dive_path"] = output_path

        tmp_path = history_path.with_suffix(".json.tmp")
        tmp_path.write_text(json.dumps(history, indent=2))
        tmp_path.replace(history_path)
    except Exception as exc:
        print(f"History compatibility update skipped: {exc}", file=sys.stderr)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--payload", required=True)
    args = parser.parse_args()
    payload = json.loads(Path(args.payload).read_text())

    try:
        article = article_store.resolve(payload["hash_id"])
        _, _, output_path = generate_scan(article, payload["interest"], payload.get("focus") or None)
    except (NotRead, article_store.ArticleNotFound) as refusal:
        print(json.dumps({"refused": True, "message": str(refusal)}))
        return 1
    if not output_path:
        print("Scan generation returned no output", file=sys.stderr)
        return 1

    _update_history(article, output_path)
    regenerate_scans_index()
    print(json.dumps({
        "ok": True,
        "hash_id": article.hash_id,
        "view_url": f"/research/scan/{article.hash_id}",
    }))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
