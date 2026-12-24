#!/usr/bin/env python3
"""Replace one staging container with the same container on a new image (a hand promotion's swap step).

    python3 -I -B clone_container.py NAME IMAGE HEALTH [--set KEY=VALUE ...]

HEALTH is a URL on the host that must answer 200, or ``healthcheck`` (wait for the container's own health check, for a
service with no port on the host), or ``running`` (a worker with neither: it must stay up).

The new container gets the old one's settings, mounts, ports, restart policy and compose labels, and the networks
``inspect_clone.policy`` says it must have (which may be more than the old one had). ``--set`` changes or adds a
setting; use it for switches, never for a secret, because a command line can be read by others on the host. The old
container is kept stopped as NAME-prev for rollback. If the new one does not answer its health URL it is removed and the
old one is started again.

Settings are passed through a mode-600 file that is deleted afterwards, and are never printed. Standard library only.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path
import re

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.staging.inspect_clone import policy  # noqa: E402

_ID = re.compile(r"[0-9a-f]{12}")


def run_command(name: str, inspect: dict, image: str, env_file: str) -> tuple[list[str], list[list[str]]]:
    """(the ``docker run`` command, the ``docker network connect`` commands to run after it). No Docker call."""
    cfg, host = inspect["Config"], inspect["HostConfig"]
    pol = policy(name, inspect)
    cmd = ["docker", "run", "-d", "--name", name, "--network", pol["primary"], "--env-file", env_file]
    restart = (host.get("RestartPolicy") or {}).get("Name")
    if restart and restart != "no":
        cmd += ["--restart", restart]
    if host.get("ShmSize"):
        cmd += ["--shm-size", str(host["ShmSize"])]
    if cfg.get("Hostname"):
        cmd += ["--hostname", cfg["Hostname"]]
    for port, binds in (host.get("PortBindings") or {}).items():
        for b in binds or []:
            ip, hp = b.get("HostIp") or "", b.get("HostPort")
            cmd += ["-p", f"{ip + ':' + hp if ip else hp}:{port}"]
    for m in inspect.get("Mounts") or []:
        dest, mode = m["Destination"], ("rw" if m.get("RW", True) else "ro")
        if m["Type"] == "bind":
            cmd += ["-v", f"{m['Source']}:{dest}:{mode}" + ("," + m["Propagation"] if m.get("Propagation") else "")]
        elif m["Type"] == "volume":
            cmd += ["-v", f"{m.get('Name') or m.get('Source')}:{dest}:{mode}"]
        elif m["Type"] == "tmpfs":
            cmd += ["--tmpfs", dest]
    cmd += health_flags(cfg.get("Healthcheck") or {})
    if cfg.get("User"):
        cmd += ["--user", cfg["User"]]
    if cfg.get("WorkingDir"):
        cmd += ["-w", cfg["WorkingDir"]]
    for alias in pol["aliases"]:
        cmd += ["--network-alias", alias]
    for key, value in (cfg.get("Labels") or {}).items():
        if key.startswith("com.docker.compose"):
            cmd += ["--label", f"{key}={value}"]
    cmd.append(image)
    cmd += list(cfg.get("Cmd") or [])
    connects = []
    old_nets = (inspect.get("NetworkSettings") or {}).get("Networks") or {}
    for net in pol["extra_networks"]:
        c = ["docker", "network", "connect"]
        # The names other services call it by on that network: the policy's, and those the old container had there.
        # Docker's own entries (the container's ids and its name) are left out; it adds the new ones itself.
        had = [a for a in (old_nets.get(net) or {}).get("Aliases") or [] if a != name and not _ID.fullmatch(a)]
        for alias in dict.fromkeys([*pol["network_aliases"].get(net, []), *had]):
            c += ["--alias", alias]
        connects.append(c + [net, name])
    return cmd, connects


def health_flags(check: dict) -> list[str]:
    """The old container's health check, which a compose file may have set and the image does not carry."""
    test = check.get("Test") or []
    if len(test) < 2 or test[0] not in ("CMD", "CMD-SHELL"):
        return []
    import shlex
    flags = ["--health-cmd", test[1] if test[0] == "CMD-SHELL" else shlex.join(test[1:])]
    for key, flag in (("Interval", "--health-interval"), ("Timeout", "--health-timeout"), ("StartPeriod", "--health-start-period")):
        if check.get(key):
            flags += [flag, f"{check[key] // 1_000_000}ms"]
    if check.get("Retries"):
        flags += ["--health-retries", str(check["Retries"])]
    return flags


def env_lines(inspect: dict, updates: dict) -> list[str]:
    """The old container's settings with ``updates`` applied. A setting the image itself defines must be named in
    ``updates`` to change: the old container's value otherwise wins over the new image's (the build commit did)."""
    kept = [line for line in (inspect["Config"].get("Env") or []) if line.split("=", 1)[0] not in updates]
    return kept + [f"{k}={v}" for k, v in updates.items()]


def healthy(url: str, tries: int = 40, name: str = "") -> bool:
    if url == "running":
        return True                                  # the stability check after this is the whole test
    if url == "healthcheck":
        for _ in range(tries * 2):
            state = json.loads(subprocess.check_output(["docker", "inspect", name]))[0]["State"]
            if (state.get("Health") or {}).get("Status") == "healthy":
                return True
            time.sleep(2)
        return False
    for _ in range(tries):
        try:
            with urllib.request.urlopen(url, timeout=3) as r:
                if r.status == 200:
                    return True
        except Exception:
            pass
        time.sleep(2)
    return False


def clone(name: str, image: str, health_url: str, updates: dict) -> str:
    inspect = json.loads(subprocess.check_output(["docker", "inspect", name]))[0]
    image_id = subprocess.check_output(["docker", "image", "inspect", image, "--format", "{{.Id}}"], text=True).strip()
    env = tempfile.NamedTemporaryFile("w", delete=False, dir="/tmp", prefix="clone-env-", suffix=".env")
    os.chmod(env.name, 0o600)
    env.write("\n".join(env_lines(inspect, updates)) + "\n")
    env.close()
    cmd, connects = run_command(name, inspect, image_id, env.name)
    prev = name + "-prev"
    subprocess.check_call(["docker", "stop", "-t", "25", name], stdout=subprocess.DEVNULL)
    subprocess.call(["docker", "rm", "-f", prev], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.check_call(["docker", "rename", name, prev])
    try:
        new_id = subprocess.check_output(cmd, text=True).strip()
        for c in connects:
            subprocess.check_call(c)
        if not healthy(health_url, name=name):
            raise RuntimeError(name + " did not answer its health check")
        time.sleep(10)
        state = json.loads(subprocess.check_output(["docker", "inspect", name]))[0]["State"]
        if state.get("Status") != "running" or state.get("Restarting"):
            raise RuntimeError(name + " is not stable")
    except Exception:
        print("ROLLBACK", name)
        subprocess.call(["docker", "rm", "-f", name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        subprocess.call(["docker", "rename", prev, name])
        subprocess.call(["docker", "start", name], stdout=subprocess.DEVNULL)
        raise
    finally:
        os.remove(env.name)
    print("clone_ok", name, new_id[:12], "image", image_id[:19])
    return new_id


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) < 3:
        print(__doc__)
        return 2
    name, image, health = args[:3]
    updates, rest = {}, args[3:]
    while rest:
        if rest[0] != "--set" or len(rest) < 2 or "=" not in rest[1]:
            print("usage: clone_container.py NAME IMAGE HEALTH [--set KEY=VALUE ...]")
            return 2
        key, _, value = rest[1].partition("=")
        updates[key] = value
        rest = rest[2:]
    clone(name, image, health, updates)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
