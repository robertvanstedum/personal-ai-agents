"""Operator CLI for one sealed local case. No network and no models."""

import argparse
import json
import sys
from pathlib import Path

from .channel import send_message
from .engine import Run, default_until
from .errors import AssuranceError, WorkerUnavailable
from .inbox import admit, load_item
from .progress import readiness
from .report import render_report
from .worker import Worker, _public_item


def _print_json(obj, file=sys.stdout):
    file.write(json.dumps(obj, sort_keys=True, indent=2, ensure_ascii=False) + "\n")


def _fail(exc):
    payload = exc.as_dict() if isinstance(exc, AssuranceError) else {
        "error": "internal",
        "message": str(exc),
        "details": {},
    }
    _print_json(payload, file=sys.stderr)
    _print_json(payload)
    return 2


def _write_optional(path, text, binary=False):
    if path is None:
        return
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    mode = "wb" if binary else "w"
    encoding = None if binary else "utf-8"
    with open(destination, mode, encoding=encoding) as handle:
        handle.write(text)


def cmd_start(args):
    run = Run.start(args.case, args.state_dir)
    record = run.snapshot()
    _print_json({"run_id": run.run_id, "status": run.status, "flags": run.flags(), "time": record["time"]})
    return 0


def cmd_status(args):
    run = Run.load(args.state_dir, args.run_id, case_path=args.case)
    record = run.snapshot()
    _print_json(
        {
            "run_id": run.run_id,
            "status": run.status,
            "flags": run.flags(),
            "time": record["time"],
            "cutoff": record.get("cutoff"),
            "current": record.get("current"),
            "consequence": record.get("consequence"),
            "next_action": record.get("next_action"),
        }
    )
    return 0


def cmd_stop(args):
    run = Run.load(args.state_dir, args.run_id, case_path=args.case)
    run.stop()
    run.save()
    _print_json({"run_id": run.run_id, "status": run.status, "flags": run.flags()})
    return 0


def cmd_advance(args):
    run = Run.load(args.state_dir, args.run_id, case_path=args.case)
    if args.to is not None:
        target = args.to
    else:
        target = run.clock.now_s + args.by
    run.advance_to(target)
    run.save()
    record = run.snapshot()
    _print_json(
        {
            "run_id": run.run_id,
            "status": run.status,
            "flags": run.flags(),
            "time": record["time"],
            "cutoff_recorded": record["flags"]["cutoff_recorded"],
        }
    )
    return 0


def cmd_resume(args):
    run = Run.load(args.state_dir, args.run_id, case_path=args.case)
    target = args.until if args.until is not None else default_until(run.case)
    run.advance_to(target)
    run.save()
    record = run.snapshot()
    _print_json({"run_id": run.run_id, "status": run.status, "flags": run.flags(), "time": record["time"]})
    return 0


def cmd_run(args):
    run = Run.start(args.case, args.state_dir)
    until = args.until
    run.unattended(until_s=until)
    run.save()
    record = run.snapshot()
    if args.export_record:
        _write_optional(args.export_record, json.dumps(record, sort_keys=True, indent=2) + "\n")
    if args.report:
        _write_optional(args.report, render_report(record))
    _print_json(
        {
            "run_id": run.run_id,
            "status": run.status,
            "flags": run.flags(),
            "time": record["time"],
            "cutoff": record.get("cutoff"),
            "current": {
                "delayed_recovery": (record.get("current") or {}).get("delayed_recovery"),
                "observer_effect_open": (record.get("current") or {}).get("observer_effect_open"),
                "chat_persistence": (record.get("current") or {}).get("chat_persistence"),
                "partner_assertions": (record.get("current") or {}).get("partner_assertions"),
            },
            "consequence": record.get("consequence"),
            "next_action": record.get("next_action"),
        }
    )
    return 0


def cmd_export(args):
    run = Run.load(args.state_dir, args.run_id, case_path=args.case)
    record = run.snapshot()
    text = json.dumps(record, sort_keys=True, indent=2) + "\n"
    if args.out:
        _write_optional(args.out, text)
    else:
        sys.stdout.write(text)
    return 0


def cmd_report(args):
    run = Run.load(args.state_dir, args.run_id, case_path=args.case)
    text = render_report(run.snapshot())
    if args.out:
        _write_optional(args.out, text)
    else:
        sys.stdout.write(text + "\n")
    return 0


def cmd_worker(args):
    worker = Worker(args.state_dir, args.library, applications=args.applications)
    try:
        worker.serve()
    except KeyboardInterrupt:
        worker.request_stop()
    return 0


def cmd_submit(args):
    body = {
        "request_id": args.request_id,
        "scenario": "SA-001",
        "edition": 2,
        "fixture_id": args.fixture_id,
        "origin": args.origin,
        "reason": args.reason,
        "due_at": args.due_at,
    }
    item, created = admit(args.state_dir, body)
    woke = False
    try:
        send_message(args.state_dir, {"op": "wake"})
        woke = True
    except WorkerUnavailable:
        woke = False
    _print_json({"created": created, "woke": woke, "item": _public_item(item)})
    return 0


def cmd_request_status(args):
    try:
        reply = send_message(args.state_dir, {"op": "status", "request_id": args.request_id})
        _print_json(reply)
        return 0
    except WorkerUnavailable:
        item = load_item(args.state_dir, args.request_id)
        _print_json({"ok": True, "worker": "unavailable", "item": _public_item(item)})
        return 0


def cmd_result(args):
    try:
        reply = send_message(args.state_dir, {"op": "result", "request_id": args.request_id})
        _print_json(reply)
        return 0
    except WorkerUnavailable:
        item = load_item(args.state_dir, args.request_id)
        _print_json(
            {
                "ok": True,
                "worker": "unavailable",
                "item": _public_item(item),
                "result": item.get("result"),
                "judgment": item.get("judgment"),
            }
        )
        return 0


def cmd_readiness(args):
    _print_json(readiness(args.state_dir))
    return 0


def cmd_shutdown(args):
    reply = send_message(args.state_dir, {"op": "shutdown"})
    _print_json(reply)
    return 0


def cmd_app_submit(args):
    from .application import run_portal_journey, submit_second_opinion

    if args.profile == "isolated_portal":
        out = run_portal_journey(args.ledger, args.text, profile=args.profile, variant=args.variant)
    else:
        out = submit_second_opinion(args.ledger, args.text, profile=args.profile)
    _print_json(out)
    return 0


def cmd_app_run(args):
    from .application import run_portal_journey

    out = run_portal_journey(args.root, args.text, profile=args.profile, variant=args.variant)
    if args.out:
        _write_optional(args.out, json.dumps(out, sort_keys=True, indent=2) + "\n")
    _print_json(out)
    return 0


def cmd_app_admit(args):
    from .app_inbox import admit as admit_app

    body = {
        "request_id": args.request_id,
        "profile": args.profile,
        "text": args.text,
        "origin": args.origin,
        "reason": args.reason,
        "variant": args.variant,
    }
    item, created = admit_app(args.state_dir, body)
    woke = False
    try:
        send_message(args.state_dir, {"op": "wake"})
        woke = True
    except WorkerUnavailable:
        woke = False
    _print_json({"created": created, "woke": woke, "item": item})
    return 0


def cmd_app_status(args):
    from .app_inbox import load_item as load_app

    _print_json(load_app(args.state_dir, args.request_id))
    return 0


def build_parser():
    parser = argparse.ArgumentParser(prog="python -m services.assurance", description="Sealed offline assurance checker")
    sub = parser.add_subparsers(dest="command", required=True)

    start = sub.add_parser("start", help="accept one case at time zero and pause")
    start.add_argument("--case", required=True)
    start.add_argument("--state-dir", required=True)
    start.set_defaults(func=cmd_start)

    status = sub.add_parser("status", help="inspect paused, failed, overdue and incomplete flags")
    status.add_argument("--run-id", required=True)
    status.add_argument("--state-dir", required=True)
    status.add_argument("--case")
    status.set_defaults(func=cmd_status)

    stop = sub.add_parser("stop", help="release the writer and keep durable state")
    stop.add_argument("--run-id", required=True)
    stop.add_argument("--state-dir", required=True)
    stop.add_argument("--case")
    stop.set_defaults(func=cmd_stop)

    advance = sub.add_parser("advance", help="advance the simulated clock")
    advance.add_argument("--run-id", required=True)
    advance.add_argument("--state-dir", required=True)
    advance.add_argument("--case")
    group = advance.add_mutually_exclusive_group(required=True)
    group.add_argument("--to", type=int)
    group.add_argument("--by", type=int)
    advance.set_defaults(func=cmd_advance)

    resume = sub.add_parser("resume", help="resume by run id and advance")
    resume.add_argument("--run-id", required=True)
    resume.add_argument("--state-dir", required=True)
    resume.add_argument("--case")
    resume.add_argument("--until", type=int)
    resume.set_defaults(func=cmd_resume)

    run = sub.add_parser("run", help="unattended start through last due observation")
    run.add_argument("--case", required=True)
    run.add_argument("--state-dir", required=True)
    run.add_argument("--until", type=int)
    run.add_argument("--export-record")
    run.add_argument("--report")
    run.set_defaults(func=cmd_run)

    export = sub.add_parser("export", help="write assurance.run/1")
    export.add_argument("--run-id", required=True)
    export.add_argument("--state-dir", required=True)
    export.add_argument("--case")
    export.add_argument("--out")
    export.set_defaults(func=cmd_export)

    report = sub.add_parser("report", help="write the short private human report")
    report.add_argument("--run-id", required=True)
    report.add_argument("--state-dir", required=True)
    report.add_argument("--case")
    report.add_argument("--out")
    report.set_defaults(func=cmd_report)

    worker = sub.add_parser("worker", help="foreground local worker on a private Unix socket")
    worker.add_argument("--state-dir", required=True)
    worker.add_argument("--library", required=True, help="operator-controlled fixture library")
    worker.add_argument("--applications", action="store_true", help="also drain isolated application requests")
    worker.set_defaults(func=cmd_worker)

    submit = sub.add_parser("submit", help="durably admit an ad hoc or due request")
    submit.add_argument("--state-dir", required=True)
    submit.add_argument("--request-id", required=True)
    submit.add_argument("--fixture-id", required=True)
    submit.add_argument("--origin", required=True, choices=("ad_hoc", "plan"))
    submit.add_argument("--reason", required=True)
    submit.add_argument("--due-at", help="UTC Zulu due time")
    submit.set_defaults(func=cmd_submit)

    req_status = sub.add_parser("request-status", help="inbox status by request id")
    req_status.add_argument("--state-dir", required=True)
    req_status.add_argument("--request-id", required=True)
    req_status.set_defaults(func=cmd_request_status)

    result = sub.add_parser("result", help="functional result and optional judgment")
    result.add_argument("--state-dir", required=True)
    result.add_argument("--request-id", required=True)
    result.set_defaults(func=cmd_result)

    ready = sub.add_parser("readiness", help="worker readiness and backlog, not grades")
    ready.add_argument("--state-dir", required=True)
    ready.set_defaults(func=cmd_readiness)

    shutdown = sub.add_parser("shutdown", help="ask the foreground worker to stop")
    shutdown.add_argument("--state-dir", required=True)
    shutdown.set_defaults(func=cmd_shutdown)

    app_submit = sub.add_parser("app-submit", help="isolated application second-opinion path")
    app_submit.add_argument("--ledger", required=True, help="disposable ledger or portal root")
    app_submit.add_argument("--text", required=True)
    app_submit.add_argument("--profile", default="isolated_ledger")
    app_submit.add_argument("--variant", default="control", choices=("control", "withheld", "incomplete", "weak"))
    app_submit.set_defaults(func=cmd_app_submit)

    app_run = sub.add_parser("app-run", help="run the isolated MiniMoi portal journey and evaluate")
    app_run.add_argument("--root", required=True, help="disposable portal root")
    app_run.add_argument("--text", required=True)
    app_run.add_argument("--profile", default="isolated_portal")
    app_run.add_argument("--variant", default="control", choices=("control", "withheld", "incomplete", "weak"))
    app_run.add_argument("--out")
    app_run.set_defaults(func=cmd_app_run)

    app_admit = sub.add_parser("app-admit", help="admit an ad hoc isolated application request")
    app_admit.add_argument("--state-dir", required=True)
    app_admit.add_argument("--request-id", required=True)
    app_admit.add_argument("--text", required=True)
    app_admit.add_argument("--profile", default="isolated_portal")
    app_admit.add_argument("--origin", required=True, choices=("ad_hoc", "plan"))
    app_admit.add_argument("--reason", required=True)
    app_admit.add_argument("--variant", default="control", choices=("control", "withheld", "incomplete", "weak"))
    app_admit.set_defaults(func=cmd_app_admit)

    app_status = sub.add_parser("app-status", help="isolated application inbox status by request id")
    app_status.add_argument("--state-dir", required=True)
    app_status.add_argument("--request-id", required=True)
    app_status.set_defaults(func=cmd_app_status)
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except AssuranceError as exc:
        return _fail(exc)
