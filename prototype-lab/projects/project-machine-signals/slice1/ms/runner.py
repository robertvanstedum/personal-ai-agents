"""Scenario runner: fixed fleet, roster, seed and virtual clock; runs a script, then compares ledgers."""
import json
from pathlib import Path

from . import common, infra, ledger
from .session import Session

SCEN = common.ROOT / "scenarios"
EXPECTED = common.ROOT / "expected"


def names():
    return sorted(p.stem for p in SCEN.glob("*.json") if not p.name.startswith("."))


def run_scenario(name):
    scen = json.loads((SCEN / f"{name}.json").read_text())
    fleet = common.load_fleet()
    start = common.at_local(scen["date"], scen["start"], fleet)
    run_id = infra.reset_run(name, scen["seed"], start, profile=scen.get("profile", "realistic"),
                             overrides=scen.get("policy"))
    s = Session()
    try:
        for step in scen["steps"]:
            do = step["do"]
            hold = {"dispatch": step.get("dispatch") != "hold", "commit": step.get("evaluator") != "no_commit"}
            if do == "emit":
                s.emit(step["machine"], [tuple(f) for f in step["faults"]], at=step.get("at"),
                       complete=step.get("complete", True), event_id=step.get("event_id"), seq=step.get("seq"),
                       repeat=step.get("repeat", 1), every=step.get("every", "0s"), **hold)
            elif do == "resend":
                s.resend(step["event_id"], **hold)
            elif do == "advance":
                s.advance(to=step.get("to"), by=step.get("by"))
            elif do == "acknowledge":
                s.acknowledge(step["case"], step["as"], at=step.get("at"), command_id=step.get("command_id"))
            elif do == "assign":
                s.assign(step["case"], step["to"], step["by"], at=step.get("at"), command_id=step.get("command_id"))
            elif do == "complete_work_order":
                s.complete_work_order(step["work_order"], step["as"], step["note"], at=step.get("at"))
            elif do == "hold_before_call":
                s.hold_sends("before_call")
            elif do == "hold_response":
                s.hold_sends("before_answer")
            elif do == "release_sends":
                s.release_sends()
            elif do == "relay_fault":
                s.relay_fault(step["mode"])
            elif do == "emit_invalid":
                s.emit_invalid(step["machine"], at=step.get("at"), set=step.get("set"), remove=step.get("remove", ()))
            elif do == "emulator":
                s.emulator(step["fleet"], step["rate"], step["minutes"])
            elif do == "restart_evaluator":
                s.restart_evaluator()
            elif do == "release_dispatch":
                s.pipe.drain()
            else:
                raise SystemExit(f"unknown step {do}")
        s.pipe.drain()
        actual = ledger.build(s.conn)
    finally:
        s.close()
    expected = json.loads((EXPECTED / f"{name}.json").read_text())
    return run_id, scen, expected, actual, ledger.diff(expected, actual)
