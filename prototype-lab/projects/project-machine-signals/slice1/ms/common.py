"""Shared helpers: configuration, database, virtual clock, trail, identity."""
import json
import os
import re
import tomllib
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import psycopg
from psycopg.rows import dict_row

ROOT = Path(__file__).resolve().parents[1]
BOOTSTRAP = os.environ.get("MS_BOOTSTRAP", "127.0.0.1:9092")
DSN = os.environ.get("MS_DSN", "postgresql://ms:ms-local-only@127.0.0.1:5433/ms")
TOPIC_IN = "ms1-machine-events"     # one inbound topic, key = machine
TOPIC_OUT = "ms1-outbound"          # relay to notifier; priority split is slice 2
PARTITIONS = 3
NS = uuid.UUID("5d3f0b6e-6a0e-4f3e-9d57-0c1a2b3c4d5e")  # fixed namespace for intent ids

_DUR = re.compile(r"^(\d+)(s|m|h)$")


def dur(text):
    m = _DUR.match(str(text))
    if not m:
        raise ValueError(f"bad duration {text!r}")
    n, unit = int(m.group(1)), m.group(2)
    return timedelta(seconds=n * {"s": 1, "m": 60, "h": 3600}[unit])


def build_policy(profile=None, overrides=None):
    """Effective policy: the common settings, the chosen profile (demo or realistic), the limits, then overrides.
    The profile is the argument, else MS_PROFILE, else `policy_profile` in policy.toml (demo)."""
    with open(ROOT / "policy.toml", "rb") as f:
        raw = tomllib.load(f)
    profile = profile or os.environ.get("MS_PROFILE") or raw["policy_profile"]
    if profile not in raw["profile"]:
        raise ValueError(f"unknown policy profile {profile!r}")
    pol = {"policy_version": raw["policy_version"], "policy_profile": profile}
    pol.update(raw["common"])
    pol.update(raw["profile"][profile])
    pol.update(raw["limits"])
    pol.update(overrides or {})
    return pol


def load_policy(conn=None):
    """The policy of the run in the database when given a connection; otherwise the default profile."""
    if conn is not None:
        return conn.execute("SELECT policy FROM run").fetchone()["policy"]
    return build_policy()


def load_fleet():
    with open(ROOT / "fleet.toml", "rb") as f:
        return tomllib.load(f)


def site_tz(fleet=None):
    return ZoneInfo((fleet or load_fleet())["timezone"])


def local_hm(dt, fleet=None):
    return dt.astimezone(site_tz(fleet)).strftime("%H:%M")


def local_hms(dt, fleet=None):
    return dt.astimezone(site_tz(fleet)).strftime("%H:%M:%S")


def at_local(date_str, hm, fleet=None):
    """'2026-12-18', '14:02' (site-local) -> aware UTC datetime."""
    h, m = hm.split(":")[:2]
    s = hm.split(":")[2] if hm.count(":") == 2 else "0"
    y, mo, d = (int(x) for x in date_str.split("-"))
    return datetime(y, mo, d, int(h), int(m), int(s), tzinfo=site_tz(fleet)).astimezone(timezone.utc)


def connect():
    """Autocommit connection; writers wrap their work in `with conn.transaction():`."""
    conn = psycopg.connect(DSN, autocommit=True, row_factory=dict_row)
    conn.execute("SET search_path = ms")
    return conn


def get_clock(conn):
    return conn.execute("SELECT CASE WHEN clock_real THEN clock_timestamp() ELSE clock_now END AS c FROM run").fetchone()["c"]


def set_clock(conn, t):
    conn.execute("UPDATE run SET clock_now = %s WHERE NOT clock_real", (t,))


def trail(conn, at, what, case_id=None, machine_id=None, **detail):
    conn.execute(
        "INSERT INTO trail (at, kind, case_id, machine_id, detail) VALUES (%s,%s,%s,%s,%s)",
        (at, what, case_id, machine_id, json.dumps(detail, default=str)),
    )


def intent_id(case_id, occurrence, purpose, step, recipient):
    return uuid.uuid5(NS, f"{case_id}|{occurrence}|{purpose}|{step}|{recipient}")


def fault_info(fleet, spn, fmi):
    for f in fleet["faults"]:
        if f["spn"] == spn and f["fmi"] == fmi:
            return f
    return {"spn": spn, "fmi": fmi, "severity": "info", "label": f"fault {spn}/{fmi}"}


def registry(fleet):
    """device_id -> machine_id, for the fixed machines and the generated latency fleet."""
    reg = {m["device"]: name for name, m in fleet["machines"].items()}
    machines = {name: m["site"] for name, m in fleet["machines"].items()}
    g = fleet.get("generated")
    if g:
        for i in range(1, g["count"] + 1):
            reg[f"{g['device_prefix']}{i:04d}"] = f"{g['prefix']}{i:04d}"
            machines[f"{g['prefix']}{i:04d}"] = g["site"]
    return reg, machines


def tstr(dt, fleet=None):
    """Site-local time for ledgers and messages: HH:MM, or HH:MM:SS when seconds matter."""
    if dt is None:
        return None
    local = dt.astimezone(site_tz(fleet))
    return local.strftime("%H:%M:%S") if local.second else local.strftime("%H:%M")
