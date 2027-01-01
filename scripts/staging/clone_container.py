#!/usr/bin/env python3
"""Replace one staging container with the same container on a new image (a hand promotion's swap step).

    python3 -I -B clone_container.py NAME IMAGE HEALTH [--set KEY=VALUE ...] [--mount-ro SRC:DEST ...] [--mount-own SRC:DEST] [hardening options]

HEALTH is a URL on the host that must answer 200, or ``healthcheck`` (wait for the container's own health check, for a
service with no port on the host), or ``running`` (a worker with neither: it must stay up).

The new container gets the old one's settings, mounts, ports, restart policy, compose labels and a start command that was
set on the container and not in its image, and the networks
``inspect_clone.policy`` says it must have (which may be more than the old one had). ``--set`` changes or adds a
setting; use it for switches, never for a secret, because a command line can be read by others on the host.

``--mount-ro`` adds a host folder or file read-only (the working-files copy of issue 977 is the first use). It refuses
a relative path, a source that does not exist, and a destination the old container already mounts: it can add a
read-only view, never change or widen a mount.

``--mount-own`` adds one writable folder that is this container's alone (the Action Log's folder, specs/action-log.md, is
the first use). It is not a way to share a folder: it refuses unless the source is an existing directory, not a link,
owned by root and closed to group and others, and unless no other container on the host, running or stopped, mounts
that folder, a folder above it or a folder inside it. (A container that mounts the host root or holds Docker's socket
can reach any folder: that is outside what this check can claim.) The container's own stopped copy (NAME-prev) is the one exception, so a later swap carries the mount.
There is no other option that adds a writable mount.

The old container's hardening and limits are copied too (``hardening_flags``). For a container that has already lost
them, the hardening options put them back in the same swap (specs/mm13-path2.md section 10.1). They only tighten; there
is no option that adds a capability or privilege:

    --cap-drop ALL   --security-opt no-new-privileges:true   --memory 2048m   --pids-limit 128   --read-only
    --tmpfs /tmp:size=16m,mode=1777

What is set on the old container and not copied is named on a ``not_carried`` line before anything is stopped. The old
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
_NNP = re.compile(r"no-new-privileges(?:[:=]true)?")
MIN_MEMORY = 64 * 1024 * 1024        # under this no MiniMoi service starts; it also catches "2048" typed without its unit
HEALTH_MARGIN_S = 60
# Host settings docker run would need and this script does not copy. Named on a swap, so that none is lost in silence.
NOT_CARRIED = ("Privileged", "Devices", "NanoCpus", "CpuShares", "CpuQuota", "CpusetCpus", "MemoryReservation", "Sysctls",
               "Dns", "VolumesFrom", "PidMode", "UsernsMode")


class Refused(ValueError):
    """A swap that cannot be done as asked. Raised before the old container is touched."""


def parse_hardening(args: list[str]) -> dict:
    """The hardening options as HostConfig keys. Refuses an unknown option and a value Docker would refuse or that
    would loosen the container: a bad flag must stop here, not after the old container has been stopped."""
    out, rest = {}, list(args)
    while rest:
        option = rest.pop(0)
        if option == "--read-only":
            out["ReadonlyRootfs"] = True
            continue
        if option not in ("--cap-drop", "--security-opt", "--memory", "--pids-limit", "--tmpfs") or not rest:
            raise Refused(f"unknown option, or no value for it: {option}")
        value = rest.pop(0)
        if option == "--cap-drop" and re.fullmatch(r"ALL|(?:CAP_)?[A-Z][A-Z_]+", value):
            out.setdefault("CapDrop", []).append(value)
        elif option == "--security-opt" and _NNP.fullmatch(value):
            out.setdefault("SecurityOpt", []).append("no-new-privileges:true")
        elif option == "--memory" and (m := re.fullmatch(r"(\d+)([bkmg]?)", value.lower())) \
                and int(m[1]) * 1024 ** "bkmg".index(m[2] or "b") >= MIN_MEMORY:
            out["Memory"] = int(m[1]) * 1024 ** "bkmg".index(m[2] or "b")
        elif option == "--pids-limit" and re.fullmatch(r"[1-9]\d*", value):
            out["PidsLimit"] = int(value)
        elif option == "--tmpfs" and re.fullmatch(r"/[\w./-]+(?::[\w=,.-]+)?", value) and ".." not in value:
            path, _, opts = value.partition(":")
            out.setdefault("Tmpfs", {})[path] = opts
        else:
            raise Refused(f"{option} does not take this value: {value}")
    return out


def hardening_flags(host: dict, harden: dict | None = None) -> list[str]:
    """The old container's limits and hardening as ``docker run`` flags, with ``harden`` (``parse_hardening``) on top:
    lists are joined, single values replaced. ``docker run`` gives none of these unless it is told to."""
    want, flags = harden or {}, []
    for key, flag in (("CapDrop", "--cap-drop"), ("CapAdd", "--cap-add"), ("SecurityOpt", "--security-opt")):
        for value in dict.fromkeys([*(host.get(key) or []), *(want.get(key) or [])]):
            if key == "SecurityOpt" and value.startswith("seccomp=") and "{" in value:
                # inspect gives the profile's text, docker run wants a file: passing it on would fail mid-swap.
                raise Refused("a custom seccomp profile cannot be copied; swap this container with its compose file")
            flags += [flag, value]
    if want.get("ReadonlyRootfs") or host.get("ReadonlyRootfs"):
        flags.append("--read-only")
    memory = want.get("Memory") or host.get("Memory")
    if memory:
        flags += ["--memory", str(memory)]
        if not want.get("Memory") and host.get("MemorySwap"):        # the old swap limit may be under a new memory limit
            flags += ["--memory-swap", str(host["MemorySwap"])]
    pids = want.get("PidsLimit") or host.get("PidsLimit")
    if pids and pids > 0:
        flags += ["--pids-limit", str(pids)]
    if host.get("OomScoreAdj"):
        flags += ["--oom-score-adj", str(host["OomScoreAdj"])]
    if host.get("Init"):
        flags.append("--init")
    for path, opts in {**(host.get("Tmpfs") or {}), **(want.get("Tmpfs") or {})}.items():
        flags += ["--tmpfs", f"{path}:{opts}" if opts else path]
    for u in host.get("Ulimits") or []:
        flags += ["--ulimit", f"{u['Name']}={u['Soft']}:{u['Hard']}"]
    for group in host.get("GroupAdd") or []:
        flags += ["--group-add", str(group)]
    for entry in host.get("ExtraHosts") or []:
        flags += ["--add-host", entry]
    return flags


def not_carried(inspect: dict) -> list[str]:
    """Names of the settings of the old container that the new one will not have. An entrypoint is always named: inspect
    does not say whether it came from the image (then it is there again) or from a compose file (then it is lost)."""
    names = [key for key in NOT_CARRIED if inspect["HostConfig"].get(key)]
    return names + (["Entrypoint (unless the image sets it)"] if inspect["Config"].get("Entrypoint") else [])


def read_only_mounts(pairs: list[str], inspect: dict, exists=os.path.exists) -> list[str]:
    """``-v`` arguments for ``--mount-ro SRC:DEST`` values, or Refused. Read-only always; an existing mount is never replaced."""
    taken, out = {m["Destination"] for m in inspect.get("Mounts") or []}, []
    for pair in pairs:
        src, sep, dest = pair.partition(":")
        if not sep or ":" in dest or not src.startswith("/") or not dest.startswith("/") or ".." in pair.split("/"):
            raise Refused("--mount-ro takes /absolute/source:/absolute/destination")
        if not exists(src):
            raise Refused("--mount-ro source does not exist on this host")
        if dest in taken:
            raise Refused("--mount-ro destination is already mounted in " + dest)
        taken.add(dest)
        out += ["-v", f"{src}:{dest}:ro"]
    return out


def own_mounts(pairs: list[str], name: str, inspect: dict, others: list[dict], stat=os.lstat) -> list[str]:
    """``-v`` arguments for ``--mount-own SRC:DEST`` values, or Refused. ``others``: ``docker inspect`` of every container
    on the host, running and stopped. A folder another container can reach is not this container's own."""
    import stat as S
    taken, out = {m["Destination"] for m in inspect.get("Mounts") or []}, []
    for pair in pairs:
        src, sep, dest = pair.partition(":")
        if not sep or ":" in dest or not src.startswith("/") or not dest.startswith("/") or ".." in pair.split("/") \
                or src.rstrip("/") != src or src.count("/") < 2:
            raise Refused("--mount-own takes /absolute/source:/absolute/destination, the source at least two folders deep")
        try:
            st = stat(src)
        except OSError:
            raise Refused("--mount-own source does not exist on this host") from None
        if not S.S_ISDIR(st.st_mode) or st.st_uid != 0 or st.st_mode & 0o077:
            raise Refused("--mount-own source must be a directory, not a link, owned by root and closed to group and others")
        if dest in taken:
            raise Refused("--mount-own destination is already mounted in " + dest)
        for other in others:
            who = (other.get("Name") or "").lstrip("/")
            if who in (name, name + "-prev"):
                continue
            for m in other.get("Mounts") or []:
                theirs = (m.get("Source") or "").rstrip("/")
                if not theirs.startswith("/") or m.get("Type") != "bind":
                    continue
                if theirs == src or theirs.startswith(src + "/") or (theirs and src.startswith(theirs + "/")):
                    raise Refused(f"--mount-own source is reachable from {who}: not this container's own")
        taken.add(dest)
        out += ["-v", f"{src}:{dest}:rw"]
    return out


def run_command(name: str, inspect: dict, image: str, env_file: str,
                harden: dict | None = None, extra: list[str] | None = None, started_by: list[str] | None = None) -> tuple[list[str], list[list[str]]]:
    """(the ``docker run`` command, the ``docker network connect`` commands to run after it). No Docker call."""
    cfg, host = inspect["Config"], inspect["HostConfig"]
    pol = policy(name, inspect)
    cmd = ["docker", "run", "-d", "--name", name, "--network", pol["primary"], "--env-file", env_file]
    restart = (host.get("RestartPolicy") or {}).get("Name")
    if restart and restart != "no":
        cmd += ["--restart", restart]
    if host.get("ShmSize"):
        cmd += ["--shm-size", str(host["ShmSize"])]
    cmd += hardening_flags(host, harden)
    if cfg.get("StopTimeout"):
        cmd += ["--stop-timeout", str(cfg["StopTimeout"])]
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
        elif m["Type"] == "tmpfs" and dest not in {**(host.get("Tmpfs") or {}), **((harden or {}).get("Tmpfs") or {})}:
            cmd += ["--tmpfs", dest]
    cmd += list(extra or [])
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
    if started_by:
        cmd += ["--entrypoint", started_by[0]]
    cmd.append(image)
    cmd += list(started_by or [])[1:] + list(cfg.get("Cmd") or [])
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


def own_start(inspect: dict, old_image: dict) -> list[str] | None:
    """The start command set on the container itself (a compose ``entrypoint``), or None when it is its image's. Master
    Craftsman's relay runs from the agent's image this way; without it the swap of 31 December 2026 started the agent."""
    mine = list(inspect["Config"].get("Entrypoint") or [])
    return mine if mine and mine != list((old_image.get("Config") or {}).get("Entrypoint") or []) else None


def env_lines(inspect: dict, updates: dict) -> list[str]:
    """The old container's settings with ``updates`` applied. A setting the image itself defines must be named in
    ``updates`` to change: the old container's value otherwise wins over the new image's (the build commit did)."""
    kept = [line for line in (inspect["Config"].get("Env") or []) if line.split("=", 1)[0] not in updates]
    return kept + [f"{k}={v}" for k, v in updates.items()]


def check_wait_s(check: dict, least: int) -> int:
    """How long to wait for a container's own health check. Docker runs the first one an interval after the start, so
    a wait shorter than that always reads as a failed swap. Docker counts in nanoseconds; no interval means its 30 s."""
    first = (check.get("Interval") or 30_000_000_000) + (check.get("StartPeriod") or 0) + (check.get("Timeout") or 0)
    return max(least, first // 1_000_000_000 + HEALTH_MARGIN_S)


def healthy(url: str, tries: int = 40, name: str = "") -> bool:
    if url == "running":
        return True                                  # the stability check after this is the whole test
    if url == "healthcheck":
        waited, wait = 0, tries * 4
        while waited <= wait:
            seen = json.loads(subprocess.check_output(["docker", "inspect", name]))[0]
            if (seen["State"].get("Health") or {}).get("Status") == "healthy":
                return True
            wait = check_wait_s(seen["Config"].get("Healthcheck") or {}, tries * 4)
            time.sleep(2)
            waited += 2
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


def clone(name: str, image: str, health_url: str, updates: dict, harden: dict | None = None,
          mounts: list[str] | None = None, own: list[str] | None = None) -> str:
    inspect = json.loads(subprocess.check_output(["docker", "inspect", name]))[0]
    extra = read_only_mounts(mounts or [], inspect)
    if own:
        ids = subprocess.check_output(["docker", "ps", "-aq"], text=True).split()
        others = json.loads(subprocess.check_output(["docker", "inspect", *ids])) if ids else []
        extra += own_mounts(own, name, {**inspect, "Mounts": [*(inspect.get("Mounts") or []),
                                                               *({"Destination": e.split(":")[1]} for e in extra[1::2])]}, others)
    image_id = subprocess.check_output(["docker", "image", "inspect", image, "--format", "{{.Id}}"], text=True).strip()
    run_command(name, inspect, image_id, "", harden, extra)          # a refusal comes here, before a settings file or a stop
    old_image = json.loads(subprocess.check_output(["docker", "image", "inspect", inspect["Image"]]))[0]
    start = own_start(inspect, old_image)
    if lost := not_carried(inspect):
        print("not_carried", name, ", ".join(lost))
    env = tempfile.NamedTemporaryFile("w", delete=False, dir="/tmp", prefix="clone-env-", suffix=".env")
    os.chmod(env.name, 0o600)
    env.write("\n".join(env_lines(inspect, updates)) + "\n")
    env.close()
    cmd, connects = run_command(name, inspect, image_id, env.name, harden, extra, start)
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
    updates, hardening, mounts, own, rest = {}, [], [], [], args[3:]
    while rest:
        if rest[0] == "--mount-own" and len(rest) > 1:
            own.append(rest[1])
            rest = rest[2:]
            continue
        if rest[0] == "--mount-ro" and len(rest) > 1:
            mounts.append(rest[1])
            rest = rest[2:]
            continue
        if rest[0] != "--set":
            hardening.append(rest.pop(0))
            continue
        if len(rest) < 2 or "=" not in rest[1]:
            print("usage: clone_container.py NAME IMAGE HEALTH [--set KEY=VALUE ...] [--mount-ro SRC:DEST ...] [hardening options]")
            return 2
        key, _, value = rest[1].partition("=")
        updates[key] = value
        rest = rest[2:]
    try:
        clone(name, image, health, updates, parse_hardening(hardening), *([mounts] if mounts or own else []), *([own] if own else []))
    except Refused as error:
        print("refused, nothing was changed:", error)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
