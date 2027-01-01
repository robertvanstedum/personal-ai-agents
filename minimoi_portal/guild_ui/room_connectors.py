"""Dev room connectors, as launchd reports them on this Mac.

Production's connectors are other jobs, on the production host. A label that is
not loaded here is not shown: this page must not call a missing job "down".
"""
from __future__ import annotations

import subprocess

DEV_CONNECTORS = (
    ("ai.minimoi.rooms-managed.claude-code", "Claude Code"),
    ("ai.minimoi.rooms-managed.codex", "Codex"),
    ("ai.minimoi.rooms-managed.grok-build", "Grok Build"),
    ("ai.minimoi.rooms-managed.mc", "Master Craftsman"),
)


def rows_from_launchctl(text):
    """One row per loaded Dev connector. A running pid is up. Any other status is down."""
    loaded = {}
    for line in (text or "").splitlines():
        parts = line.split()
        if len(parts) < 3:
            continue
        pid, status, label = parts[0], parts[1], parts[2]
        loaded[label] = (pid, status)
    rows = []
    for label, name in DEV_CONNECTORS:
        if label not in loaded:
            continue
        pid, status = loaded[label]
        if pid != "-" and status == "0":
            rows.append({"label": name, "job": label, "state": "up", "detail": ""})
        else:
            detail = f"exit {status}" if status not in ("-", "0") else "not running"
            rows.append({"label": name, "job": label, "state": "down", "detail": detail})
    return rows


def dev_connector_status(list_jobs=None):
    if list_jobs is None:
        try:
            out = subprocess.run(
                ["launchctl", "list"], capture_output=True, text=True, timeout=5)
            text = out.stdout if out.returncode == 0 else ""
        except (OSError, subprocess.TimeoutExpired):
            return []
    else:
        text = list_jobs()
    return rows_from_launchctl(text)
