#!/usr/bin/env python3
"""Fleet emulator. Pumps invented machine events into Kafka.

Each machine has fuel that drains, a coolant temperature that drifts, a position and a
per-machine counter (seq). The Kafka key is the machine id, so one machine's events
always land in the same partition and stay in order.
"""
import argparse
import json
import random
import time
import uuid
from datetime import datetime, timezone

from confluent_kafka import Producer

from kafka_client import client_config


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--bootstrap", default="localhost:9092")
    ap.add_argument("--topic", default="machine-events")
    ap.add_argument("--machines", type=int, default=20, help="size of the fleet")
    ap.add_argument("--rate", type=float, default=5.0, help="events per second across the fleet")
    ap.add_argument("--storm", action="store_true", help="many machines overheat at once")
    ap.add_argument("--seconds", type=float, default=0, help="stop after this long; 0 = until Ctrl-C")
    args = ap.parse_args()

    producer = Producer(client_config(args.bootstrap, **{"linger.ms": 50}))

    fleet = {}
    for i in range(1, args.machines + 1):
        fleet[f"m-{i:03d}"] = {
            "seq": 0,
            "fuel": random.uniform(30, 100),
            "temp": random.uniform(80, 95),
            "hours": random.uniform(100, 9000),
            "lat": 41.0 + random.random(),
            "lon": -89.0 + random.random(),
        }
    ids = list(fleet)

    def on_delivery(err, msg):
        if err is not None:
            print("delivery failed:", err)

    sent = 0
    started = time.time()
    print(f"Emulating {args.machines} machines at {args.rate}/s into '{args.topic}'. Ctrl-C to stop.")
    try:
        while True:
            mid = random.choice(ids)
            m = fleet[mid]
            m["seq"] += 1
            m["hours"] += 0.01
            m["fuel"] -= random.uniform(0.2, 1.5)
            if m["fuel"] < 2:
                m["fuel"] = 100.0  # refuelled
            drift = random.uniform(-1.5, 1.5)
            if args.storm and random.random() < 0.3:
                drift += 6
            m["temp"] = max(70.0, min(125.0, m["temp"] + drift))
            if not args.storm and m["temp"] > 112:
                m["temp"] -= 15  # operator eases off
            m["lat"] += random.uniform(-0.0005, 0.0005)
            m["lon"] += random.uniform(-0.0005, 0.0005)

            event = {
                "eventId": str(uuid.uuid4()),
                "machineId": mid,
                "seq": m["seq"],
                "type": "TELEMETRY",
                "fuelPct": round(m["fuel"], 1),
                "coolantC": round(m["temp"], 1),
                "engineHours": round(m["hours"], 2),
                "lat": round(m["lat"], 5),
                "lon": round(m["lon"], 5),
                "occurredAt": datetime.now(timezone.utc).isoformat(),
            }
            producer.produce(args.topic, key=mid, value=json.dumps(event), callback=on_delivery)
            producer.poll(0)
            sent += 1
            if sent % 50 == 0:
                print(f"sent {sent} events")
            time.sleep(1.0 / args.rate)
            if args.seconds and time.time() - started > args.seconds:
                break
    except KeyboardInterrupt:
        pass
    finally:
        producer.flush(10)
        print(f"stopped after {sent} events")


if __name__ == "__main__":
    main()
