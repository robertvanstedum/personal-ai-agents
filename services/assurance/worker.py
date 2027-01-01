"""Foreground local worker. Blocks on the private socket or the next due time."""

import select
import threading
from datetime import datetime, timezone
from pathlib import Path

from . import app_inbox
from . import inbox
from .application import run_portal_journey, submit_second_opinion
from .channel import bind_listener, close_listener, handle_connection
from .clock import format_utc, parse_utc
from .constants import RUNS_DIRNAME, WORKER_VERSION
from .engine import Run
from .errors import AssuranceError, RejectedInput
from .judgment import assess
from .library import resolve_fixture
from .progress import readiness, record_progress
from . import state as store


class Worker:
    def __init__(self, state_dir, library_dir, gateway=None, clock=None, applications=False, standing=None, live=None):
        self.state_dir = str(state_dir)
        self.library_dir = str(library_dir)
        self.gateway = gateway
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.applications = bool(applications)
        self.standing = standing
        self.live = live
        self._stop = False
        self._listener = None
        self._sock_path = None
        self._listening = threading.Event()
        self._lock = None

    def wait_listening(self, timeout_s=2.0):
        return self._listening.wait(timeout_s)

    def request_stop(self):
        self._stop = True

    def serve(self):
        Path(self.state_dir).mkdir(parents=True, exist_ok=True)
        self._lock = store.acquire_lock(str(Path(self.state_dir) / "_worker"))
        try:
            self._reconcile()
            self._listener, self._sock_path = bind_listener(self.state_dir)
            record_progress(self.state_dir, last_status="listening", last_request_id=None)
            if self.standing is not None:
                self.standing.start()
            if self.live is not None:
                self.live.start()
            self._listening.set()
            while not self._stop:
                self._drain()
                if self._stop:
                    break
                timeout = self._timeout()
                if timeout == 0:
                    continue
                self._wait(timeout)
        finally:
            if self.standing is not None:
                self.standing.close()
            if self.live is not None:
                self.live.close()
            if self._listener is not None:
                close_listener(self._listener, self._sock_path)
            store.release_lock(self._lock)
            self._listening.clear()
            record_progress(self.state_dir, last_status="stopped")

    def _timeout(self):
        due = inbox.next_due_at(self.state_dir, self.clock())
        if due is None:
            return None
        remaining = (due - self.clock()).total_seconds()
        if remaining <= 0:
            return 0
        return remaining

    def _wait(self, timeout):
        if self._listener is None:
            return
        try:
            readable, _, _ = select.select([self._listener], [], [], timeout)
        except (InterruptedError, ValueError):
            return
        if not readable:
            return
        try:
            conn, _ignored = self._listener.accept()
        except BlockingIOError:
            return
        handle_connection(conn, self._on_message)

    def _on_message(self, message):
        op = (message or {}).get("op")
        if op == "shutdown":
            self._stop = True
            return {"ok": True, "op": "shutdown"}
        if op == "wake":
            return {"ok": True, "op": "wake"}
        if op == "submit":
            item, created = inbox.admit(self.state_dir, message.get("request") or {})
            return {"ok": True, "created": created, "item": _public_item(item)}
        if op == "status":
            item = inbox.load_item(self.state_dir, message.get("request_id"))
            return {"ok": True, "item": _public_item(item)}
        if op == "result":
            item = inbox.load_item(self.state_dir, message.get("request_id"))
            return {"ok": True, "item": _public_item(item), "result": item.get("result"), "judgment": item.get("judgment")}
        if op == "readiness":
            return {"ok": True, "readiness": readiness(self.state_dir)}
        if op == "app-status":
            item = app_inbox.load_item(self.state_dir, message.get("request_id"))
            return {"ok": True, "item": item}
        if op in ("sa_submit", "sa_status", "sa_result"):
            if self.standing is None:
                return {
                    "ok": False,
                    "request_id": (message or {}).get("request_id"),
                    "status": "blocked",
                    "summary": "standing lane not attached",
                }
            return self.standing.handle(message)
        if op in ("live_submit", "live_status", "live_result"):
            if self.live is None:
                return {
                    "ok": False,
                    "request_id": (message or {}).get("request_id"),
                    "status": "blocked",
                    "summary": "live lane not attached",
                }
            return self.live.handle(message)
        raise RejectedInput("unknown_op", "unsupported control operation")

    def _reconcile(self):
        for item in inbox.interrupted(self.state_dir):
            retries = int(item.get("retry_count") or 0) + 1
            item["retry_count"] = retries
            if retries > 1 and not item.get("run_id"):
                item["status"] = "failed"
                item["error"] = {"error": "interrupted", "message": "interrupted run could not be resumed"}
            else:
                item["status"] = "queued"
            inbox.save_item(self.state_dir, item)
            record_progress(self.state_dir, last_status="reconciled", last_request_id=item["request_id"])
        if self.applications:
            for item in app_inbox.interrupted(self.state_dir):
                item["status"] = "queued"
                app_inbox.save_item(self.state_dir, item)
                record_progress(self.state_dir, last_status="reconciled", last_request_id=item["request_id"])

    def _drain(self):
        while not self._stop:
            item = inbox.pick_ready(self.state_dir, self.clock())
            if item is not None:
                self._execute(item)
                continue
            if self.applications:
                app_item = app_inbox.pick_ready(self.state_dir)
                if app_item is not None:
                    self._execute_application(app_item)
                    continue
            return

    def _execute(self, item):
        now = self.clock()
        due = item.get("due_at")
        if due and parse_utc(due) < now:
            item["overdue"] = True
        item["status"] = "running"
        item["started_at"] = format_utc(now)
        accepted = parse_utc(item["accepted_at"]) if item.get("accepted_at") else now
        item["latencies"] = {
            "receipt_to_start_s": max(0.0, (now - accepted).total_seconds()),
        }
        inbox.save_item(self.state_dir, item)
        record_progress(self.state_dir, last_status="running", last_request_id=item["request_id"])
        runs_dir = Path(self.state_dir) / RUNS_DIRNAME
        try:
            if item.get("run_id"):
                run = Run.load(str(runs_dir), item["run_id"])
                run.unattended()
                run.save()
            else:
                path, loaded = resolve_fixture(self.library_dir, item["fixture_id"])
                case = loaded["case"]
                if case.get("scenario") != item.get("scenario") or case.get("edition") != item.get("edition"):
                    raise RejectedInput(
                        "fixture_scenario_mismatch",
                        "library fixture does not match the admitted scenario edition",
                    )
                run = Run.start(str(path), str(runs_dir))
                run.unattended()
                run.save()
                item["run_id"] = run.run_id
            record = run.snapshot()
            item["result"] = {
                "evidence_kind": "replay",
                "run_id": run.run_id,
                "cutoff": record.get("cutoff"),
                "flags": record.get("flags"),
                "consequence": record.get("consequence"),
                "next_action": record.get("next_action"),
                "service_version": record.get("service_version"),
                "worker_version": WORKER_VERSION,
            }
            if self.gateway is not None:
                item["judgment"] = assess(self.state_dir, record, self.gateway)
            item["status"] = "completed"
            item["completed_at"] = format_utc(self.clock())
            started = parse_utc(item["started_at"])
            done = parse_utc(item["completed_at"])
            item["latencies"]["execution_s"] = max(0.0, (done - started).total_seconds())
        except AssuranceError as exc:
            item["status"] = "failed"
            item["error"] = exc.as_dict()
            item["completed_at"] = format_utc(self.clock())
        inbox.save_item(self.state_dir, item)
        record_progress(self.state_dir, last_status=item["status"], last_request_id=item["request_id"])

    def _execute_application(self, item):
        now = self.clock()
        item["status"] = "running"
        item["started_at"] = format_utc(now)
        app_inbox.save_item(self.state_dir, item)
        record_progress(self.state_dir, last_status="running", last_request_id=item["request_id"])
        root = Path(self.state_dir) / "application" / item["request_id"]
        try:
            if item.get("profile") == "isolated_portal":
                item["result"] = run_portal_journey(
                    str(root),
                    item["text"],
                    profile="isolated_portal",
                    variant=item.get("variant") or "control",
                )
            else:
                item["result"] = submit_second_opinion(str(root), item["text"], profile="isolated_ledger")
            item["status"] = "completed"
            item["completed_at"] = format_utc(self.clock())
        except AssuranceError as exc:
            item["status"] = "failed"
            item["error"] = exc.as_dict()
            item["completed_at"] = format_utc(self.clock())
        except Exception:
            # Keep the worker alive. The item records a visible failure.
            item["status"] = "failed"
            item["error"] = {"error": "application_failed", "message": "isolated application journey failed"}
            item["completed_at"] = format_utc(self.clock())
        app_inbox.save_item(self.state_dir, item)
        record_progress(self.state_dir, last_status=item["status"], last_request_id=item["request_id"])


def _public_item(item):
    return {
        "request_id": item.get("request_id"),
        "receipt_id": item.get("receipt_id"),
        "status": item.get("status"),
        "fixture_id": item.get("fixture_id"),
        "origin": item.get("origin"),
        "due_at": item.get("due_at"),
        "accepted_at": item.get("accepted_at"),
        "started_at": item.get("started_at"),
        "completed_at": item.get("completed_at"),
        "overdue": item.get("overdue"),
        "run_id": item.get("run_id"),
        "error": item.get("error"),
        "latencies": item.get("latencies") or {},
    }
