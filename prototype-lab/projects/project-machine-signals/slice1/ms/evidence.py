"""Export a run's evidence: manifest, expected and actual ledgers, difference report, case trail."""
import json
import subprocess
import sys
from datetime import datetime, timezone

from . import common, ledger, trailpage


def revision():
    def git(*a):
        return subprocess.run(["git", "-C", str(common.ROOT), *a], capture_output=True, text=True).stdout.strip()
    return {"commit": git("rev-parse", "HEAD"), "dirty": bool(git("status", "--porcelain", "--", ".")),
            "branch": git("rev-parse", "--abbrev-ref", "HEAD")}


def policy_record(scen):
    """The policy this run really used (read from the run row), beside what the scenario asked for, and whether they agree."""
    conn = common.connect()
    try:
        persisted = common.load_policy(conn)
    finally:
        conn.close()
    requested = {"profile": scen.get("profile", "realistic"), "overrides": scen.get("policy") or {}}
    wanted = common.build_policy(requested["profile"], requested["overrides"])
    return {"policy_profile": persisted["policy_profile"], "policy": persisted, "policy_requested": requested,
            "policy_matches_request": persisted == wanted}


def export(out, name, run_id, scen, expected, actual, diffs):
    d = out / name
    d.mkdir(parents=True, exist_ok=True)
    manifest = {
        "scenario": name, "title": scen["title"], "stories": scen["stories"], "run_id": run_id, "seed": scen["seed"],
        "exported_at": datetime.now(timezone.utc).isoformat(), "revision": revision(),
        **policy_record(scen), "topics": [common.TOPIC_IN, common.TOPIC_OUT], "python": sys.version.split()[0],
        "result": "PASS" if not diffs else "FAIL", "differences": len(diffs),
        "note": "Expected ledger was written by the same author from the stories before the code existed; not independently reviewed.",
    }
    (d / "manifest.json").write_text(json.dumps(manifest, indent=1) + "\n")
    (d / "expected.json").write_text(json.dumps(expected, indent=1) + "\n")
    (d / "actual.json").write_text(json.dumps(actual, indent=1) + "\n")
    (d / "difference_report.md").write_text(ledger.report(name, diffs))
    trailpage.write(d / "case_trail.html")
