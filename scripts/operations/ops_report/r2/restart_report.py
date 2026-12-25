"""Read-only worker-restart report. Instances stay apart. A receipt does not finish an ask."""

from __future__ import annotations

from datetime import datetime, timezone


def _parse(value):
    if value is None:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)


def restart_report(events, heartbeats, as_of, stale_after_s):
    ordered = sorted(events, key=lambda row: (_parse(row["source_at"]) or _parse(as_of), row["event"]))
    seen = {}
    for row in ordered:
        key = (row["instance"], row["event"])
        prior = seen.get(key)
        if prior is None:
            seen[key] = row
            continue
        if prior["kind"] != row["kind"] or prior.get("spend_micros") != row.get("spend_micros"):
            raise ValueError("conflicting event id")
    unique = list(seen.values())
    now = _parse(as_of)
    beats = sorted(heartbeats, key=lambda item: item["observed_at"])
    last = beats[-1] if beats else None
    last_at = _parse(last["observed_at"]) if last else None
    stale = None if last_at is None else round((now - last_at).total_seconds(), 3)
    recovery = next((item["observed_at"] for item in beats if item.get("state") == "recovered"), None)
    by_instance = {}
    for row in unique:
        by_instance.setdefault(row["instance"], []).append(row)
    instances = {}
    for instance, rows in sorted(by_instance.items()):
        asks = {}
        for row in rows:
            ask = asks.setdefault((row["work"], row["ask"]), {"kinds": set(), "prices": {}, "unresolved": []})
            if row["kind"] == "receipt":
                continue
            ask["kinds"].add(row["kind"])
            if row["kind"] == "usage" and row.get("spend_micros") is not None:
                attempt = row.get("attempt") or row["event"]
                prior = ask["prices"].get(attempt)
                if prior is not None and prior != row["spend_micros"]:
                    raise ValueError("conflicting event id")
                ask["prices"][attempt] = row["spend_micros"]
            if row["kind"] == "attempt" and row.get("resolved") is not True:
                ask["unresolved"].append(row["attempt"])
        finished = []
        for key, ask in asks.items():
            finished.append({
                "work": key[0],
                "ask": key[1],
                "finished": "reply" in ask["kinds"],
                "usage_micros": sum(ask["prices"].values()) if ask["prices"] else None,
                "unresolved": ask["unresolved"],
            })
        open_times = [
            _parse(row["source_at"])
            for row in rows
            if row["kind"] == "committed" and (row["work"], row["ask"]) not in {
                (item["work"], item["ask"]) for item in finished if item["finished"]
            }
        ]
        age = None if not open_times else round((now - min(open_times)).total_seconds(), 3)
        instances[instance] = {"asks": finished, "queue_age_s": age}
    return {
        "instances": instances,
        "last_heartbeat": None if last is None else last["observed_at"],
        "stale_interval_s": stale if stale is not None and stale > stale_after_s else (0 if stale is not None else "unknown"),
        "stale": stale is not None and stale > stale_after_s,
        "recovery_at": recovery,
        "rewrites_source": False,
    }
