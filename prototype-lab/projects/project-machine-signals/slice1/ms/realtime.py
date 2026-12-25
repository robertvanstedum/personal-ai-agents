"""T-21: the demo profile on the real clock.

Each scenario runs at actual speed. The outcome (cases, intents, timers, actions, messages, work orders, limits)
must equal the realistic/virtual scenario it names, with every time masked; and the demo profile's own numbers
are measured as gaps (30 s, 90 s, 60 s, 180 s) with a limit on how late a timer may fire.
"""
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from . import common, infra, ledger
from .session import Session

RT = common.ROOT / "scenarios_realtime"
EXPECTED = common.ROOT / "expected"
TIME = re.compile(r"\b\d\d:\d\d(:\d\d)?\b")


def mask(x):
    if isinstance(x, dict):
        return {k: mask(v) for k, v in x.items() if k not in ("scenario", "clock")}
    if isinstance(x, list):
        return [mask(v) for v in x]
    if isinstance(x, str):
        return TIME.sub("T", x)
    return x


def names():
    return sorted(p.stem for p in RT.glob("*.json"))


def secs(a, b):
    return (a - b).total_seconds()


def measure(conn):
    """Gaps between decision and due time, per timer kind, read straight from the database."""
    out = {"step1_after_decision": [], "step2_after_decision": [], "close_after_clear": [], "standing_after_confirm": [],
           "max_timer_lateness": 0.0}
    for r in conn.execute("SELECT t.kind, t.due_at, c.decided_at, c.confirmed_at, c.cleared_at, t.occurrence, c.occurrence AS cur FROM timers t"
                          " JOIN cases c USING (case_id)").fetchall():
        if r["kind"] == "step1":
            out["step1_after_decision"].append(secs(r["due_at"], r["decided_at"]))
        elif r["kind"] == "step2":
            out["step2_after_decision"].append(secs(r["due_at"], r["decided_at"]))
        elif r["kind"] == "close_check" and r["cleared_at"]:
            out["close_after_clear"].append(secs(r["due_at"], r["cleared_at"]))
        elif r["kind"] == "standing":
            out["standing_after_confirm"].append(secs(r["due_at"], r["confirmed_at"]))
    for r in conn.execute("SELECT at, detail FROM trail WHERE kind='timer_fired'").fetchall():
        due = datetime.fromisoformat(r["detail"]["due"])
        out["max_timer_lateness"] = max(out["max_timer_lateness"], secs(r["at"], due))
    return out


def run_one(name):
    scen = json.loads((RT / f"{name}.json").read_text())
    started = time.time()
    run_id = infra.reset_run(name, scen["seed"], datetime.now(timezone.utc), profile=scen["profile"], real_clock=True)
    s = Session()
    try:
        for step in scen["steps"]:
            do = step["do"]
            if do == "emit":
                s.emit(step["machine"], [tuple(f) for f in step["faults"]], complete=step.get("complete", True))
            elif do == "wait":
                s.wait(step["seconds"])
            elif do == "acknowledge":
                s.acknowledge(step["case"], step["as"])
            elif do == "complete_work_order":
                s.complete_work_order(step["work_order"], step["as"], step["note"])
            else:
                raise SystemExit(f"unknown real-time step {do}")
        s.pipe.drain()
        actual = ledger.build(s.conn)
        gaps = measure(s.conn)
    finally:
        s.close()
    elapsed = time.time() - started
    expected = json.loads((EXPECTED / f"{scen['same_as']}.json").read_text())
    diffs = ledger.diff(mask(expected), mask(actual))
    tol = scen["timing_seconds"]
    problems = []
    for k in ("step1_after_decision", "step2_after_decision", "close_after_clear", "standing_after_confirm"):
        for g in gaps[k]:
            if abs(g - tol[k]) > 0.5:
                problems.append(f"{k}: {g:.2f}s, expected {tol[k]}s")
    if gaps["max_timer_lateness"] > tol["max_timer_lateness"]:
        problems.append(f"a timer fired {gaps['max_timer_lateness']:.1f}s late (limit {tol['max_timer_lateness']}s)")
    if elapsed > scen["max_run_seconds"]:
        problems.append(f"run took {elapsed:.0f}s, limit {scen['max_run_seconds']}s")
    return {"scenario": name, "run_id": run_id, "same_outcome_as": scen["same_as"], "outcome_differences": [list(map(str, d)) for d in diffs],
            "timing_problems": problems, "measured_gaps_seconds": {k: (sorted(set(round(x, 2) for x in v)) if isinstance(v, list) else round(v, 2)) for k, v in gaps.items()},
            "elapsed_seconds": round(elapsed, 1), "pass": not diffs and not problems}


def run(which, out=None):
    chosen = names() if which == "all" else [which]
    results = []
    for n in chosen:
        r = run_one(n)
        results.append(r)
        print(("PASS" if r["pass"] else "FAIL"), f" {n}  {r['elapsed_seconds']}s  outcome differences {len(r['outcome_differences'])}, timing problems {len(r['timing_problems'])}")
        for d in r["outcome_differences"][:10]:
            print("   ", d)
        for p in r["timing_problems"]:
            print("   ", p)
    res = {"test": "T-21", "profile": "demo", "clock": "real", "results": results, "pass": all(r["pass"] for r in results),
           "total_seconds": round(sum(r["elapsed_seconds"] for r in results), 1),
           "finished": datetime.now(timezone.utc).isoformat()}
    if out:
        out.mkdir(parents=True, exist_ok=True)
        (out / "t21_realtime.json").write_text(json.dumps(res, indent=1) + "\n")
    return 0 if res["pass"] else 1
