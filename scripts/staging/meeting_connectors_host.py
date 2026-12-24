#!/usr/bin/env python3
"""Staging's side of the workshop agents' meeting connectors, run as root on the staging host (specs/mm13-path2.md section 15).

    python3 -B scripts/staging/meeting_connectors_host.py status
    python3 -B scripts/staging/meeting_connectors_host.py door-on  [--apply]
    python3 -B scripts/staging/meeting_connectors_host.py door-off [--apply]
    python3 -B scripts/staging/meeting_connectors_host.py records  --src CHECKOUT [--apply]
    python3 -B scripts/staging/meeting_connectors_host.py keys --agent A --member-sha256 H --worker-sha256 H [--apply]

door-on / door-off  switch the portal's machine door for Records, by putting the same portal image back with the switch
                    changed (clone_container.py). No port is opened: the door is a path on the portal's own HTTPS address.
records             build Records from CHECKOUT and swap it in, so that it knows the ``keys`` command.
keys                give an agent the keys its Mac made, by their SHA-256. A hash is not a secret; no key passes through here.
status              reads only.

Without --apply it prints what it would do. It refuses a host whose portal is not staging's. A swap that fails its health
check puts the old container back by itself; afterwards the old one is kept, stopped, as NAME-prev.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import re
import subprocess
import sys
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.staging.clone_container import clone  # noqa: E402

PORTAL, RECORDS = "minimoi-portal", "minimoi-records"
SWITCH = "MINIMOI_RECORDS_MACHINE_BRIDGE"
HEALTH = "http://127.0.0.1:5001/health"
DOOR = "http://127.0.0.1:5001/internal/records/api/v1/hosted-teammates"
LOCK = Path("/opt/minimoi-staging/uat/.uat.lock")          # the automatic test's lock, as promote_candidate.sh takes it
HASH = re.compile(r"[0-9a-f]{64}")


class Refused(ValueError):
    pass


def docker(*args: str) -> str:
    done = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=1800)
    if done.returncode:
        raise Refused(f"docker {args[0]}: {(done.stderr or done.stdout).strip()[-300:]}")
    return done.stdout


def inspect(name: str) -> dict:
    return json.loads(docker("inspect", name))[0]


def settings(container: dict) -> dict[str, str]:
    return dict(line.split("=", 1) for line in container["Config"].get("Env") or [] if "=" in line)


def staging_portal(look=inspect) -> dict:
    """The portal's container, when it is staging's. Production's says another address and another role."""
    container = look(PORTAL)
    env = settings(container)
    if env.get("BASE_URL") != "https://dev.minimoi.ai" or env.get("MINIMOI_ROLE") != "standby":
        raise Refused("this host's portal is not staging's")
    return container


def door_answer(url: str = DOOR) -> int:
    """The door's answer to a caller with no key: 401 when it is open, anything else when it is not."""
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"Host": "dev.minimoi.ai"}), timeout=10) as r:
            return r.status
    except urllib.error.HTTPError as error:
        return error.code
    except OSError:
        return 0


@contextmanager
def uat_lock():
    with open(LOCK, "a") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Refused("a staging test is running; try again when it is over") from None
        yield


def door(on: bool, apply: bool, *, look=inspect, run=docker, swap=clone, answer=door_answer, lock=uat_lock, say=print) -> None:
    container = staging_portal(look)
    want = "1" if on else "0"
    if settings(container).get(SWITCH, "0") == want:
        say(f"the door is {'on' if on else 'off'} already")
        return
    if on:
        try:
            run("exec", PORTAL, "grep", "-q", "def door_profile", "/app/minimoi_portal/records_machine_bridge.py")
        except Refused:
            raise Refused("the running portal has no staging door in its code: promote a commit that has it first") from None
    say(f"swap {PORTAL} on its own image with {SWITCH}={want}; the container now kept as {PORTAL}-prev is replaced")
    if not apply:
        say("nothing changed (no --apply)")
        return
    with lock():
        swap(PORTAL, container["Image"], HEALTH, {SWITCH: want})
    got = answer()
    say(f"the door answers {got} to a caller with no key")
    if (got == 401) != on:
        raise Refused("that is not what it should answer; switch back with " + ("door-off" if on else "door-on"))


def records(src: str, apply: bool, *, look=inspect, run=docker, swap=clone, lock=uat_lock, say=print) -> None:
    staging_portal(look)
    checkout = Path(src).resolve()
    manage = checkout / "domains/records/manage.py"
    if not manage.is_file() or "install-agent-keys" not in manage.read_text():
        raise Refused("--src must be a checkout whose Records has the install-agent-keys command")
    done = subprocess.run(["git", "-c", f"safe.directory={checkout}", "-C", str(checkout), "rev-parse", "HEAD"], capture_output=True, text=True)
    commit = done.stdout.strip()
    if done.returncode or not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise Refused("--src must be a git checkout")
    image = f"candidate-records:{commit[:9]}"
    say(f"build {image} and swap {RECORDS}")
    if not apply:
        say("nothing changed (no --apply)")
        return
    with lock():
        run("build", "-q", "--pull=false", "--label", f"org.opencontainers.image.revision={commit}",
            "-f", str(checkout / "docker/Dockerfile.records"), "-t", image, str(checkout))
        swap(RECORDS, image, "healthcheck", {})


def data_dir(container: dict) -> str:
    command = container["Config"].get("Cmd") or []
    return command[command.index("--data-dir") + 1] if "--data-dir" in command[:-1] else "/data"


def keys(agent: str, member: str, worker: str, apply: bool, *, look=inspect, run=docker, say=print) -> None:
    staging_portal(look)
    if not (HASH.fullmatch(member or "") and HASH.fullmatch(worker or "")) or member == worker:
        raise Refused("give the two SHA-256 values that staging_connectors.py printed on the Mac")
    command = ("exec", RECORDS, "python", "-m", "domains.records.manage", "install-agent-keys", "--data-dir", data_dir(look(RECORDS)),
               "--agent", agent, "--member-sha256", member, "--worker-sha256", worker)
    say(f"replace {agent}'s keys in staging's Records; its older keys stop working")
    if not apply:
        say("nothing changed (no --apply)")
        return
    say(run(*command).strip())


def status(*, look=inspect, answer=door_answer, say=print) -> None:
    say(f"door switch {settings(staging_portal(look)).get(SWITCH, 'not set')}; answers {answer()} to a caller with no key (401 is open)")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=("status", "door-on", "door-off", "records", "keys"))
    p.add_argument("--apply", action="store_true")
    p.add_argument("--src")
    p.add_argument("--agent", choices=("claude-code", "codex"))
    p.add_argument("--member-sha256")
    p.add_argument("--worker-sha256")
    a = p.parse_args(argv)
    if (a.command == "records" and not a.src) or (a.command == "keys" and not a.agent):
        p.error("records needs --src; keys needs --agent and the two hashes")
    try:
        if a.command == "status":
            status()
        elif a.command == "records":
            records(a.src, a.apply)
        elif a.command == "keys":
            keys(a.agent, a.member_sha256, a.worker_sha256, a.apply)
        else:
            door(a.command == "door-on", a.apply)
    except (Refused, RuntimeError) as error:
        print(f"refused: {error}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
