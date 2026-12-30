"""Hand-run CLI. Requires an allowlist path. No default live roots."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from core.grok_build_capture.collector import collect, suppress
from core.grok_build_capture.mapping import map_record_to_turns
from core.grok_build_capture.parser import ParseError, parse_record


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="grok-build-capture")
    sub = parser.add_subparsers(dest="cmd", required=True)

    collect_p = sub.add_parser("collect")
    collect_p.add_argument("--allowlist", required=True)
    collect_p.add_argument("--dry-run", action="store_true")

    parse_p = sub.add_parser("parse")
    parse_p.add_argument("--file", required=True)

    map_p = sub.add_parser("map")
    map_p.add_argument("--file", required=True)

    sup = sub.add_parser("suppress")
    sup.add_argument("--allowlist", required=True)
    sup.add_argument("--record-id", required=True)
    sup.add_argument("--content-sha256", required=True)
    sup.add_argument("--authority", required=True)

    args = parser.parse_args(argv)
    if args.cmd == "collect":
        result = collect(Path(args.allowlist), dry_run=args.dry_run)
        json.dump({k: result[k] for k in result if k != "listing"}, sys.stdout, indent=1, sort_keys=True)
        sys.stdout.write("\n")
        return 0 if result.get("status") in {"ok", "warn", "dry_run"} else 1
    if args.cmd == "parse":
        try:
            record = parse_record(Path(args.file))
        except ParseError as exc:
            json.dump({"ok": False, "code": exc.code}, sys.stdout)
            sys.stdout.write("\n")
            return 2
        json.dump({"ok": True, "record_id": record["record_id"], "kind": record["kind"]}, sys.stdout)
        sys.stdout.write("\n")
        return 0
    if args.cmd == "map":
        record = parse_record(Path(args.file))
        turns = map_record_to_turns(record)
        json.dump({"turns": [{"speaker": t["speaker"], "speaker_basis": t["speaker_basis"]} for t in turns]}, sys.stdout)
        sys.stdout.write("\n")
        return 0
    if args.cmd == "suppress":
        result = suppress(
            Path(args.allowlist),
            record_id=args.record_id,
            content_sha256=args.content_sha256,
            authority=args.authority,
        )
        json.dump(result, sys.stdout, indent=1, sort_keys=True)
        sys.stdout.write("\n")
        return 0 if result.get("status") == "ok" else 1
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
