"""Command line: `python -m ms <command>`. See slice1/README.md."""
import argparse
import json
import sys
from pathlib import Path

from . import common, infra, ledger, runner
from .session import Session


def cmd_run(a):
    chosen = runner.names() if a.scenario == "all" else [a.scenario]
    failed = 0
    for name in chosen:
        run_id, scen, expected, actual, diffs = runner.run_scenario(name)
        status = "PASS" if not diffs else "FAIL"
        failed += bool(diffs)
        print(f"{status}  {name}  (run {run_id}, {len(diffs)} difference(s))")
        if diffs:
            print(ledger.report(name, diffs))
        if a.out:
            from . import evidence
            evidence.export(Path(a.out), name, run_id, scen, expected, actual, diffs)
    return 1 if failed else 0


def cmd_repeat(a):
    first = runner.run_scenario(a.scenario)
    second = runner.run_scenario(a.scenario)
    same = first[3] == second[3]
    print(("PASS" if same else "FAIL"), f" {a.scenario} run twice from a clean start: ledgers {'equal' if same else 'differ'}")
    return 0 if same and not first[4] and not second[4] else 1


def cmd_begin(a):
    start = common.at_local(a.date, a.start)
    rid = infra.reset_run("manual", 17, start, profile=a.profile)
    print(f"clean run {rid}; policy profile {common.build_policy(a.profile)['policy_profile']}; virtual clock {a.date} {a.start} site time; topics {common.TOPIC_IN}, {common.TOPIC_OUT}")


def _faults(a):
    return [] if a.clear else [(110, 0)] if a.fault == "coolant" else [(100, 1)]


def cmd_emit(a):
    s = Session()
    try:
        acks = s.emit(a.machine, _faults(a), at=a.at, event_id=a.event_id, seq=a.seq, repeat=a.repeat, every=a.every)
        print(f"stored {len(acks)} event(s); last {acks[-1]}")
        _summary(s)
    finally:
        s.close()


def cmd_resend(a):
    s = Session()
    try:
        print("stored again:", s.resend(a.event_id))
        _summary(s)
    finally:
        s.close()


def cmd_advance(a):
    s = Session()
    try:
        s.advance(to=a.to, by=a.by)
        _summary(s)
    finally:
        s.close()


def cmd_acknowledge(a):
    s = Session()
    try:
        print(s.acknowledge(a.case, a.who, at=a.at, command_id=a.command_id))
        _summary(s)
    finally:
        s.close()


def cmd_assign(a):
    s = Session()
    try:
        print(s.assign(a.case, a.to, a.by, at=a.at, command_id=a.command_id))
        _summary(s)
    finally:
        s.close()


def cmd_complete_work_order(a):
    s = Session()
    try:
        print(s.complete_work_order(a.work_order, a.who, a.note, at=a.at))
        _summary(s)
    finally:
        s.close()


def _summary(s):
    led = ledger.build(s.conn)
    print(f"clock {led['clock']} | events {led['events']}")
    for c in led["cases"]:
        print(f"case {c['case']} {c['machine']} {c['status']} candidate={c['candidate']} acknowledged_by={c['acknowledged_by']} "
              f"at={c['acknowledged']} repeats={c['repeats']} occurrence={c['occ']} exhausted={c['exhausted']} fleeting={c['fleeting']}")
    held = [i for i in led["intents"] if i["status"] == "Held"]
    if held:
        print(f"  held alarms ({len(held)}): " + ", ".join(f"case {i['case']} for {i['recipient']}" for i in held)
              + "  (a summary text says \"see the list\": this is the list)")
    for w in led["work_orders"]:
        print(f"  work order {w['id']} {w['title']} [{w['status']}] reason={w['reason']} occurrences={w['occurrences']}")
    for m in led["provider"]:
        print(f"  provider -> {m['recipient']} ({m['channel']}): {m['body']}")


def cmd_status(a):
    conn = common.connect()
    class S: pass
    s = S(); s.conn = conn
    _summary(s)


def cmd_ledger(a):
    print(json.dumps(ledger.build(common.connect()), indent=1))


def cmd_trail(a):
    from . import trailpage
    out = trailpage.write(Path(a.out))
    print("wrote", out)


def cmd_latency(a):
    from . import latency
    return latency.run(a.samples, a.rate, Path(a.out) if a.out else None)


def cmd_realtime(a):
    from . import realtime
    return realtime.run(a.scenario, Path(a.out) if a.out else None)


def main():
    p = argparse.ArgumentParser(prog="ms")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run a scenario (or all) and compare to its expected ledger")
    r.add_argument("scenario"); r.add_argument("--out"); r.set_defaults(fn=cmd_run)
    r = sub.add_parser("repeat", help="run a scenario twice from a clean start; ledgers must be equal")
    r.add_argument("scenario"); r.set_defaults(fn=cmd_repeat)
    r = sub.add_parser("begin", help="clean start for manual steps")
    r.add_argument("--date", default="2026-12-18"); r.add_argument("--start", default="14:00")
    r.add_argument("--profile", choices=["realistic", "demo"], default=None, help="default: the policy file's policy_profile (demo, artificially short times, D-28); the guide uses realistic")
    r.set_defaults(fn=cmd_begin)
    r = sub.add_parser("emit", help="a machine reports (or, with --clear, reports the fault gone)")
    r.add_argument("--machine", default="M-17"); r.add_argument("--fault", choices=["coolant", "oil"], default="coolant")
    r.add_argument("--clear", action="store_true"); r.add_argument("--at"); r.add_argument("--event-id"); r.add_argument("--seq", type=int)
    r.add_argument("--repeat", type=int, default=1); r.add_argument("--every", default="2s"); r.set_defaults(fn=cmd_emit)
    r = sub.add_parser("resend", help="submit a stored event again, unchanged")
    r.add_argument("--event-id", required=True); r.set_defaults(fn=cmd_resend)
    r = sub.add_parser("advance", help="move the virtual clock; due timers fire")
    g = r.add_mutually_exclusive_group(required=True); g.add_argument("--to"); g.add_argument("--by"); r.set_defaults(fn=cmd_advance)
    r = sub.add_parser("acknowledge"); r.add_argument("--case", type=int, required=True); r.add_argument("--as", dest="who", required=True)
    r.add_argument("--at"); r.add_argument("--command-id"); r.set_defaults(fn=cmd_acknowledge)
    r = sub.add_parser("assign"); r.add_argument("--case", type=int, required=True); r.add_argument("--to", required=True)
    r.add_argument("--by", required=True); r.add_argument("--at"); r.add_argument("--command-id"); r.set_defaults(fn=cmd_assign)
    r = sub.add_parser("complete-work-order"); r.add_argument("--work-order", type=int, required=True)
    r.add_argument("--as", dest="who", required=True); r.add_argument("--note", required=True); r.add_argument("--at")
    r.set_defaults(fn=cmd_complete_work_order)
    r = sub.add_parser("status", help="print the current state"); r.set_defaults(fn=cmd_status)
    r = sub.add_parser("ledger", help="print the actual ledger as JSON"); r.set_defaults(fn=cmd_ledger)
    r = sub.add_parser("trail", help="write the read-only HTML case trail"); r.add_argument("--out", default="evidence/trail.html")
    r.set_defaults(fn=cmd_trail)
    r = sub.add_parser("latency", help="real-speed latency run"); r.add_argument("--samples", type=int, default=1000)
    r.add_argument("--rate", type=float, default=5.0); r.add_argument("--out"); r.set_defaults(fn=cmd_latency)
    r = sub.add_parser("realtime", help="T-21: the demo profile on the real clock (about 6 minutes for all)")
    r.add_argument("scenario", nargs="?", default="all"); r.add_argument("--out"); r.set_defaults(fn=cmd_realtime)
    a = p.parse_args()
    sys.exit(a.fn(a) or 0)


if __name__ == "__main__":
    main()
