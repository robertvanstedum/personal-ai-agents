#!/usr/bin/env python3
"""The staging half of mc_pack.py. Runs ON the staging host as root, sent through SSM.

It changes what Master Craftsman's container loads by adding or removing one compose overlay of read-only mounts:
the pack's persona folder, a copy of the image's OpenClaw config with the pack's skill list, and the plugin's tool
file with a card name open to any name. "current" is the container exactly as it was before: the same compose files,
without the overlay. No image is built.

It prints names, paths and short ids only: never an environment value, a key or a conversation.
"""
from __future__ import annotations

import base64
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
PORTAL_FILES = ("core/mc_tools/cards.py", "core/mc_tools/tools.json")
CARD_NAME = {"type": "string", "pattern": "^[a-z0-9][a-z0-9-]{0,62}$", "minLength": 3, "maxLength": 64}
CHAT_AGENTS = ("mc-chat", "mc-agent")
HEALTH_WAIT_S = 900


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
        log.write_text(done.stdout + "\n" + done.stderr)
        log.chmod(0o600)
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
    return json.loads(compose(spec, files, "config", "--format", "json"))["services"][service]


def drift(service, info, baked_env, image_id):
    """Names (never values) of what `service`, as rendered, would change in the running container."""
    found = []
    if image_id != info["Image"]:
        found.append("image")
    raw = service.get("environment") or {}
    if isinstance(raw, list):
        raw = dict(item.split("=", 1) for item in raw if "=" in item)
    wanted = {k: str(v).replace("$$", "$") for k, v in raw.items() if v is not None}
    running = dict(item.split("=", 1) for item in info["Config"].get("Env") or [])
    found += [f"env:{k}" for k, v in wanted.items() if running.get(k) != v]
    found += [f"env:{k}" for k, v in running.items() if k not in wanted and baked_env.get(k) != v]
    targets = {m["Destination"] for m in info.get("Mounts") or []}
    rendered = {v["target"] for v in service.get("volumes") or []}
    found += [f"mount:{t}" for t in sorted(targets ^ rendered)]
    sources = {m["Destination"]: m.get("Source") for m in info.get("Mounts") or [] if m.get("Type") == "bind"}
    found += [f"mount-source:{v['target']}" for v in service.get("volumes") or []
              if v.get("type") == "bind" and v["target"] in sources and sources[v["target"]] != v.get("source")]
    return found


def check_render_matches_running(spec, service, info):
    rendered = render(spec, spec["files"], service)
    image = json.loads(run("docker", "image", "inspect", info["Image"]))[0]
    baked = dict(item.split("=", 1) for item in image["Config"].get("Env") or [])
    image_id = json.loads(run("docker", "image", "inspect", rendered["image"]))[0]["Id"]
    differences = drift(rendered, info, baked, image_id)
    if differences:
        raise Refused(f"the compose files of {service} no longer render what is running: {', '.join(differences[:12])}")


def check_only_mounts_added(spec, service, overlay, targets):
    before = render(spec, base_files(spec["files"]), service)
    after = render(spec, base_files(spec["files"]) + [str(overlay)], service)
    mine = {v["target"]: v for v in after.get("volumes") or []}
    if not set(targets) <= set(mine):
        raise Refused(f"{service}: the overlay's mounts are not in the render")
    for key in set(before) | set(after):
        if key != "volumes" and before.get(key) != after.get(key):
            raise Refused(f"{service}: the overlay changes {key}, not only mounts")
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


def prepare(payload, pack, mc_image):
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
    mc_volumes = [bind(folder / "persona", IMAGE_DIR + "/persona"),
                  bind(folder / "openclaw.json", IMAGE_DIR + "/openclaw.json"),
                  bind(folder / "tools.json", PLUGIN_TOOLS)]
    portal_volumes = [bind(folder / "portal" / name, "/app/" + name) for name in PORTAL_FILES]
    portal_volumes.append(bind(folder / "portal/packs", "/app/services/mc_operations/packs"))
    overlays = {MC_SERVICE: write(folder / "overlay.mc.json",
                                  json.dumps({"services": {MC_SERVICE: {"volumes": mc_volumes}}})),
                PORTAL_SERVICE: write(folder / "overlay.portal.json",
                                      json.dumps({"services": {PORTAL_SERVICE: {"volumes": portal_volumes}}}))}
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
    raise Refused("Master Craftsman stayed busy for 4 minutes; nothing was recreated")


def persona_now():
    return run("docker", "exec", MC, "head", "-n", "1", "/home/node/.openclaw/workspace-mc/AGENTS.md").strip()


def skills_now():
    js = ("const c=JSON.parse(require('fs').readFileSync('/home/node/.openclaw/openclaw.json'));"
          "console.log(JSON.stringify(c.agents.entries['mc-chat'].skills))")
    return json.loads(run("docker", "exec", MC, "node", "-e", js))


def wait_healthy(name, seconds=HEALTH_WAIT_S):
    deadline = time.time() + seconds
    while time.time() < deadline:
        state = inspect(name)["State"]
        health = (state.get("Health") or {}).get("Status") or state.get("Status")
        if health == "healthy" or (not state.get("Health") and health == "running"):
            return
        time.sleep(10)
    raise Refused(f"{name} was not healthy after {seconds} s")


def recreate(spec, files, service, container):
    say("recreating", service=service, note="Master Craftsman is down while it starts" if service == MC_SERVICE else "")
    compose(spec, files, "up", "-d", "--no-deps", "--no-build", service, timeout=900)
    wait_healthy(container)


def status():
    info = inspect(MC)
    spec = compose_of(info)
    overlays = [f for f in spec["files"] if f not in base_files(spec["files"])]
    portal_overlays = [f for f in compose_of(inspect(PORTAL))["files"] if str(f).startswith(str(PACKS) + "/")]
    say("status", persona=persona_now().split("persona ")[-1], skills=skills_now(),
        health=(info["State"].get("Health") or {}).get("Status"), pack_overlay=overlays,
        portal_pack_overlay=portal_overlays, claimed_turns=turns_claimed())


# ── the switch ───────────────────────────────────────────────────────────────

def to_pack(payload, pack, dry_run):
    info = inspect(MC)
    spec = compose_of(info)
    check_render_matches_running(spec, MC_SERVICE, info)
    folder, manifest, overlays, targets = prepare(payload, pack, info["Image"])
    check_only_mounts_added(spec, MC_SERVICE, overlays[MC_SERVICE], targets[MC_SERVICE])
    say("prepared", folder=str(folder), version=manifest["version"], skills=manifest["skills"])

    portal = inspect(PORTAL)
    portal_spec = compose_of(portal)
    need_portal = not portal_serves(manifest)
    if need_portal:
        for name in PORTAL_FILES:
            have = hashlib.sha256(from_image(portal["Image"], "/app/" + name).encode()).hexdigest()
            wanted = json.loads((folder / "base_hashes.json").read_text())[name]
            if have != wanted:
                raise Refused(f"the portal image's {name} is not the one this was written against; "
                              "build the portal from the staging line with this change instead")
        check_render_matches_running(portal_spec, PORTAL_SERVICE, portal)
        check_only_mounts_added(portal_spec, PORTAL_SERVICE, overlays[PORTAL_SERVICE], targets[PORTAL_SERVICE])
    say("checked", portal_needs_change=need_portal)
    if dry_run:
        say("dry_run", note="nothing was recreated")
        return

    wait_idle()
    if need_portal:
        portal_base = base_files(portal_spec["files"])
        try:
            recreate(portal_spec, portal_base + [str(overlays[PORTAL_SERVICE])], PORTAL_SERVICE, PORTAL)
            if not portal_serves(manifest):
                raise Refused("the portal still does not serve the pack's cards")
        except Exception:
            recreate(portal_spec, portal_base, PORTAL_SERVICE, PORTAL)
            say("reverted", service=PORTAL_SERVICE)
            raise
    base = base_files(spec["files"])
    try:
        recreate(spec, base + [str(overlays[MC_SERVICE])], MC_SERVICE, MC)
        if not persona_now().endswith("persona " + manifest["version"]):
            raise Refused(f"Master Craftsman did not load {manifest['version']}")
        if skills_now() != manifest["skills"]:
            raise Refused("Master Craftsman's live skill list is not the pack's")
    except Exception:
        recreate(spec, base, MC_SERVICE, MC)
        say("reverted", service=MC_SERVICE, persona=persona_now().split("persona ")[-1])
        raise
    say("switched", persona=manifest["version"], skills=skills_now())


def to_current(dry_run):
    info = inspect(MC)
    spec = compose_of(info)
    base = base_files(spec["files"])
    if base == spec["files"]:
        say("already_current", persona=persona_now().split("persona ")[-1])
        return
    check_render_matches_running(spec, MC_SERVICE, info)
    render(spec, base, MC_SERVICE)
    if dry_run:
        say("dry_run", note="nothing was recreated", compose_files=len(base))
        return
    wait_idle()
    recreate(spec, base, MC_SERVICE, MC)
    say("switched", persona=persona_now().split("persona ")[-1], skills=skills_now())


def main(op, payload, pack, dry_run, base_hashes):
    if op == "status":
        status()
    elif op == "current":
        to_current(dry_run)
    elif op == "pack":
        digest = hashlib.sha256(payload.encode()).hexdigest()[:12]
        folder = PACKS / f"{pack}-{digest}"
        folder.mkdir(parents=True, exist_ok=True)
        PACKS.chmod(0o755)
        write(folder / "base_hashes.json", json.dumps(base_hashes))
        to_pack(payload, pack, dry_run)
    else:
        raise Refused("unknown operation")


if __name__ == "__main__":
    request = json.loads(base64.b64decode(os.environ["MC_PACK_REQUEST"]))
    try:
        main(request["op"], request.get("payload", ""), request.get("pack", ""), request.get("dry_run", False),
             request.get("base_hashes", {}))
    except Refused as refused:
        say("refused", why=str(refused))
        raise SystemExit(1)
