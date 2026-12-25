"""Reconciliation for unresolved turns. Artificial rows only. No replay, cap or inferred usage."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "r2"))

import accounting
import restart_report
import safeguards


def reconcile(bundle):
    """bundle keys: attempts, settlements, receipts, restart_events, heartbeats, as_of."""
    missing = list(bundle.get("missing_sources") or [])
    settlements = accounting.settle_late(bundle.get("settlements") or [])
    restart = restart_report.restart_report(
        bundle.get("restart_events") or [],
        bundle.get("heartbeats") or [],
        bundle.get("as_of", "2026-12-17T18:00:00Z"),
        bundle.get("stale_after_s", 120),
    )
    unresolved = []
    for row in bundle.get("attempts") or []:
        if row.get("outcome") != "unresolved":
            continue
        unresolved.append({
            "attempt": row.get("attempt"),
            "status": "unresolved",
            "usage_inferred": False,
            "replayed": False,
        })
    receipt_conflicts = []
    receipts = bundle.get("receipts") or []
    try:
        safeguards.render(receipts)
    except ValueError as exc:
        receipt_conflicts.append(str(exc))
    return {
        "unresolved": unresolved,
        "unresolved_count": len(unresolved),
        "settlements": settlements,
        "restart": {
            "last_heartbeat": restart["last_heartbeat"],
            "stale": restart["stale"],
            "stale_interval_s": restart["stale_interval_s"],
            "recovery_at": restart["recovery_at"],
            "queue_age_s": (restart.get("instances") or {}).get("i1", {}).get("queue_age_s"),
            "rewrites_source": restart["rewrites_source"],
        },
        "receipt_conflicts": receipt_conflicts,
        "missing_sources": missing,
        "enforces_caps": False,
        "inferred_usage": False,
        "replayed": False,
    }


def main(argv=None):
    import json
    import sys
    from pathlib import Path
    args = argv if argv is not None else sys.argv[1:]
    if not args:
        raise SystemExit("usage: recon.py BUNDLE.json")
    json.dump(reconcile(json.loads(Path(args[0]).read_text())), sys.stdout, indent=2, sort_keys=True)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()

