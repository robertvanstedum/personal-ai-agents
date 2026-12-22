#!/usr/bin/env python3
"""One command: sanitized local files in, HTML and totals.json out."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "r2"))

import accounting  # noqa: E402
import html_render
import historical
import restart_report


def _write(out_dir: Path, report: dict, html: str):
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "totals.json").write_text(html_render.dumps(report))
    (out_dir / "report.html").write_text(html)
    return out_dir / "report.html", out_dir / "totals.json"


def run_historical(manifest, out_dir):
    inputs = manifest["inputs"]
    report = historical.build_historical(
        inputs["asks"],
        inputs["timings"],
        inputs.get("host"),
    )
    html = html_render.render_historical(report)
    return report, html, _write(out_dir, report, html)


def _restart_events(rows):
    mapped = []
    for row in rows:
        kind = row["kind"]
        if kind in {"committed", "reply", "usage"}:
            mapped.append({
                "instance": row["instance"],
                "event": row["event"],
                "kind": kind,
                "work": row["work"],
                "ask": row["ask"],
                "source_at": row["source_at"],
                "attempt": row.get("attempt"),
                "spend_micros": row.get("spend_micros"),
                "resolved": False,
            })
        elif kind == "api_error":
            mapped.append({
                "instance": row["instance"],
                "event": row["event"],
                "kind": "attempt",
                "work": row["work"],
                "ask": row["ask"],
                "source_at": row["source_at"],
                "attempt": row.get("attempt"),
                "spend_micros": None,
                "resolved": False,
            })
        elif kind == "api_ok":
            mapped.append({
                "instance": row["instance"],
                "event": row["event"],
                "kind": "attempt",
                "work": row["work"],
                "ask": row["ask"],
                "source_at": row["source_at"],
                "attempt": row.get("attempt"),
                "spend_micros": None,
                "resolved": True,
            })
    return mapped


def run_r2(manifest, out_dir):
    rows = json.loads(Path(manifest["inputs"]["source"]).read_text())
    joined = accounting.join_asks(rows)
    restart = restart_report.restart_report(
        _restart_events(rows),
        [],
        "2026-12-17T18:00:00Z",
        120,
    )
    report = {
        "provenance": manifest.get("provenance", "synthetic-r2"),
        "sample": "synthetic fixture",
        "source_rows": joined["source_rows"],
        "unique_events": joined["unique_events"],
        "asks": joined["asks"],
        "tokens": joined["tokens"],
        "spend_micros": joined["spend_micros"],
        "rows": joined["rows"],
        "historical_36_included": joined["historical_36_included"],
        "restart": restart,
        "spending": {
            "known_micros": joined["spend_micros"],
            "coverage": "partial",
            "display": f"{joined['spend_micros']} micros",
            "unpriced_asks": [row["ask"] for row in joined["rows"] if row["spend_micros"] is None],
            "unknown_retry_cost": True,
        },
        "g1_false_start_present": any(
            row.get("idle_start_over_10s") is False and "started" in row.get("missing", [])
            for row in joined["rows"]
        ),
        "invented_http_200": any(200 in (row.get("http_status") or []) for row in joined["rows"]),
        "missing_sources": ["worker heartbeat", "host snapshot", "plan vs api billing"],
    }
    html = html_render.render_r2(report)
    return report, html, _write(out_dir, report, html)


def load_manifest(path):
    text = Path(path).read_text()
    manifest = json.loads(text)
    base = Path(path).resolve().parent
    inputs = {}
    for key, value in manifest.get("inputs", {}).items():
        candidate = Path(value)
        inputs[key] = str(candidate if candidate.is_absolute() else (base / candidate).resolve())
    manifest["inputs"] = inputs
    return manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description="Read-only operational report")
    parser.add_argument("manifest")
    parser.add_argument("--out", default=None)
    args = parser.parse_args(argv)
    manifest = load_manifest(args.manifest)
    out_dir = Path(args.out) if args.out else Path(args.manifest).resolve().parent / "out"
    kind = manifest.get("kind")
    if kind == "historical_asks":
        report, _, written = run_historical(manifest, out_dir)
    elif kind == "r2_events":
        report, _, written = run_r2(manifest, out_dir)
    else:
        raise SystemExit("unknown manifest kind")
    sys.stdout.write(json.dumps({"out": [str(path) for path in written], "provenance": report.get("provenance")}) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
