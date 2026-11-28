#!/usr/bin/env python3
"""Offline registry coverage audit (WS3 C3.2, smallest slice). Reads saved inputs only; runs no command.

    python3 scripts/jobs/coverage_audit.py --bindings B.json --services S.json --observations O1.json [O2.json ...] \
        --private-report R.json [--public-metrics M.prom] [--max-age-s N]

The private report holds one row per target or unbound observed identity (native identities included: keep it
private). The public output is counts only, ``minimoi_registry_coverage{host,source,result}``, from the committed alias
allowlist. Exit codes: 0 comparison done (drift is a finding, not a failure); 2 an input broke the contract (a fixed
code is printed, never an input value).
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from core.jobs import coverage, registry  # noqa: E402


def run(argv=None, now=None, out=sys.stdout, err=sys.stderr) -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--bindings", required=True)
    p.add_argument("--services", required=True)
    p.add_argument("--observations", nargs="+", required=True)
    p.add_argument("--private-report", required=True)
    p.add_argument("--public-metrics")
    p.add_argument("--max-age-s", type=int)
    p.add_argument("--registry")
    a = p.parse_args(argv)
    now = now or datetime.now(timezone.utc)
    try:
        reg = registry.load(a.registry or None)
        services = coverage.parse_services(json.loads(Path(a.services).read_text("utf-8")))
        targets, scopes = coverage.parse_bindings(json.loads(Path(a.bindings).read_text("utf-8")), reg, services)
        envelopes = [coverage.parse_envelope(json.loads(Path(o).read_text("utf-8"))) for o in a.observations]
        rows = coverage.compare(reg, services, targets, scopes, envelopes, now,
                                {"max_age_s": a.max_age_s} if a.max_age_s else None)
    except coverage.CoverageInputError as exc:
        print(f"coverage_audit: input refused ({exc})", file=err)
        return 2
    except (OSError, ValueError, registry.RegistryError):
        print("coverage_audit: input unreadable", file=err)
        return 2
    Path(a.private_report).write_text(json.dumps({"schema_version": 1, "compared_at": now.isoformat(),
                                                  "historical": not a.max_age_s, "rows": rows}, indent=1) + "\n")
    aliases = json.loads((REPO / "config/metrics_public_aliases.json").read_text("utf-8"))
    counts, dropped = coverage.public_counts(rows, aliases)
    lines = ["# HELP minimoi_registry_coverage Coverage comparison results by host, source and result (counts only).",
             "# TYPE minimoi_registry_coverage gauge"]
    lines += [f'minimoi_registry_coverage{{host="{h}",result="{r}",source="{s}"}} {n}'
              for (h, s, r), n in sorted(counts.items())]
    lines += ["# HELP minimoi_registry_coverage_dropped Rows left out: host or source not in the alias allowlist.",
              "# TYPE minimoi_registry_coverage_dropped gauge", f"minimoi_registry_coverage_dropped {dropped}"]
    if a.public_metrics:
        Path(a.public_metrics).write_text("\n".join(lines) + "\n")
    print(f"coverage_audit: {len(rows)} rows compared", file=out)
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
