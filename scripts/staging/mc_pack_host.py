#!/usr/bin/env python3
"""The staging half of mc_pack.py. Runs ON the staging host as root, sent through SSM.

It changes what two containers load by adding or removing a compose overlay on each. Master Craftsman gets read-only
mounts of the pack's persona folder, a copy of its image's OpenClaw config with the pack's skill list, and a copy of the
plugin's tool file with the card name open to any name. The portal gets the same open card name, the card server that
reads packs, the pack's cards, and the one setting that turns pack cards on. "current" removes both overlays and checks
the result against what ran before the switch. No image is built.

It prints names, paths and short ids only: never an environment value, a key or a conversation.
"""
from __future__ import annotations

import base64
import fcntl
import hashlib
import io
import json
import os
import subprocess
import tarfile
import time
from pathlib import Path

ROOT = Path("/opt/minimoi-staging")
PACKS = ROOT / "packs"
MC, PORTAL = "minimoi-mc-agent", "minimoi-portal"
MC_SERVICE, PORTAL_SERVICE = "mc-agent", "portal"
IMAGE_DIR = "/opt/minimoi/mc-agent"
PLUGIN_TOOLS = IMAGE_DIR + "/plugins/minimoi-tools/tools.json"
PROJECTS = {MC_SERVICE: "minimoi-mc", PORTAL_SERVICE: "minimoi-staging"}
CONTAINERS = {MC_SERVICE: MC, PORTAL_SERVICE: PORTAL}
CARDS_PY, TOOLS_JSON = "core/mc_tools/cards.py", "core/mc_tools/tools.json"
PORTAL_ENV = {"MINIMOI_CARD_PACKS": "/app/services/mc_operations/packs"}
CARD_NAME = {"type": "string", "pattern": "^[a-z0-9][a-z0-9-]{0,62}$", "minLength": 3, "maxLength": 64}
CHAT_AGENTS = ("mc-chat", "mc-agent")
UP_TIMEOUT_S = 420
HEALTH_WAIT_S = {MC_SERVICE: 600, PORTAL_SERVICE: 240}


class Refused(Exception):
    pass


def say(event, **detail):
    print(json.dumps({"event": event, **detail}), flush=True)


def run(*args, timeout=600, env=None):
    done = subprocess.run([str(a) for a in args], capture_output=True, text=True, timeout=timeout,
                          env={**os.environ, **(env or {})})
    if done.returncode:
        PACKS.mkdir(parents=True, exist_ok=True, mode=0o755)
        log = PACKS / "error.private.log"
        handle = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)     # compose output may hold values
        os.fchmod(handle, 0o600)
        with os.fdopen(handle, "w") as out:
            out.write(done.stdout + "\n" + done.stderr)
        raise Refused(f"{' '.join(str(a) for a in args[:3])} failed (details in {log} on the host)")
    return done.stdout


def inspect(name):
    return json.loads(run("docker", "inspect", name))[0]


# ── compose, exactly as the running container was started ────────────────────

def compose_of(info):
    labels = info["Config"]["Labels"]
    split = lambda key: [p for p in (labels.get(key) or "").split(",") if p]
    return {"project": labels["com.docker.compose.project"],
            "files": split("com.docker.compose.project.config_files"),
            "env_files": split("com.docker.compose.project.environment_file")}


def base_files(files):
    """The compose files without any pack overlay: what "current" means."""
    return [f for f in files if not str(f).startswith(str(PACKS) + "/")]


def compose(spec, files, *args, timeout=600):
    cmd = ["docker", "compose", "-p", spec["project"]]
    for env_file in spec["env_files"]:
        cmd += ["--env-file", env_file]
    for name in files:
        cmd += ["-f", name]
    env = {}
    release = ROOT / "mc/RELEASE"
    if spec["project"] == "minimoi-mc" and release.exists():
        env["MC_IMAGE_TAG"] = release.read_text().strip()
    return run(*cmd, *args, timeout=timeout, env=env)


def render(spec, files, service):
    """The service as compose would start it, with the real names of its networks and named volumes alongside."""
    config = json.loads(compose(spec, files, "config", "--format", "json"))
    out = config["services"][service]
    named = lambda kind, key: ((config.get(kind) or {}).get(key) or {}).get("name") or key
    out["x_networks"] = sorted(named("networks", k) for k in out.get("networks") or {})
    out["x_volumes"] = {v["target"]: named("volumes", v["source"]) for v in out.get("volumes") or []
                        if v.get("type") == "volume" and v.get("source")}
    return out


def drift(service, info, baked_env, image_id, ignore_targets=(), ignore_env=()):
    """Names (never values) of what `service`, as rendered, would change in the running container."""
    found = []
    if image_id != info["Image"]:
        found.append("image")
    raw = service.get("environment") or {}
    if isinstance(raw, list):
        raw = dict(item.split("=", 1) for item in raw if "=" in item)
    wanted = {k: str(v).replace("$$", "$") for k, v in raw.items() if v is not None}
    running = dict(item.split("=", 1) for item in info["Config"].get("Env") or [])
    found += [f"env:{k}" for k, v in wanted.items() if running.get(k) != v and k not in ignore_env]
    found += [f"env:{k}" for k, v in running.items()
              if k not in wanted and baked_env.get(k) != v and k not in ignore_env]
    targets = {m["Destination"] for m in info.get("Mounts") or []}
    rendered = {v["target"] for v in service.get("volumes") or []}
    found += [f"mount:{t}" for t in sorted((targets ^ rendered) - set(ignore_targets))]
    sources = {m["Destination"]: m.get("Source") for m in info.get("Mounts") or [] if m.get("Type") == "bind"}
    found += [f"mount-source:{v['target']}" for v in service.get("volumes") or []
              if v.get("type") == "bind" and v["target"] in sources and v["target"] not in ignore_targets
              and sources[v["target"]] != v.get("source")]
    return found


def shape_drift(service, info, image):
    """Names of what else would change: command, user, ports, networks, named volumes and privileges."""
    found, host_config = [], info.get("HostConfig") or {}
    plain = lambda value: [str(v).replace("$$", "$") for v in ([value] if isinstance(value, str) else value or [])]
    command = service.get("command") or (None if service.get("entrypoint") else image.get("Cmd"))
    if plain(command) != plain(info["Config"].get("Cmd")):
        found.append("command")
    if plain(service.get("entrypoint") or image.get("Entrypoint")) != plain(info["Config"].get("Entrypoint")):
        found.append("entrypoint")
    if (service.get("user") or image.get("User") or "") != (info["Config"].get("User") or ""):
        found.append("user")
    wanted = {(f"{p['target']}/{p.get('protocol') or 'tcp'}", str(p.get("published") or ""), p.get("host_ip") or "")
              for p in service.get("ports") or []}
    bound = {(port, b.get("HostPort") or "", b.get("HostIp") or "")
             for port, bindings in (host_config.get("PortBindings") or {}).items() for b in bindings or []}
    if wanted != bound:
        found.append("ports")
    if not service.get("network_mode"):
        if service.get("x_networks", []) != sorted((info.get("NetworkSettings") or {}).get("Networks") or {}):
            found.append("networks")
    volumes = {m["Destination"]: m.get("Name") for m in info.get("Mounts") or [] if m.get("Type") == "volume"}
    found += [f"volume:{t}" for t, name in (service.get("x_volumes") or {}).items() if volumes.get(t) != name]
    caps = lambda values: sorted(str(v).upper().removeprefix("CAP_") for v in values or [])
    for key, running_key in (("cap_add", "CapAdd"), ("cap_drop", "CapDrop")):
        if caps(service.get(key)) != caps(host_config.get(running_key)):
            found.append(key)
    for key, running_key in (("privileged", "Privileged"), ("read_only", "ReadonlyRootfs")):
        if bool(service.get(key)) != bool(host_config.get(running_key)):
            found.append(key)
    return found


def service_hash(spec, files, service):
    """Compose's hash of the whole service definition. Compared with itself, before a switch and after the way back;
    never with the container's label, which does not match for services started with --no-deps."""
    return compose(spec, files, "config", "--hash", service).split()[-1]


def differences_from(spec, files, service, info, ignore_targets=(), ignore_env=()):
    rendered = render(spec, files, service)
    image = json.loads(run("docker", "image", "inspect", info["Image"]))[0]
    baked = dict(item.split("=", 1) for item in image["Config"].get("Env") or [])
    image_id = json.loads(run("docker", "image", "inspect", rendered["image"]))[0]["Id"]
    return drift(rendered, info, baked, image_id, ignore_targets, ignore_env) + shape_drift(rendered, info,
                                                                                         image["Config"])


def check_render_matches_running(spec, service, info):
    differences = differences_from(spec, spec["files"], service, info)
    if differences:
        raise Refused(f"the compose files of {service} no longer render what is running: {', '.join(differences[:12])}")


def check_overlay_adds_only(spec, service, overlay, targets, env):
    """The overlay may add exactly these mounts and these settings, and change nothing else."""
    before = render(spec, base_files(spec["files"]), service)
    after = render(spec, base_files(spec["files"]) + [str(overlay)], service)
    mine = {v["target"]: v for v in after.get("volumes") or []}
    if not set(targets) <= set(mine):
        raise Refused(f"{service}: the overlay's mounts are not in the render")
    for key in set(before) | set(after):
        if key not in ("volumes", "environment") and before.get(key) != after.get(key):
            raise Refused(f"{service}: the overlay changes {key}, not only mounts")
    if {**(before.get("environment") or {}), **env} != (after.get("environment") or {}):
        raise Refused(f"{service}: the overlay changes environment beyond {', '.join(env) or 'nothing'}")
    kept = {v["target"]: v for v in before.get("volumes") or []}
    for target, volume in kept.items():
        if target not in targets and mine.get(target) != volume:
            raise Refused(f"{service}: the overlay changes the mount at {target}")
    if set(mine) - set(kept) - set(targets):
        raise Refused(f"{service}: the overlay adds mounts it should not")


# ── the pack's files ─────────────────────────────────────────────────────────

def unpack(payload, folder):
    """Write the payload's files under `folder`, readable by the containers' users."""
    with tarfile.open(fileobj=io.BytesIO(base64.b64decode(payload)), mode="r:gz") as tar:
        for member in tar.getmembers():
            parts = Path(member.name).parts
            if not member.isfile() or member.name.startswith("/") or ".." in parts:
                raise Refused(f"unexpected entry in the payload: {member.name}")
            out = folder / member.name
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(tar.extractfile(member).read())
    for path in [folder, *folder.rglob("*")]:
        path.chmod(0o755 if path.is_dir() else 0o644)


def from_image(image, path):
    return run("docker", "run", "--rm", "--network", "none", "--entrypoint", "cat", image, path)


def config_with_skills(text, skills):
    config = json.loads(text)
    for name in CHAT_AGENTS:
        config["agents"]["entries"][name]["skills"] = list(skills)
    return json.dumps(config, indent=2) + "\n"


def tools_with_any_card_name(text):
    document = json.loads(text)
    card = next(t for t in document["tools"] if t["name"] == "minimoi_open_card")
    card["parameters"]["properties"]["name"] = dict(CARD_NAME)
    return json.dumps(document, indent=2) + "\n"


def bind(source, target):
    return {"type": "bind", "source": str(source), "target": target, "read_only": True}


def write(path, text, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(mode)
    return path


def prepare(payload, pack, mc_image, portal_image):
    digest = hashlib.sha256(payload.encode()).hexdigest()[:12]
    PACKS.mkdir(parents=True, exist_ok=True, mode=0o755)
    folder = PACKS / f"{pack}-{digest}"
    folder.mkdir(exist_ok=True)
    unpack(payload, folder)
    manifest = json.loads((folder / "persona/manifest.json").read_text())
    for name, wanted in manifest["files"].items():
        if hashlib.sha256((folder / "persona" / name).read_bytes()).hexdigest() != wanted:
            raise Refused(f"the pack's {name} does not match its manifest")
    write(folder / "openclaw.json", config_with_skills(from_image(mc_image, IMAGE_DIR + "/openclaw.json"),
                                                       manifest["skills"]))
    write(folder / "tools.json", tools_with_any_card_name(from_image(mc_image, PLUGIN_TOOLS)))
    # the portal's own tool file, so tools a newer portal image added stay as they are
    write(folder / "portal" / TOOLS_JSON, tools_with_any_card_name(from_image(portal_image, "/app/" + TOOLS_JSON)))
    mc_volumes = [bind(folder / "persona", IMAGE_DIR + "/persona"),
                  bind(folder / "openclaw.json", IMAGE_DIR + "/openclaw.json"),
                  bind(folder / "tools.json", PLUGIN_TOOLS)]
    portal_volumes = [bind(folder / "portal" / name, "/app/" + name) for name in (CARDS_PY, TOOLS_JSON)]
    portal_volumes.append(bind(folder / "portal/packs", PORTAL_ENV["MINIMOI_CARD_PACKS"]))
    overlays = {MC_SERVICE: write(folder / "overlay.mc.json",
                                  json.dumps({"services": {MC_SERVICE: {"volumes": mc_volumes}}})),
                PORTAL_SERVICE: write(folder / "overlay.portal.json", json.dumps(
                    {"services": {PORTAL_SERVICE: {"environment": PORTAL_ENV, "volumes": portal_volumes}}}))}
    targets = {MC_SERVICE: [v["target"] for v in mc_volumes], PORTAL_SERVICE: [v["target"] for v in portal_volumes]}
    return folder, manifest, overlays, targets


# ── reading the running state ────────────────────────────────────────────────

CARDS_CHECK = ("import hashlib,json,sys\n"
               "from core.mc_tools import cards\n"
               "from core.mc_tools.catalogue import validate\n"
               "ok=[]\n"
               "for n,d in json.loads(sys.argv[1]).items():\n"
               "    try: validate('minimoi_open_card',{'name':n}); s,t=cards.open_card(n)\n"
               "    except Exception: continue\n"
               "    if s=='ok' and hashlib.sha256(t.encode()).hexdigest()==d: ok.append(n)\n"
               "print(json.dumps(ok))\n")


def pack_cards(manifest):
    """{card name: sha256} for the cards only the pack ships."""
    carried = {"mc-building", "mc-corrections", "mc-front-door", "mc-guildhall", "mc-delivery"}
    return {n.split("/")[1]: d for n, d in manifest["files"].items()
            if n.startswith("skills/") and n.split("/")[1] not in carried}


def portal_serves(manifest):
    wanted = pack_cards(manifest)
    served = json.loads(run("docker", "exec", PORTAL, "python3", "-c", CARDS_CHECK, json.dumps(wanted)).strip())
    return sorted(served) == sorted(wanted)


def turns_claimed():
    probe = ("import os,psycopg2; c=psycopg2.connect(os.environ['DATABASE_URL'], connect_timeout=5); q=c.cursor(); "
             "q.execute(\"select count(*) from guild.mc_turn_ledger where state='claimed'\"); print(q.fetchone()[0])")
    return int(run("docker", "exec", PORTAL, "python3", "-c", probe).strip())


def wait_idle():
    for _ in range(40):
        if turns_claimed() == 0:
            return
        time.sleep(6)
    raise Refused("Master Craftsman stayed busy for 4 minutes; nothing more was recreated")


def portal_answers():
    probe = "import urllib.request; urllib.request.urlopen('http://127.0.0.1:5001/health', timeout=5)"
    try:
        run("docker", "exec", PORTAL, "python3", "-c", probe, timeout=30)
    except (Refused, subprocess.TimeoutExpired):
        return False
    return True


def persona_now():
    return run("docker", "exec", MC, "head", "-n", "1", "/home/node/.openclaw/workspace-mc/AGENTS.md").strip()


def skills_now():
    js = ("const c=JSON.parse(require('fs').readFileSync('/home/node/.openclaw/openclaw.json'));"
          "console.log(JSON.stringify(c.agents.entries['mc-chat'].skills))")
    return json.loads(run("docker", "exec", MC, "node", "-e", js))


def wait_healthy(service):
    """MC has a health check. The portal has none, so it must answer on its health page."""
    name, seconds = CONTAINERS[service], HEALTH_WAIT_S[service]
    deadline = time.time() + seconds
    while time.time() < deadline:
        state = inspect(name)["State"]
        if state.get("Health"):
            if state["Health"].get("Status") == "healthy":
                return
        elif state.get("Status") == "running" and (service != PORTAL_SERVICE or portal_answers()):
            return
        time.sleep(10)
    raise Refused(f"{name} was not healthy after {seconds} s")


def recreate(spec, files, service):
    say("recreating", service=service, note="Master Craftsman is down while it starts" if service == MC_SERVICE else "")
    compose(spec, files, "up", "-d", "--no-deps", "--no-build", service, timeout=UP_TIMEOUT_S)
    wait_healthy(service)


def require_staging(spec, service):
    """Production uses the same container names: refuse anywhere but the staging host's own compose projects."""
    if spec["project"] != PROJECTS[service] or not (ROOT / "mc/RELEASE").exists():
        raise Refused(f"this is not the staging host: {service} is not in the staging project; nothing was changed")


def running(service):
    """(container info, compose spec), or (None, None) when the container is not there."""
    try:
        info = inspect(CONTAINERS[service])
    except Refused:
        return None, None
    spec = compose_of(info)
    require_staging(spec, service)
    return info, spec


def on_pack(spec):
    return spec["files"] != base_files(spec["files"])


def state_file():
    return PACKS / "state.json"


def load_state():
    try:
        return json.loads(state_file().read_text())
    except FileNotFoundError:
        return None


def as_before(spec, service):
    """What this service was started from, without any pack: enough to start it again from the saved record alone."""
    base = base_files(spec["files"])
    return {"project": spec["project"], "files": base, "env_files": spec["env_files"],
            "hash": service_hash(spec, base, service)}


def status():
    out = {}
    for service in (MC_SERVICE, PORTAL_SERVICE):
        info, spec = running(service)
        if not info:
            out[service] = {"container": "missing"}
            continue
        out[service] = {"pack_overlay": [f for f in spec["files"] if f not in base_files(spec["files"])],
                        "differs_from_compose": differences_from(spec, spec["files"], service, info)[:12]}
    say("status", persona=persona_now().split("persona ")[-1], skills=skills_now(),
        health=(inspect(MC)["State"].get("Health") or {}).get("Status"), portal_answers=portal_answers(),
        claimed_turns=turns_claimed(), saved_state=load_state() is not None, services=out)


# ── the switch ───────────────────────────────────────────────────────────────

def to_pack(payload, pack, dry_run):
    info, spec = running(MC_SERVICE)
    portal, portal_spec = running(PORTAL_SERVICE)
    if not info or not portal:
        raise Refused("Master Craftsman or the portal is not there; nothing was changed")
    check_render_matches_running(spec, MC_SERVICE, info)
    folder, manifest, overlays, targets = prepare(payload, pack, info["Image"], portal["Image"])
    check_overlay_adds_only(spec, MC_SERVICE, overlays[MC_SERVICE], targets[MC_SERVICE], {})
    say("prepared", folder=str(folder), version=manifest["version"], skills=manifest["skills"])

    need_portal = not portal_serves(manifest)
    if need_portal:
        have = hashlib.sha256(from_image(portal["Image"], "/app/" + CARDS_PY).encode()).hexdigest()
        known = json.loads((folder / "base_hashes.json").read_text())[CARDS_PY]
        if have not in (known, hashlib.sha256((folder / "portal" / CARDS_PY).read_bytes()).hexdigest()):
            raise Refused(f"the portal image's {CARDS_PY} is not one this was written against; update the switch")
        check_render_matches_running(portal_spec, PORTAL_SERVICE, portal)
        check_overlay_adds_only(portal_spec, PORTAL_SERVICE, overlays[PORTAL_SERVICE], targets[PORTAL_SERVICE],
                                PORTAL_ENV)
    say("checked", portal_needs_change=need_portal)
    if dry_run:
        say("dry_run", note="nothing was recreated")
        return

    # What ran before the first pack, written before anything is touched: the way back does not depend on this run.
    # Each part is refreshed whenever it is off the pack, so a deploy in between does not leave a stale record.
    state = load_state() or {}
    for service, current in ((MC_SERVICE, spec), (PORTAL_SERVICE, portal_spec)):
        if not on_pack(current) or service not in state:
            state[service] = as_before(current, service)
    if not on_pack(spec):
        state.update(persona=persona_now(), skills=skills_now())
    write(state_file(), json.dumps(state))
    wait_idle()
    changed = []
    try:
        if need_portal:
            changed.append((PORTAL_SERVICE, portal_spec))
            recreate(portal_spec, base_files(portal_spec["files"]) + [str(overlays[PORTAL_SERVICE])], PORTAL_SERVICE)
            if not portal_serves(manifest):
                raise Refused("the portal still does not serve the pack's cards")
        wait_idle()
        changed.append((MC_SERVICE, spec))
        recreate(spec, base_files(spec["files"]) + [str(overlays[MC_SERVICE])], MC_SERVICE)
        if not persona_now().endswith("persona " + manifest["version"]):
            raise Refused(f"Master Craftsman did not load {manifest['version']}")
        if skills_now() != manifest["skills"]:
            raise Refused("Master Craftsman's live skill list is not the pack's")
    except Exception:
        for service, was in reversed(changed):                   # everything this run touched, back as it was
            try:
                recreate(was, was["files"], service)
                say("reverted", service=service)
            except Exception as failed:
                say("revert_failed", service=service, why=type(failed).__name__, next="run: mc_pack.py current --force")
        raise
    say("switched", persona=manifest["version"], skills=skills_now())


def to_current(dry_run, force):
    state = load_state()
    plan = []
    for service in (MC_SERVICE, PORTAL_SERVICE):                 # MC first: it stops asking before cards stop
        info, spec = running(service)
        if info and not on_pack(spec):
            continue
        if not info:
            if not state:
                raise Refused(f"{service} is not there and there is no saved record to start it from")
            plan.append((service, state[service]))
            continue
        if not force:
            mine = {m["Destination"] for m in info.get("Mounts") or [] if str(m.get("Source", "")).startswith(str(PACKS) + "/")}
            added = PORTAL_ENV if service == PORTAL_SERVICE else {}
            differences = differences_from(spec, base_files(spec["files"]), service, info, mine, added)
            if differences:
                raise Refused(f"removing the pack from {service} would also change: {', '.join(differences[:12])}. "
                              "Look, then add --force to do it anyway")
        plan.append((service, {**spec, "files": base_files(spec["files"])}))
    if not plan:
        say("already_current", persona=persona_now().split("persona ")[-1],
            health=(inspect(MC)["State"].get("Health") or {}).get("Status"))
        return
    if dry_run:
        say("dry_run", note="nothing was recreated", would_recreate=[service for service, _ in plan])
        return
    try:
        wait_idle()
    except Refused as why:
        if not force:
            raise Refused(f"cannot recreate yet: {why}. If the portal is down or a turn is stuck, add --force") from None
    for service, target in plan:
        recreate(target, target["files"], service)
    result = {"persona": persona_now().split("persona ")[-1], "skills": skills_now()}
    if state:
        wrong = [n for n, now in (("persona", persona_now()), ("skills", skills_now())) if n in state and now != state[n]]
        result["compose_definition_as_before"] = {
            s: service_hash(running(s)[1], running(s)[1]["files"], s) == state[s]["hash"]
            for s in (MC_SERVICE, PORTAL_SERVICE)}
        if wrong:
            raise Refused(f"recreated, but {' and '.join(wrong)} differ from before the switch; the record is kept")
        state_file().unlink()
    say("switched", **result)


def lock():
    """One switch at a time on the host."""
    PACKS.mkdir(parents=True, exist_ok=True, mode=0o755)
    PACKS.chmod(0o755)
    handle = open(PACKS / ".lock", "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise Refused("another switch is running on the host") from None
    return handle


def main(op, payload, pack, dry_run, base_hashes, force=False):
    if op == "status":
        status()
        return
    held = lock()                                                # noqa: F841 - held until the process ends
    if op == "current":
        to_current(dry_run, force)
    elif op == "pack":
        digest = hashlib.sha256(payload.encode()).hexdigest()[:12]
        folder = PACKS / f"{pack}-{digest}"
        folder.mkdir(parents=True, exist_ok=True)
        write(folder / "base_hashes.json", json.dumps(base_hashes))
        to_pack(payload, pack, dry_run)
    else:
        raise Refused("unknown operation")


if __name__ == "__main__":
    request = json.loads(base64.b64decode(os.environ["MC_PACK_REQUEST"]))
    try:
        main(request["op"], request.get("payload", ""), request.get("pack", ""), request.get("dry_run", False),
             request.get("base_hashes", {}), request.get("force", False))
    except Refused as refused:
        say("refused", why=str(refused))
        raise SystemExit(1)
