"""T-01: real-speed latency run. N distinct machines each report a critical overheat at `rate` events/s.
Measures gateway receipt to provider acceptance, per initial message. Missing acceptances count as misses."""
import json
import statistics
import threading
import time
from datetime import datetime, timezone

from . import common, infra
from .gateway import Gateway
from .pipeline import Pipeline


def pct(vals, p):
    vals = sorted(vals)
    k = max(0, min(len(vals) - 1, int(round(p / 100 * len(vals) + 0.5)) - 1))
    return vals[k]


def run(samples, rate, out):
    fleet = common.load_fleet()
    start = common.at_local("2026-12-18", "14:00", fleet)
    # T-01 needs `samples` distinct machines. The guard rails (fleet 50, 200 open cases, 6 messages per recipient)
    # would stop it by design, so this one benchmark lifts exactly those, and the result records that it did.
    override = {"max_fleet_size": max(samples, 50), "max_open_cases": max(samples, 200),
                "max_messages_per_recipient": 10 * samples}
    run_id = infra.reset_run("t01_latency", 17, start, profile="realistic", overrides=override)
    with common.connect() as config_conn:
        policy = common.load_policy(config_conn)
    gw = Gateway()
    pipe = Pipeline()
    stop = threading.Event()
    pipe.serve(stop)
    machines = [f"{fleet['generated']['prefix']}{i:04d}" for i in range(1, samples + 1)]
    devs = {m: d for d, m in gw.devices.items()}
    t0 = time.time()
    for i, m in enumerate(machines):
        delay = t0 + i / rate - time.time()
        if delay > 0:
            time.sleep(delay)
        gw.submit({"schema_version": "1.0", "event_id": f"T01-{i:04d}", "device_id": devs[m], "machine_id": m,
                   "installation_epoch": fleet["installation_epoch"], "boot_generation": 1, "sequence": 101,
                   "report_type": "active_faults", "complete": True, "controller": "engine",
                   "faults": [{"code": 110, "failure_mode": 0}], "observed_at": start.isoformat()})
    sent_seconds = time.time() - t0
    conn = common.connect()
    deadline = time.time() + 120
    while time.time() < deadline:
        n = conn.execute("SELECT count(*) AS n FROM intents WHERE purpose='initial' AND status='Accepted'").fetchone()["n"]
        if n >= samples:
            break
        time.sleep(0.5)
    stop.set()
    time.sleep(0.3)
    rows = conn.execute(
        "SELECT extract(epoch FROM (a.answer_wall - i.trigger_wall)) AS s FROM intents i JOIN attempts a USING (intent_id)"
        " WHERE i.purpose='initial' AND a.status='Accepted'").fetchall()
    lat = [float(r["s"]) for r in rows]
    cases = conn.execute("SELECT count(*) AS n FROM cases").fetchone()["n"]
    intents = conn.execute("SELECT count(*) AS n FROM intents WHERE purpose='initial'").fetchone()["n"]
    msgs = conn.execute("SELECT count(*) AS n, count(*) FILTER (WHERE duplicate) AS d FROM provider.messages").fetchone()
    target = common.dur(policy["latency_target_p95"]).total_seconds()
    misses = samples - len(lat)
    res = {
        "test": "T-01", "run_id": run_id, "samples_requested": samples, "rate_per_second": rate,
        "sending_took_seconds": round(sent_seconds, 1), "accepted": len(lat), "misses": misses,
        "cases": cases, "initial_intents": intents, "provider_messages": msgs["n"], "provider_duplicates": msgs["d"],
        "latency_seconds": {"p50": round(statistics.median(lat), 4), "p95": round(pct(lat, 95), 4),
                            "p99": round(pct(lat, 99), 4), "max": round(max(lat), 4)} if lat else None,
        "target_p95_seconds": target,
        "benchmark_overrides": override,
        "benchmark_overrides_note": "Guard rails lifted for this benchmark only, so 1,000 distinct machines can be measured.",
        "pass": bool(lat) and misses == 0 and pct(lat, 95) <= target and cases == samples and intents == samples
                and msgs["n"] == samples and msgs["d"] == 0,
        "finished": datetime.now(timezone.utc).isoformat(),
        "note": "Real clock for latency. Stages run in one process on one machine with one broker; not a production measure.",
    }
    pipe.close()
    gw.conn.close()
    conn.close()
    print(json.dumps(res, indent=1))
    if out:
        out.mkdir(parents=True, exist_ok=True)
        (out / "t01_latency.json").write_text(json.dumps(res, indent=1) + "\n")
    return 0 if res["pass"] else 1
