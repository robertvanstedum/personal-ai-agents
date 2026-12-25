#!/usr/bin/env python3
"""Alert consumer. Reads machine events, applies two rules, prints alerts.

Rules:  fuelPct < 10      -> WARNING  LOW_FUEL
        coolantC > 110    -> CRITICAL OVERHEAT
It alerts when a machine enters the bad state, not on every reading (a simple throttle).

Things to watch for while you run it:
  - "assigned"/"revoked" lines: Kafka handing partitions to this instance (a rebalance).
  - age=...s on each alert: how old the event was when we got to it. That is what lag feels like.
  - The offset is committed only AFTER the event is handled (at least once).
  - A record that is not valid JSON goes to the topic 'alerts-dlq' and the consumer carries on.
"""
import argparse
import json
import time
from datetime import datetime, timezone

from confluent_kafka import Consumer, Producer

from kafka_client import client_config


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bootstrap", default="localhost:9092")
    ap.add_argument("--topic", default="machine-events")
    ap.add_argument("--group", default="alerts", help="consumer group name")
    ap.add_argument("--name", default="A", help="label for this instance in the output")
    ap.add_argument("--slow", type=float, default=0.0, help="seconds of pretend work per event")
    ap.add_argument("--sns-topic-arn", help="also publish CRITICAL alerts to this Amazon SNS topic")
    args = ap.parse_args()

    sns = None
    if args.sns_topic_arn:
        import boto3
        sns = boto3.client("sns", region_name=args.sns_topic_arn.split(":")[3])

    consumer = Consumer(client_config(args.bootstrap, **{
        "group.id": args.group,
        "auto.offset.reset": "earliest",
        "enable.auto.commit": False,
    }))
    dlq = Producer(client_config(args.bootstrap))

    def on_assign(c, partitions):
        print(f"[{args.name}] assigned partitions {[p.partition for p in partitions]}")

    def on_revoke(c, partitions):
        print(f"[{args.name}] revoked partitions {[p.partition for p in partitions]}")

    consumer.subscribe([args.topic], on_assign=on_assign, on_revoke=on_revoke)

    seen = set()      # event ids handled by THIS process (lost on restart: see the README)
    state = {}        # (machineId, rule) -> True while the machine is in the bad state
    handled = 0
    print(f"[{args.name}] group '{args.group}' reading '{args.topic}'. Ctrl-C to stop.")
    try:
        while True:
            msg = consumer.poll(1.0)
            if msg is None:
                continue
            if msg.error():
                print(f"[{args.name}] error: {msg.error()}")
                continue

            where = f"p{msg.partition()}@{msg.offset()}"
            try:
                e = json.loads(msg.value())
                mid, eid = e["machineId"], e["eventId"]
                fuel, temp = float(e["fuelPct"]), float(e["coolantC"])
                occurred = datetime.fromisoformat(e["occurredAt"])
            except Exception as ex:  # a poison message: park it and move on
                dlq.produce("alerts-dlq", key=msg.key(), value=msg.value(),
                            headers=[("reason", str(ex).encode()), ("source", where.encode())])
                dlq.flush(5)
                consumer.commit(message=msg, asynchronous=False)
                print(f"[{args.name}] {where} unreadable -> alerts-dlq ({ex})")
                continue

            if eid in seen:
                print(f"[{args.name}] {where} DUPLICATE {eid[:8]} skipped")
            else:
                seen.add(eid)
                age = (datetime.now(timezone.utc) - occurred).total_seconds()
                for rule, bad, sev, text in (
                    ("LOW_FUEL", fuel < 10, "WARNING ", f"fuel {fuel}%"),
                    ("OVERHEAT", temp > 110, "CRITICAL", f"coolant {temp}C"),
                ):
                    was_bad = state.get((mid, rule), False)
                    if bad and not was_bad:
                        late = "  DELAYED" if age > 10 else ""
                        print(f"[{args.name}] {where} {sev} {rule} {mid} {text} seq={e['seq']} age={age:.1f}s{late}")
                        if sns and sev.strip() == "CRITICAL":
                            sns.publish(TopicArn=args.sns_topic_arn, Subject=f"{rule} {mid}",
                                        Message=f"CRITICAL {rule} {mid} {text} occurred {e['occurredAt']}{late}")
                    elif was_bad and not bad:
                        print(f"[{args.name}] {where} cleared  {rule} {mid}")
                    state[(mid, rule)] = bad

            if args.slow:
                time.sleep(args.slow)   # pretend the SMS provider is slow
            consumer.commit(message=msg, asynchronous=False)
            handled += 1
            if handled % 100 == 0:
                print(f"[{args.name}] handled {handled}")
    except KeyboardInterrupt:
        pass
    finally:
        consumer.close()
        print(f"[{args.name}] stopped after {handled} events")


if __name__ == "__main__":
    main()
