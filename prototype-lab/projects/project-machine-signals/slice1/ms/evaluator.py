"""Evaluator: one PostgreSQL transaction per event for event, condition, case, intent, outbox and progress.

The Kafka offset is committed only after the database transaction, so a crash in between replays a
harmless duplicate: the progress row for that topic position already exists and the record is skipped.
"""
import json
from datetime import datetime

from . import common, infra
from .intents import (LIVE, SENT, add_occurrence_to_work_order, cancel_pending, create_intent, ensure_work_order,
                      limit_reached, schedule)
from .kafka_io import TopicReader


class Evaluator:
    def __init__(self):
        self.conn = common.connect()
        self.fleet = common.load_fleet()
        self.policy = common.load_policy(self.conn)
        self.devices, self.machines = common.registry(self.fleet)
        p = self.policy
        self.step1, self.step2 = common.dur(p["escalation_step_1"]), common.dur(p["escalation_step_2"])
        self.quiet = common.dur(p["quiet_interval"])
        self.standing = common.dur(p["standing_alarm_after"])
        self.chat_window = common.dur(p["chattering_window"])
        self.reader = TopicReader(common.TOPIC_IN, infra.run_info(self.conn)["group_eval"])

    def drain(self, commit=True):
        return self.reader.drain(self.handle, commit)

    def close(self):
        self.reader.close()
        self.conn.close()

    # One record, one transaction.
    def handle(self, msg):
        rec = json.loads(msg.value())
        c = self.conn
        with c.transaction():
            now = common.get_clock(c)
            fresh = c.execute(
                "INSERT INTO progress (topic, partition, \"offset\", event_id, disposition)"
                " VALUES (%s,%s,%s,%s,'pending') ON CONFLICT DO NOTHING RETURNING 1",
                (msg.topic(), msg.partition(), msg.offset(), rec["event_id"])).fetchone()
            if not fresh:
                common.trail(c, now, "replay_skipped", None, rec["machine_id"], event_id=rec["event_id"],
                             partition=msg.partition(), offset=msg.offset())
                return
            disp = self.apply(rec, now)
            c.execute("UPDATE progress SET disposition=%s WHERE topic=%s AND partition=%s AND \"offset\"=%s",
                      (disp, msg.topic(), msg.partition(), msg.offset()))

    def bind(self, case_id, event_id):
        self.conn.execute("INSERT INTO case_events (case_id, event_id) VALUES (%s,%s) ON CONFLICT DO NOTHING",
                          (case_id, event_id))

    def apply(self, rec, now):
        c = self.conn
        machine, ctrl = rec["machine_id"], rec["controller"]
        observed = datetime.fromisoformat(rec["observed_at"])
        inserted = c.execute(
            "INSERT INTO events (device_id, installation_epoch, event_id, machine_id, controller, boot_generation,"
            " sequence, report_type, complete, body, observed_at, received_wall, disposition)"
            " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'applied')"
            " ON CONFLICT (device_id, installation_epoch, event_id) DO NOTHING RETURNING 1",
            (rec["device_id"], rec["installation_epoch"], rec["event_id"], machine, ctrl, rec["boot_generation"],
             rec["sequence"], rec["report_type"], rec["complete"], json.dumps(rec), observed,
             rec["received_at"])).fetchone()
        key = (rec["device_id"], rec["installation_epoch"], rec["event_id"])
        if not inserted:
            common.trail(c, now, "event_duplicate", None, machine, event_id=rec["event_id"])
            return "duplicate"

        def mark(d):
            c.execute("UPDATE events SET disposition=%s WHERE device_id=%s AND installation_epoch=%s AND event_id=%s",
                      (d, *key))
            return d

        if rec["report_type"] == "telemetry" or not rec["complete"]:
            # Only a complete faults report or snapshot can confirm or clear (event contract).
            common.trail(c, now, "event_ignored", None, machine, event_id=rec["event_id"],
                         reason="telemetry or incomplete report cannot change a fault")
            return mark("ignored")
        cur = c.execute("SELECT boot_generation, sequence FROM cursors WHERE machine_id=%s AND controller=%s FOR UPDATE",
                        (machine, ctrl)).fetchone()
        ordering = (rec["boot_generation"], rec["sequence"])
        if cur and ordering <= (cur["boot_generation"], cur["sequence"]):
            common.trail(c, now, "event_stale", None, machine, event_id=rec["event_id"],
                         newest=[cur["boot_generation"], cur["sequence"]], got=list(ordering))
            return mark("stale")
        c.execute("INSERT INTO cursors (machine_id, controller, boot_generation, sequence) VALUES (%s,%s,%s,%s)"
                  " ON CONFLICT (machine_id, controller) DO UPDATE SET boot_generation=EXCLUDED.boot_generation,"
                  " sequence=EXCLUDED.sequence", (machine, ctrl, *ordering))

        active = {(f["code"], f["failure_mode"]) for f in rec["faults"]}
        touched, changed, repeated = [], False, False
        for spn, fmi in sorted(active):
            kind, case_id = self.on_active(rec, machine, ctrl, spn, fmi, observed, now)
            if case_id and case_id not in touched:
                touched.append(case_id)
            if kind == "repeat":
                repeated = True
            else:
                changed = True
        for cond in c.execute("SELECT spn, fmi FROM conditions WHERE machine_id=%s AND controller=%s"
                              " AND status='Confirmed active' ORDER BY spn, fmi", (machine, ctrl)).fetchall():
            if (cond["spn"], cond["fmi"]) not in active:
                case_id = self.on_clear(rec, machine, ctrl, cond["spn"], cond["fmi"], observed, now)
                if case_id and case_id not in touched:
                    touched.append(case_id)
                changed = True
        disp = "repeat" if repeated and not changed else "applied"
        if disp == "applied":
            for case_id in touched or [None]:      # the event belongs to each case it touched
                common.trail(c, now, "event_applied", case_id, machine, event_id=rec["event_id"], controller=ctrl,
                             faults=sorted(active), observed_at=observed, received_wall=rec["received_at"])
        return mark(disp)

    def on_active(self, rec, machine, ctrl, spn, fmi, observed, now):
        """Returns ("repeat"|"new", case_id)."""
        c = self.conn
        eid = rec["event_id"]
        cond = c.execute("SELECT * FROM conditions WHERE machine_id=%s AND controller=%s AND spn=%s AND fmi=%s FOR UPDATE",
                         (machine, ctrl, spn, fmi)).fetchone()
        if cond and cond["status"] == "Confirmed active":
            c.execute("UPDATE conditions SET last_observed_at=%s WHERE machine_id=%s AND controller=%s AND spn=%s AND fmi=%s",
                      (observed, machine, ctrl, spn, fmi))
            if cond["case_id"]:
                c.execute("UPDATE cases SET repeat_count = repeat_count + 1 WHERE case_id=%s", (cond["case_id"],))
                self.bind(cond["case_id"], eid)
            # Repeats are shown at the time the machine observed them, not when the batch was processed.
            common.trail(c, max(observed, now), "repeat", cond["case_id"], machine,
                         event_id=eid, observed_at=observed)
            return "repeat", cond["case_id"]
        version = cond["version"] + 1 if cond else 1
        info = common.fault_info(self.fleet, spn, fmi)
        if info["severity"] != "critical":
            self._upsert_condition(machine, ctrl, spn, fmi, version, observed, cond["case_id"] if cond else None)
            common.trail(c, now, "condition_changed", cond["case_id"] if cond else None, machine, controller=ctrl,
                         fault=f"{spn}/{fmi}", frm=cond["status"] if cond else "Unknown", to="Confirmed active",
                         version=version)
            return "new", None
        site = self.machines[machine]
        candidate = self.fleet["sites"][site]["supervisor"]
        prior = None
        if cond and cond["case_id"]:
            prior = c.execute("SELECT * FROM cases WHERE case_id=%s FOR UPDATE", (cond["case_id"],)).fetchone()
        reopen = bool(prior and prior["status"] == "Returned to normal" and prior["cleared_at"]
                      and observed < prior["cleared_at"] + self.quiet)
        facts = {"confirmed_at": observed}
        combined = False
        if reopen:
            occ = prior["occurrence"] + 1
            case_id = prior["case_id"]
            pending_cleared = c.execute(
                "SELECT recipient FROM intents WHERE case_id=%s AND occurrence=%s AND purpose='cleared'"
                " AND (status IN ('Pending','Held') OR (status='In flight' AND NOT handed_off)) FOR UPDATE",
                (case_id, prior["occurrence"])).fetchall()
            if any(r["recipient"] == candidate for r in pending_cleared):
                # D-25: one message, "cleared at, returned at, active now". It is the alert for this occurrence.
                combined = True
                facts.update(cleared_at=prior["cleared_at"], returned_at=observed)
            cancel_pending(c, now, case_id, "fault returned")
            c.execute(
                "UPDATE cases SET status='Unacknowledged', occurrence=%s, acknowledged_by=NULL, acknowledged_at=NULL,"
                " escalation_level=0, exhausted=false, fleeting=false, repeat_count=0, revision=revision+1,"
                " first_observed_at=%s, confirmed_at=%s, decided_at=%s, cleared_at=NULL, candidate=%s WHERE case_id=%s",
                (occ, observed, observed, now, candidate, case_id))
            self._upsert_condition(machine, ctrl, spn, fmi, version, observed, case_id)
            common.trail(c, now, "condition_changed", case_id, machine, controller=ctrl, fault=f"{spn}/{fmi}",
                         frm="Cleared", to="Confirmed active", version=version)
            common.trail(c, now, "case_reopened", case_id, machine, occurrence=occ, candidate=candidate, combined=combined)
        else:
            held = c.execute("SELECT count(*) AS n FROM cases WHERE status <> 'Closed'").fetchone()["n"] \
                >= self.policy["max_open_cases"]
            case_id = c.execute("SELECT nextval('case_seq') AS n").fetchone()["n"]
            occ = 1
            c.execute(
                "INSERT INTO cases (case_id, machine_id, controller, spn, fmi, site, severity, status, candidate,"
                " first_observed_at, confirmed_at, decided_at) VALUES (%s,%s,%s,%s,%s,%s,%s,'Unacknowledged',%s,%s,%s,%s)",
                (case_id, machine, ctrl, spn, fmi, site, info["severity"], candidate, observed, observed, now))
            self._upsert_condition(machine, ctrl, spn, fmi, version, observed, case_id)
            common.trail(c, now, "condition_changed", case_id, machine, controller=ctrl, fault=f"{spn}/{fmi}",
                         frm=cond["status"] if cond else "Unknown", to="Confirmed active", version=version)
            common.trail(c, now, "case_opened", case_id, machine, candidate=candidate, status="Unacknowledged")
        self.bind(case_id, eid)
        case = c.execute("SELECT * FROM cases WHERE case_id=%s", (case_id,)).fetchone()
        c.execute("INSERT INTO occurrences (case_id, occurrence, machine_id, controller, spn, fmi, started_at)"
                  " VALUES (%s,%s,%s,%s,%s,%s,%s)", (case_id, occ, machine, ctrl, spn, fmi, observed))
        self._work_orders(case, observed, now)
        if not reopen and held:
            # Recorded, but nobody is paged: the platform, not a person, is told (platform alarms are slice 2).
            limit_reached(c, now, "max_open_cases", case_id)
            common.trail(c, now, "platform_alarm", case_id, machine, reason="open case limit reached; paging held")
            # Paging is held, maintenance monitoring is not: a standing fault still raises its work order.
            schedule(c, now, case, "standing", observed + self.standing)
            return "new", case_id
        if occ > self.policy["max_occurrences_per_case"]:
            # The work order carries it from here: no per-occurrence alert, no escalation steps.
            limit_reached(c, now, "max_occurrences_per_case", case_id, occurrence=occ)
            schedule(c, now, case, "standing", observed + self.standing)
            return "new", case_id
        # Timers start at the decision, even if the provider is unavailable.
        for kind, delta in (("step1", self.step1), ("step2", self.step2)):
            schedule(c, now, case, kind, now + delta)
        schedule(c, now, case, "standing", observed + self.standing)
        create_intent(c, now, case_id, occ, "initial", 0, candidate, trigger_wall=rec["received_at"],
                      facts=facts, combined=combined)
        return "new", case_id

    def _upsert_condition(self, machine, ctrl, spn, fmi, version, observed, case_id):
        self.conn.execute(
            "INSERT INTO conditions (machine_id, controller, spn, fmi, status, version, last_observed_at, case_id)"
            " VALUES (%s,%s,%s,%s,'Confirmed active',%s,%s,%s) ON CONFLICT (machine_id, controller, spn, fmi)"
            " DO UPDATE SET status='Confirmed active', version=EXCLUDED.version, last_observed_at=EXCLUDED.last_observed_at,"
            " case_id=EXCLUDED.case_id", (machine, ctrl, spn, fmi, version, observed, case_id))

    def _work_orders(self, case, observed, now):
        """Chattering: the count of occurrences of this fault on this machine inside the window reaches the setting."""
        c = self.conn
        n = c.execute(
            "SELECT count(*) AS n FROM occurrences WHERE machine_id=%s AND controller=%s AND spn=%s AND fmi=%s"
            " AND started_at > %s AND started_at <= %s",
            (case["machine_id"], case["controller"], case["spn"], case["fmi"], observed - self.chat_window, observed)).fetchone()["n"]
        if n >= self.policy["chattering_count"]:
            wo_id, created = ensure_work_order(c, now, case, "chattering", n)
            if not created:
                add_occurrence_to_work_order(c, now, case)
        else:
            add_occurrence_to_work_order(c, now, case)     # an open one (for example a standing alarm) takes it

    def on_clear(self, rec, machine, ctrl, spn, fmi, observed, now):
        c = self.conn
        cond = c.execute("SELECT * FROM conditions WHERE machine_id=%s AND controller=%s AND spn=%s AND fmi=%s FOR UPDATE",
                         (machine, ctrl, spn, fmi)).fetchone()
        c.execute("UPDATE conditions SET status='Cleared', last_observed_at=%s WHERE machine_id=%s AND controller=%s"
                  " AND spn=%s AND fmi=%s", (observed, machine, ctrl, spn, fmi))
        common.trail(c, now, "condition_changed", cond["case_id"], machine, controller=ctrl, fault=f"{spn}/{fmi}",
                     frm="Confirmed active", to="Cleared", version=cond["version"])
        if not cond["case_id"]:
            return None
        case = c.execute("SELECT * FROM cases WHERE case_id=%s FOR UPDATE", (cond["case_id"],)).fetchone()
        if case["status"] not in LIVE:
            return case["case_id"]
        self.bind(case["case_id"], rec["event_id"])
        fleeting = case["status"] == "Unacknowledged"          # cleared before anyone acknowledged
        cancel_pending(c, now, case["case_id"], "fault cleared")
        c.execute("UPDATE cases SET status='Returned to normal', cleared_at=%s, fleeting=%s, revision=revision+1"
                  " WHERE case_id=%s", (observed, fleeting, case["case_id"]))
        common.trail(c, now, "case_state", case["case_id"], machine, frm=case["status"], to="Returned to normal",
                     reason="trusted clear" + (" before anyone acknowledged: fleeting alarm" if fleeting else ""))
        # A superseded combined alert never reached the recipient. An earlier alert
        # still needs a clear until a clear for that recipient has actually left.
        told = c.execute(
            "SELECT recipient FROM intents WHERE case_id=%s AND purpose <> 'summary'"
            " AND handed_off AND status = ANY(%s) GROUP BY recipient"
            " HAVING max(seq) FILTER (WHERE purpose <> 'cleared')"
            " > coalesce(max(seq) FILTER (WHERE purpose='cleared'), 0) ORDER BY min(seq)",
            (case["case_id"], list(SENT))).fetchall()
        for r in told:
            create_intent(c, now, case["case_id"], case["occurrence"], "cleared", 0, r["recipient"], priority="routine",
                          facts={"cleared_at": observed})
        fresh = c.execute("SELECT * FROM cases WHERE case_id=%s", (case["case_id"],)).fetchone()
        schedule(c, now, fresh, "close_check", observed + self.quiet)      # the case closes itself
        return case["case_id"]
