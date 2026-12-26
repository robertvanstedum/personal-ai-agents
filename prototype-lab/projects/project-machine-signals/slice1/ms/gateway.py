"""Gateway: validate, check the device may speak for the machine, store to Kafka, then acknowledge.

Slice 1: a fixed device-to-machine fixture and a fixed installation epoch. Anything invalid is
rejected and counted; quarantine and the wrong-machine test are slice 2.
"""
import json
from datetime import datetime, timezone

from confluent_kafka import Producer

from . import common

REPORT_TYPES = {"active_faults", "snapshot", "telemetry"}
REQUIRED = ("schema_version", "event_id", "device_id", "machine_id", "installation_epoch",
            "boot_generation", "sequence", "report_type", "complete", "controller", "faults", "observed_at")


class Rejected(Exception):
    pass


class Gateway:
    def __init__(self):
        self.fleet = common.load_fleet()
        self.devices, self.machines = common.registry(self.fleet)
        self.epoch = self.fleet["installation_epoch"]
        self.rejected = 0
        self.conn = common.connect()
        self.producer = Producer({"bootstrap.servers": common.BOOTSTRAP, "acks": "all",
                                  "enable.idempotence": True, "linger.ms": 0,
                                  "broker.address.family": "v4"})

    def validate(self, rec):
        for k in REQUIRED:
            if k not in rec:
                raise Rejected(f"missing field {k}")
        if rec["schema_version"] != "1.0":
            raise Rejected("unsupported schema_version")
        if self.devices.get(rec["device_id"]) != rec["machine_id"]:
            raise Rejected("device may not speak for this machine")
        if rec["installation_epoch"] != self.epoch:
            raise Rejected("wrong installation epoch")
        if rec["report_type"] not in REPORT_TYPES:
            raise Rejected("bad report_type")
        if not isinstance(rec["faults"], list) or not all(
                isinstance(f, dict) and {"code", "failure_mode"} <= set(f) for f in rec["faults"]):
            raise Rejected("bad faults list")
        # Types matter: a string "false" must never be read as a complete report that clears a live fault.
        if type(rec["complete"]) is not bool:
            raise Rejected("complete must be true or false")
        if not all(type(f["code"]) is int and type(f["failure_mode"]) is int for f in rec["faults"]):
            raise Rejected("fault code and failure_mode must be whole numbers")
        for k in ("boot_generation", "sequence", "installation_epoch"):
            if type(rec[k]) is not int:
                raise Rejected(f"{k} must be a whole number")
        for k in ("event_id", "device_id", "machine_id", "controller"):
            if type(rec[k]) is not str or not rec[k]:
                raise Rejected(f"{k} must be text")
        datetime.fromisoformat(rec["observed_at"])

    def submit(self, rec):
        """Returns the acknowledgement only after Kafka has stored the record."""
        try:
            self.validate(rec)
        except (Rejected, ValueError, TypeError) as e:
            self.rejected += 1
            self.conn.execute("INSERT INTO gateway_rejections (reason) VALUES (%s)", (str(e),))
            raise Rejected(str(e)) from e
        rec = dict(rec, received_at=datetime.now(timezone.utc).isoformat())
        result = {}

        def cb(err, msg):
            result["err"], result["msg"] = err, msg

        self.producer.produce(common.TOPIC_IN, key=rec["machine_id"], value=json.dumps(rec), on_delivery=cb)
        self.producer.flush(15)
        if result.get("err") or "msg" not in result:
            raise RuntimeError(f"not stored: {result.get('err')}")
        m = result["msg"]
        return {"event_id": rec["event_id"], "partition": m.partition(), "offset": m.offset()}
