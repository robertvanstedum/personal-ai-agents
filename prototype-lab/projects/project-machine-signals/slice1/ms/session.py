"""Actions on a live run, shared by the scenario runner and the manual command line.
State lives in the database and Kafka, so each command line call is a fresh process: a natural restart."""
import time
from datetime import timedelta

from . import commands, common, timers
from .gateway import Gateway, Rejected
from .intents import limit_reached
from .pipeline import Pipeline


class Session:
    def __init__(self):
        self.conn = common.connect()
        self.fleet = common.load_fleet()
        self.gw = Gateway()
        self.pipe = Pipeline()
        self.devices = {m: d for d, m in self.gw.devices.items()}

    # ---- time -------------------------------------------------------------------------------
    def clock(self):
        return common.get_clock(self.conn)

    def date(self):
        return self.clock().astimezone(common.site_tz(self.fleet)).strftime("%Y-%m-%d")

    def local(self, hm):
        return common.at_local(self.date(), hm, self.fleet)

    def goto(self, target, dispatch=True):
        """Settle the pipeline, then move the virtual clock (timers fire in order), then settle again.
        dispatch=False keeps relay and notifier idle, so a scenario can hold messages back."""
        self.pipe.drain(dispatch=dispatch)
        timers.advance_to(self.conn, target)
        self.pipe.drain(dispatch=dispatch)

    # ---- inputs -----------------------------------------------------------------------------
    def _next_seq(self, machine, ctrl, boot):
        r = self.conn.execute("SELECT max(sequence) AS s FROM events WHERE machine_id=%s AND controller=%s AND boot_generation=%s",
                              (machine, ctrl, boot)).fetchone()["s"]
        return (r or 100) + 1

    def _next_event_no(self):
        return self.conn.execute("SELECT count(*) AS n FROM events").fetchone()["n"] + 1

    def emit(self, machine, faults, at=None, complete=True, event_id=None, seq=None, boot=1, repeat=1, every="0s",
             controller="engine", dispatch=True, commit=True):
        if at:
            self.goto(self.local(at), dispatch=dispatch)
        start = self.clock()
        every_td = common.dur(every)
        n_ev = self._next_event_no()
        nxt = seq or self._next_seq(machine, controller, boot)
        acks = []
        for k in range(repeat):
            observed = start + every_td * (k + 1) if repeat > 1 else start
            rec = {"schema_version": "1.0", "event_id": event_id if (event_id and repeat == 1) else f"E-{n_ev + k:04d}",
                   "device_id": self.devices[machine], "machine_id": machine,
                   "installation_epoch": self.fleet["installation_epoch"], "boot_generation": boot,
                   "sequence": nxt + k, "report_type": "active_faults", "complete": complete, "controller": controller,
                   "faults": [{"code": s, "failure_mode": f} for s, f in faults], "observed_at": observed.isoformat()}
            acks.append(self.gw.submit(rec))
        self.pipe.drain(dispatch=dispatch, commit=commit)
        if repeat > 1:
            timers.advance_to(self.conn, start + every_td * repeat)
            self.pipe.drain(dispatch=dispatch)
        return acks

    def resend(self, event_id, dispatch=True, commit=True):
        """Submit a stored record again, unchanged, as a device retry would."""
        row = self.conn.execute("SELECT body FROM events WHERE event_id=%s", (event_id,)).fetchone()
        if not row:
            raise SystemExit(f"no stored event {event_id}")
        rec = dict(row["body"])
        rec.pop("received_at", None)
        ack = self.gw.submit(rec)
        self.pipe.drain(dispatch=dispatch, commit=commit)
        return ack

    def emit_invalid(self, machine, at=None, set=None, remove=(), controller="engine"):
        """Submit a record that is wrong on purpose. The gateway must refuse it; nothing may reach Kafka."""
        if at:
            self.goto(self.local(at))
        rec = {"schema_version": "1.0", "event_id": f"BAD-{self.conn.execute('SELECT count(*) AS n FROM gateway_rejections').fetchone()['n'] + 1:03d}",
               "device_id": self.devices[machine], "machine_id": machine,
               "installation_epoch": self.fleet["installation_epoch"], "boot_generation": 1,
               "sequence": self._next_seq(machine, controller, 1), "report_type": "active_faults", "complete": True,
               "controller": controller, "faults": [], "observed_at": self.clock().isoformat()}
        rec.update(set or {})
        for k in remove:
            rec.pop(k, None)
        try:
            self.gw.submit(rec)
        except Rejected as e:
            self.pipe.drain()
            return {"result": "rejected", "reason": str(e)}
        raise SystemExit("the gateway accepted an invalid record")

    def emulator(self, fleet, rate, minutes):
        """The emulator's caps. Reaching one refuses the run and records it; nothing is started."""
        pol = common.load_policy(self.conn)
        now = self.clock()
        refused = []
        for name, value, cap in (("max_fleet_size", fleet, pol["max_fleet_size"]),
                                 ("max_event_rate", rate, pol["max_event_rate"]),
                                 ("max_run_time", minutes, common.dur(pol["max_run_time"]).total_seconds() / 60)):
            if value > cap:
                limit_reached(self.conn, now, name, None, requested=value, cap=cap)
                refused.append(name)
        return {"result": "refused" if refused else "allowed", "limits": refused}

    def hold_sends(self, where="before_call"):
        self.pipe.notifier.hold_sends(where)

    def release_sends(self):
        self.pipe.notifier.release_sends()
        self.pipe.drain()

    def relay_fault(self, mode):
        self.pipe.relay.fault = None if mode in (None, "none") else mode

    # ---- commands from people ---------------------------------------------------------------
    def _cmd_id(self, kind, case):
        n = self.conn.execute("SELECT count(*) AS n FROM actions").fetchone()["n"] + 1
        return f"C-{n:03d}-{kind}-{case}"

    def acknowledge(self, case, actor, at=None, command_id=None):
        if at:
            self.goto(self.local(at))
        r = commands.acknowledge(self.conn, command_id or self._cmd_id("ack", case), case, actor)
        self.pipe.drain()
        return r

    def assign(self, case, to, by, at=None, command_id=None):
        if at:
            self.goto(self.local(at))
        r = commands.assign(self.conn, command_id or self._cmd_id("assign", case), case, to, by)
        self.pipe.drain()
        return r

    def complete_work_order(self, work_order, actor, note, at=None, command_id=None):
        if at:
            self.goto(self.local(at))
        r = commands.complete_work_order(self.conn, command_id or self._cmd_id("wo", work_order), work_order, actor, note)
        self.pipe.drain()
        return r

    def real(self):
        return self.conn.execute("SELECT clock_real FROM run").fetchone()["clock_real"]

    def wait(self, seconds):
        """Real-clock runs only (T-21): let real time pass; due timers fire at their time; the pipeline keeps draining."""
        end = time.time() + seconds
        while True:
            timers.advance_to(self.conn, common.get_clock(self.conn))
            self.pipe.drain()
            if time.time() >= end:
                return
            time.sleep(0.2)

    def advance(self, to=None, by=None):
        target = self.local(to) if to else self.clock() + common.dur(by)
        self.goto(target)

    def restart_evaluator(self):
        self.pipe.restart_evaluator()

    def close(self):
        self.pipe.close()
        self.gw.conn.close()
        self.conn.close()
