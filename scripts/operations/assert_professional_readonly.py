#!/usr/bin/env python3
"""Fail closed if either CoS professional bind is writable.

Intended for the staging host after any CoS compose overlay. Does not
change mounts. Exits 1 if a bind is missing, duplicated, or writable, or
if a compose overlay still declares the professional target read_only false.
"""
from __future__ import annotations

import json
import subprocess
import sys

NAMES = ("minimoi-cos-scheduler", "minimoi-cos-agent-a")
TARGET = "/minimoi/private/professional"


def main() -> int:
    fails: list[str] = []
    for name in NAMES:
        info = json.loads(subprocess.check_output(["docker", "inspect", name], text=True))[0]
        mounts = [m for m in info["Mounts"] if m["Destination"] == TARGET]
        if len(mounts) != 1:
            fails.append(f"{name}: expected 1 professional bind, got {len(mounts)}")
            continue
        if mounts[0]["RW"]:
            fails.append(f"{name}: professional bind is writable source={mounts[0]['Source']}")
        files = (info["Config"]["Labels"] or {}).get("com.docker.compose.project.config_files") or ""
        for path in files.split(","):
            if "professional" not in path:
                continue
            try:
                data = json.loads(open(path, encoding="utf-8").read())
            except OSError:
                continue
            for svc, cfg in (data.get("services") or {}).items():
                for vol in cfg.get("volumes") or []:
                    if isinstance(vol, dict) and vol.get("target") == TARGET and vol.get("read_only") is not True:
                        fails.append(f"overlay {path} service {svc} still writable")
    if fails:
        print("PROFESSIONAL_RW_FAIL")
        print("\n".join(fails))
        return 1
    print("PROFESSIONAL_RO_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
