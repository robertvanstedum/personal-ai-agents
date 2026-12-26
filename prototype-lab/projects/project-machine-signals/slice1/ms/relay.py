"""Simple polling relay: publish unpublished outbox rows for pending intents to the outbound topic."""
import json

from confluent_kafka import Producer

from . import common


class Relay:
    def __init__(self):
        self.conn = common.connect()
        self.producer = Producer({"bootstrap.servers": common.BOOTSTRAP, "acks": "all", "linger.ms": 0,
                                  "broker.address.family": "v4"})

    fault = None          # test hook: "no_callback" makes the broker never confirm

    def drain(self):
        """Publish unpublished rows. A row is marked published only after the broker confirms it.
        An unconfirmed row stays unpublished and is tried again on the next drain; it is recorded, never hidden."""
        n = 0
        rows = self.conn.execute(
            "SELECT i.intent_id, i.case_id FROM outbox o JOIN intents i USING (intent_id)"
            " WHERE NOT o.published AND NOT o.cancelled AND i.status='Pending' ORDER BY i.seq LIMIT 100").fetchall()
        for r in rows:
            got = []
            if self.fault != "no_callback":
                self.producer.produce(common.TOPIC_OUT, key=str(r["case_id"]),
                                      value=json.dumps({"intent_id": str(r["intent_id"]), "case_id": r["case_id"]}),
                                      on_delivery=lambda e, m, got=got: got.append((e, m)))
            self.producer.flush(15)
            if not got:
                common.trail(self.conn, common.get_clock(self.conn), "relay_unconfirmed", r["case_id"],
                             intent_id=str(r["intent_id"]), reason="no delivery confirmation from the broker; left unpublished")
                continue
            if got[0][0]:
                raise RuntimeError(f"relay publish failed: {got[0][0]}")
            # Confirmed; mark it. A crash before this line republishes, and the notifier skips repeats.
            self.conn.execute("UPDATE outbox SET published=true, published_wall=clock_timestamp() WHERE intent_id=%s",
                              (r["intent_id"],))
            n += 1
        if n and len(rows) == 100:
            n += self.drain()
        return n

    def close(self):
        self.conn.close()
