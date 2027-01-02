"""Master Craftsman stage A on staging (MC spec v0.8, v0.9): MC's own Compose
project, the permanent gateway attachment to mc-net, focus.sh, mc.sh, and
production and CoS left as they are.

Static boundary checks C1, C2 and C6 run here on the rendered Compose; the
running-container checks (C1-C8) are scripts/staging/mc_probe/stage_a.py.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from tests.host_bash import BASH, REASON
from test_staging_environment import (  # noqa: F401  (shell is a fixture)
    FAKE_DOCKER, PROD, SCRIPTS, STAGING, _compose_config, _git, _load, _staging_world, _up, _write_exe, shell)

REPO = Path(__file__).resolve().parent.parent
MC_FILE = REPO / "docker-compose.mc.yml"
COS_NAMES = {"MINIMOI_MODEL_GATEWAY_KEY", "COS_AGENT_A_GATEWAY_TOKEN", "ANTHROPIC_API_KEY", "XAI_API_KEY",
             "OPENAI_API_KEY", "DATABASE_URL", "LITELLM_MASTER_KEY", "MINIMOI_MODEL_GATEWAY_RECEIPT_KEY",
             "MC_ANTHROPIC_API_KEY", "GATEWAY_ANTHROPIC_API_KEY", "GATEWAY_XAI_API_KEY"}


BASELINE = Path(__file__).resolve().parent / "staging_mc_stage_a_baseline"


def _baseline_doc() -> dict:
    """The reviewed baseline these checks compare with, committed beside them (baseline.json), so CI's one-commit
    checkout compares deterministically. A missing baseline fails, never skips: these are safety checks."""
    path = BASELINE / "baseline.json"
    if not path.is_file():
        pytest.fail(f"required safety baseline missing: {path.relative_to(REPO)}")
    return json.loads(path.read_text())


def _main(path):
    """The reviewed baseline's copy of a compose file (was: origin/main, which CI's test job does not fetch)."""
    if path not in _baseline_doc()["copies"] or not (BASELINE / path).is_file():
        pytest.fail(f"required safety baseline missing: {path} in {BASELINE.relative_to(REPO)}")
    return (BASELINE / path).read_text()


def _mc_render(env=None):
    return yaml.safe_load(_compose_config(MC_FILE, env_extra={"MINIMOI_IMAGE_TAG": "abc1234",
                                                                "MC_OPENCLAW_GATEWAY_TOKEN": "t",
                                                                "MC_RELAY_TOKEN": "r", **(env or {})}))


# ── MC's own project: C1, C2 on the render ────────────────────────────────────

def test_mc_project_is_one_isolated_service():
    rendered = _mc_render()
    assert set(rendered["services"]) == {"mc-agent", "mc-relay"}      # the relay is stage B
    mc = rendered["services"]["mc-agent"]
    assert mc["image"] == "minimoi-staging/mc-agent:abc1234" and mc["pull_policy"] == "never"
    assert mc["container_name"] == "minimoi-mc-agent"
    assert list(mc["networks"]) == ["mc-net"]
    assert rendered["networks"]["mc-net"] == {"name": "minimoi-staging-mc-net", "external": True}
    assert rendered["networks"]["mc-front"] == {"name": "minimoi-staging-mc-front", "external": True}
    assert "ports" not in mc and "env_file" not in mc and "depends_on" not in mc
    assert "privileged" not in mc and "cap_add" not in mc
    assert mc["cap_drop"] == ["ALL"] and mc["security_opt"] == ["no-new-privileges:true"]


def test_c1_only_its_own_volumes():
    rendered = _mc_render()
    mounts = rendered["services"]["mc-agent"]["volumes"]
    assert [(m["type"], m["source"], m["target"]) for m in mounts] == [
        ("volume", "mc-agent-state", "/home/node/.openclaw"), ("volume", "mc-agent-auth", "/home/node/.config/openclaw")]
    assert rendered["volumes"] == {
        "mc-agent-state": {"name": "minimoi-staging-mc-agent-state", "external": True},
        "mc-agent-auth": {"name": "minimoi-staging-mc-agent-auth", "external": True}}
    cos = _load(PROD)["services"]["cos-agent-a"]["volumes"]
    sources = {v["source"] if isinstance(v, dict) else v.split(":")[0] for v in cos}
    assert not sources & {"mc-agent-state", "mc-agent-auth"}


def test_c2_no_cos_credential_and_a_refused_placeholder_key():
    env = _mc_render()["services"]["mc-agent"]["environment"]
    assert not set(env) & COS_NAMES
    assert env["MC_MODEL_GATEWAY_KEY"] == "mc-placeholder-not-a-key"
    assert env["OPENCLAW_GATEWAY_TOKEN"] == "t"
    assert env["MALLOC_ARENA_MAX"] == "2" and "NODE_OPTIONS" not in env
    text = MC_FILE.read_text()
    assert "${MC_OPENCLAW_GATEWAY_TOKEN:?" in text   # MC's own token is required, never defaulted


def test_restart_oom_memory_and_slow_first_start():
    mc = _mc_render()["services"]["mc-agent"]
    assert mc["restart"] == "on-failure:3"
    assert mc["oom_score_adj"] == 1000
    assert int(mc["mem_limit"]) == 1200 * 1024 * 1024
    assert mc["stop_grace_period"] == "30s"
    check = mc["healthcheck"]
    assert "/tmp/minimoi-mc/serving" in check["test"][3]
    assert check["start_period"] in ("10m0s", "600s")


def test_mc_image_uses_cos_s_pinned_openclaw_and_none_of_cos_s_files():
    mc_df = (REPO / "docker" / "Dockerfile.mc-agent").read_text()
    cos_df = (REPO / "docker" / "Dockerfile.cos-agent-a").read_text()
    pin = next(l for l in cos_df.splitlines() if l.startswith("FROM "))
    assert [l for l in mc_df.splitlines() if l.startswith("FROM ")] == [pin]
    assert "docker/cos-agent-a" not in mc_df
    assert 'ENTRYPOINT ["tini", "-g", "--", "/opt/minimoi/mc-agent/start-mc.sh"]' in mc_df


# ── the main stack: CoS untouched, gateway permanently on mc-net (C6) ────────

def test_staging_gateway_is_permanently_on_the_internal_mc_net():
    staging = _load(STAGING)
    assert staging["services"]["model-gateway"]["networks"] == ["default", "mc-net"]
    assert staging["networks"]["mc-net"] == {
        "name": "minimoi-staging-mc-net", "internal": True,
        # No host address: without it MC could reach the VM through the bridge IP (#250 review F1).
        "driver_opts": {"com.docker.network.bridge.gateway_mode_ipv4": "isolated"}}
    for name, service in staging["services"].items():
        if name != "model-gateway":
            assert "mc-net" not in (service.get("networks") or []), name


# Staging-only portal settings added after main, compared by their own tests:
# the Systems light's URL for the Mac's native Operations agent.
STAGING_ONLY_ENV = {"GUILD_OPERATIONS_STATUS_URL",
                    "RECORDS_BACKEND"}      # Rooms' internal Records origin (Guild 1.1 slice 4)


def _staging_render(files):
    return yaml.safe_load(_compose_config(*files, env_extra={"MINIMOI_ROOT": "/Users/x/minimoi-staging",
                                                             "MINIMOI_IMAGE_TAG": "abc1234"}))


def _without_own_usage_folder(after_svc, before_svc):
    """after, minus each root writer's own usage folder (the U2 ownership fix:
    MINIMOI_USAGE_WRITER, the read-write own folder, the shared store read-only),
    which main does not have yet."""
    out = dict(after_svc)
    if "environment" in out:
        out["environment"] = {k: v for k, v in out["environment"].items()
                              if k != "MINIMOI_USAGE_WRITER" or k in (before_svc.get("environment") or {})}
    if "volumes" in out:
        before_by_target = {v["target"]: v for v in before_svc.get("volumes", [])}
        out["volumes"] = [before_by_target.get(v["target"], v) if v["target"] == "/app/data/usage" else v
                          for v in out["volumes"]
                          if not (v["target"].startswith("/app/data/usage/") and v["target"] not in before_by_target)]
    return out


def test_c6_cos_render_is_identical_to_main_and_only_the_gateway_gains_mc_net(tmp_path):
    main_staging = _main("docker-compose.staging.yml")
    main_prod = _main("docker-compose.prod.yml")
    (tmp_path / "docker-compose.prod.yml").write_text(main_prod)
    (tmp_path / "docker-compose.staging.yml").write_text(main_staging)
    before = _staging_render([tmp_path / "docker-compose.prod.yml", tmp_path / "docker-compose.staging.yml"])
    after = _staging_render([PROD, STAGING])
    # Also the Guild Media library's staging-only folder (Guild 1.1 slice 3), which main does not have yet.
    usage_env = {"MINIMOI_USAGE_DIR", "MINIMOI_ENV", "MINIMOI_WORKSHOPS_DIR", "MINIMOI_WORKSHOP_ID",
                 "MINIMOI_GUILD_MC_STREAM", "MINIMOI_MEDIA_DIR"}
    usage_targets = {"/app/usage_record.py", "/app/usage_recorder.py", "/app/usage-data", "/app/data/usage",
                     "/app/data/usage/portal", "/app/data/workshops", "/app/runtime/media"}

    def without_usage(after_svc, before_svc):
        """after, minus the usage-record additions (U1/U2) that main does not have yet."""
        out = dict(after_svc)
        env_b = before_svc.get("environment") or {}
        if "environment" in out:
            out["environment"] = {k: v for k, v in out["environment"].items()
                                  if k not in usage_env | STAGING_ONLY_ENV or k in env_b}
        targets_b = {v["target"] for v in before_svc.get("volumes", [])}
        if "volumes" in out:
            # The usage store's mounts are compared by their own tests (the
            # portal's became read-write for its runtime-stream records, S1).
            before_usage = {v["target"]: v for v in before_svc.get("volumes", []) if v["target"] in usage_targets}
            out["volumes"] = [before_usage.get(v["target"], v) for v in out["volumes"]
                              if v["target"] not in usage_targets or v["target"] in targets_b]
            if not out["volumes"] and "volumes" not in before_svc:
                del out["volumes"]
        # Rooms' internal network (Guild 1.1 slice 4), which main does not have yet.
        if "networks" in out and "records-net" not in (before_svc.get("networks") or {}):
            out["networks"] = {k: v for k, v in out["networks"].items() if k != "records-net"}
        return out

    for name in before["services"]:
        if name == "model-gateway":
            continue
        after_svc = _without_own_usage_folder(after["services"][name], before["services"][name])
        assert without_usage(after_svc, before["services"][name]) == before["services"][name], name
    gw_before, gw_after = before["services"]["model-gateway"], after["services"]["model-gateway"]
    # The staging network contract (Codex's P1-a re-check): the gateway keeps exactly the networks production declares
    # for it (default, and mc-portal since main's f0f3717f) and gains staging's mc-net; every other network the
    # rendered stack defines stays forbidden to it.
    permitted = set(yaml.safe_load(PROD.read_text())["services"]["model-gateway"].get("networks") or ["default"])
    assert "default" in permitted
    assert set(gw_after["networks"]) == permitted | {"mc-net"}
    forbidden = set(after.get("networks") or {}) - permitted - {"mc-net"}
    assert not set(gw_after["networks"]) & forbidden, sorted(set(gw_after["networks"]) & forbidden)
    # Stage C: provider keys under gateway-only names, the default names empty,
    # and MC's own provider key (a placeholder until Robert's).
    env_before, env_after = gw_before["environment"], gw_after["environment"]
    assert env_after["ANTHROPIC_API_KEY"] == "" and env_after["XAI_API_KEY"] == ""
    if "GATEWAY_ANTHROPIC_API_KEY" in env_before:       # main already has stage C (#252)
        # Only the usage recorder's additions (usage-record U1), if main does not have them yet.
        usage_env = {"MINIMOI_USAGE_DIR", "MINIMOI_ENV"}
        after_env = {k: v for k, v in env_after.items() if k not in usage_env or k in env_before}
        assert after_env == env_before
        usage_mounts = {"/app/usage_record.py", "/app/usage_recorder.py", "/app/usage-data"}
        before_mounts = {v["target"] for v in gw_before.get("volumes", [])}
        after_vols = [v for v in gw_after.get("volumes", []) if v["target"] not in usage_mounts or v["target"] in before_mounts]
        assert after_vols == gw_before.get("volumes", [])
        rest = lambda g: {k: v for k, v in g.items() if k not in ("environment", "volumes")}  # noqa: E731
        assert rest(gw_after) == rest(gw_before)
        return
    assert env_after["GATEWAY_ANTHROPIC_API_KEY"] == env_before["ANTHROPIC_API_KEY"]
    assert env_after["GATEWAY_XAI_API_KEY"] == env_before["XAI_API_KEY"]
    assert env_after["MC_ANTHROPIC_API_KEY"] == "mc-anthropic-placeholder-not-a-key"
    assert set(env_after) == set(env_before) | {"GATEWAY_ANTHROPIC_API_KEY", "GATEWAY_XAI_API_KEY", "MC_ANTHROPIC_API_KEY"}
    gw_after = {k: v for k, v in gw_after.items() if k not in ("networks", "environment")}
    gw_before = {k: v for k, v in gw_before.items() if k not in ("networks", "environment")}
    assert gw_after == gw_before


UNTOUCHED = ("docker-compose.prod.yml", "docker-compose.yml", "docker/Dockerfile.cos-agent-a",
             "docker/cos-agent-a/openclaw.json", "docker/cos-agent-a/apply-config.sh",
             "services/model_gateway/litellm.prod.yaml")
# Host runtime P1-a's guarded blocks in the scoped deploy (they act only with its runtime layer on the host); the
# script without them is the reviewed baseline's, byte for byte.
P1A_BLOCKS = (("# Host runtime P1-a's production layer", "\nfi\n"),
              ("# Host runtime P1-a's EC2 witness", "\nfi\n"),
              ('\nif [[ "$WITNESS_RECREATED" == "1" ]]; then', "\nfi\n"),
              # MiniMoi 1.2's guarded blocks: each acts only with its layer on the host (tests/test_minimoi_1_2_release_scripts.py).
              ("# MiniMoi 1.2's production layer", "\nfi\n"),
              ("# MINIMOI_PARTNERSHIP_CARD_REF for this release", "\n}\n"),
              ("# MiniMoi 1.2's images and profile", "\nfi\n"),
              ("# MiniMoi 1.2's companions follow", "\nfi\n"),
              ("# MiniMoi 1.2's companions are checked", "\nfi\n"),
              # Working files' layer (issue 977): included only when its file is on the host
              # (tests/test_working_files_production_layer.py).
              ("# Working files for the partners (issue 977", "\nfi\n"),
              # Service Assurance's layer: included, built, and retained only when its file is on the host.
              ("# Service Assurance's production layer", "\nfi\n"),
              ("# Service Assurance worker image from the matching revision", "\nfi\n"),
              ("# Service Assurance worker stays with the overlay", "\nfi\n"))


def _without_p1a_blocks(text):
    for start, end in P1A_BLOCKS:
        if start not in text:
            continue
        i = text.index(start)
        j = text.index(end, i) + len(end)
        text = text[:i] + text[j:] if not start.startswith("\n") else text[:i] + "\n" + text[j:]
    return re.sub(r"\n{3,}", "\n\n", text)    # adjacent guarded blocks leave more than one blank line


def test_production_compose_and_cos_files_are_byte_identical_to_the_reviewed_baseline():
    import hashlib
    doc = _baseline_doc()
    for path in UNTOUCHED:
        # deploy.yml may change (its classify step); that it never builds or
        # deploys MC is guarded by tests/test_release_classifier.py.
        assert hashlib.sha256((REPO / path).read_bytes()).hexdigest() == doc["digests"][path], path
    # The scoped deploy: bounded behaviour, not blanket equality (Codex's P1-a re-check). Without P1-a's guarded
    # blocks it is the baseline's byte for byte; the blocks themselves are checked by behaviour below.
    script = (REPO / "scripts/operations/deploy_scoped_release.sh").read_text()
    assert hashlib.sha256(_without_p1a_blocks(script).encode()).hexdigest() == doc["deploy_scoped_release_base_sha256"]


def _deploy_block(start, end="\nfi\n"):
    script = (REPO / "scripts/operations/deploy_scoped_release.sh").read_text()
    i = script.index(start)
    return script[i:script.index(end, i) + len(end)]


def _run_block(block, *, services, layer, active, image="portal:tag", prelude=""):
    """One deploy-script block under bash with stand-ins that record every docker/compose call."""
    lines = ['set -euo pipefail', f'SERVICES=({" ".join(services)})', f'RUNTIME_LAYER="{layer}"',
             'COMPOSE=(compose)', 'calls=()', 'compose() { calls+=("compose $*"); }',
             'docker() { calls+=("docker $*"); if [[ "$1 $2" == "container inspect" ]]; then '
             + ('return 0' if active else 'return 1') + '; fi; if [[ "$1" == inspect ]]; then echo "' + image
             + '"; fi; }',
             'expected_image() { echo "portal:tag"; }', 'wait_for_container_health() { calls+=("health $*"); }',
             prelude, block, 'printf "%s\\n" "${calls[@]}"', 'echo "RECREATED=${WITNESS_RECREATED:-unset}"']
    if BASH is None:
        pytest.skip(REASON)
    return subprocess.run([BASH, "-c", "\n".join(lines)], capture_output=True, text=True, timeout=5)


def test_the_scoped_deploy_refreshes_an_active_witness_and_never_starts_an_inactive_one(tmp_path):
    block = _deploy_block("WITNESS_RECREATED=0")
    layer = tmp_path / "docker-compose.runtime.prod.yml"
    layer.write_text("services: {}\n")
    up = "compose --profile runtime-witness up -d --no-deps runtime-witness"
    active = _run_block(block, services=["portal"], layer=layer, active=True)
    assert active.returncode == 0 and up in active.stdout and "RECREATED=1" in active.stdout
    for services, path, live in ((["portal"], layer, False),                  # inactive: never started
                                 (["portal"], tmp_path / "absent.yml", True),  # no layer: nothing
                                 (["curator"], layer, True)):                  # not a portal release
        out = _run_block(block, services=services, layer=path, active=live)
        assert out.returncode == 0 and up not in out.stdout and "RECREATED=0" in out.stdout, (services, path, live)


def test_a_refreshed_witness_is_checked_for_the_portals_image_and_its_health(tmp_path):
    check = _deploy_block('if [[ "$WITNESS_RECREATED" == "1" ]]; then')
    good = _run_block(check, services=["portal"], layer=tmp_path / "l", active=True, prelude="WITNESS_RECREATED=1")
    assert good.returncode == 0 and "health minimoi-runtime-witness 24" in good.stdout
    bad = _run_block(check, services=["portal"], layer=tmp_path / "l", active=True, image="portal:old",
                     prelude="WITNESS_RECREATED=1")
    assert bad.returncode == 1 and "health" not in bad.stdout                      # a stale image stops the release
    none = _run_block(check, services=["portal"], layer=tmp_path / "l", active=True, prelude="WITNESS_RECREATED=0")
    assert none.returncode == 0 and "docker" not in none.stdout


def test_the_scoped_deploy_adds_the_layer_only_when_it_is_on_the_host(tmp_path):
    block = _deploy_block("RUNTIME_LAYER=/opt/minimoi/docker-compose.runtime.prod.yml")
    layer = tmp_path / "docker-compose.runtime.prod.yml"
    block = block.replace("/opt/minimoi/docker-compose.runtime.prod.yml", str(layer))
    run = 'set -euo pipefail\nCOMPOSE=(docker-compose -f prod.yml)\n' + block + '\nprintf "%s\\n" "${COMPOSE[@]}"'
    assert subprocess.run(["bash", "-c", run], capture_output=True, text=True).stdout.split() == \
        ["docker-compose", "-f", "prod.yml"]                                          # absent: today's commands
    layer.write_text("services: {}\n")
    assert subprocess.run(["bash", "-c", run], capture_output=True, text=True).stdout.split()[-2:] == \
        ["-f", str(layer)]


# ── focus.sh ──────────────────────────────────────────────────────────────────

def _focus(shell, env, *args):
    return subprocess.run([shell, str(SCRIPTS / "focus.sh"), *args], env=env, capture_output=True, text=True)


def test_focus_mc_stops_the_rest_and_persists_the_set(tmp_path, shell):
    env, fake, _ = _staging_world(tmp_path, bots_on=True, tokens=True)
    root = Path(env["STAGING_ROOT"])
    result = _focus(shell, env, "mc")
    assert result.returncode == 0, result.stderr
    assert (root / "state" / "focus").read_text().strip() == "mc"
    stopped = (root / "state" / "focus.stopped").read_text().split()
    assert stopped == ["cos-agent-a", "curator", "german", "portuguese", "cos-scheduler", "system-bot", "cos-bot"]
    log = (fake / "compose.log").read_text()
    assert "--profile bots stop cos-agent-a curator german portuguese cos-scheduler system-bot cos-bot" in log
    assert " rm" not in log and "down -v" not in log and "--volumes" not in log


def test_focus_mc_plus_cos_keeps_cos_agent_a_and_its_scheduler(tmp_path, shell):
    env, fake, _ = _staging_world(tmp_path)
    assert _focus(shell, env, "mc+cos").returncode == 0
    stopped = (Path(env["STAGING_ROOT"]) / "state" / "focus.stopped").read_text().split()
    assert stopped == ["curator", "german", "portuguese", "system-bot", "cos-bot"]


def test_up_respects_the_focus_set_and_never_starts_portal_dependencies(tmp_path, shell):
    env, fake, _ = _staging_world(tmp_path)
    assert _focus(shell, env, "mc").returncode == 0
    (fake / "compose.log").write_text("")
    result = _up(shell, env)
    assert result.returncode == 0, result.stderr
    log = (fake / "compose.log").read_text()
    assert "up -d --no-build --no-deps postgres model-gateway portal" in log
    assert "up -d --no-build --remove-orphans" not in log
    refused = _up(shell, env, "curator")
    assert refused.returncode != 0 and "kept stopped by focus 'mc'" in refused.stderr


def test_focus_all_clears_the_set_and_brings_everything_back(tmp_path, shell):
    env, fake, _ = _staging_world(tmp_path)
    root = Path(env["STAGING_ROOT"])
    assert _focus(shell, env, "mc").returncode == 0
    (fake / "compose.log").write_text("")
    result = _focus(shell, env, "all")
    assert result.returncode == 0, result.stderr
    assert not (root / "state" / "focus").exists() and not (root / "state" / "focus.stopped").exists()
    assert "up -d --no-build --remove-orphans" in (fake / "compose.log").read_text()


def test_focus_refuses_unknown_sets_and_never_touches_mc(tmp_path, shell):
    env, fake, _ = _staging_world(tmp_path)
    assert _focus(shell, env, "everything").returncode != 0
    text = (SCRIPTS / "focus.sh").read_text()
    assert "minimoi-staging-mc" not in text and "docker-compose.mc.yml" not in text


def test_verify_reports_focus_stopped_services_as_off_not_failures():
    text = (SCRIPTS / "verify.sh").read_text()
    assert 'pass "$name off (focus: $FOCUS)"' in text
    assert "docker exec minimoi-portal python" in text          # the health probe no longer needs cos-scheduler
    assert 'pass "$port off (focus: $FOCUS)"' in text
    assert "runs although focus" in text


# ── mc.sh ─────────────────────────────────────────────────────────────────────

FAKE_DOCKER_MC = FAKE_DOCKER.replace(
    'compose) echo "$*" >> "$FAKE/compose.log"; exit 0 ;;',
    'compose) echo "$*" >> "$FAKE/compose.log"; exit 0 ;;\n  build) echo "$*" >> "$FAKE/build.log"; exit 0 ;;')


def _mc_world(tmp_path, *, enabled=True, mc_env=None, dot_env_extra=""):
    env, fake, release = _staging_world(tmp_path)
    _write_exe(Path(env["PATH"].split(":")[0]) / "docker", FAKE_DOCKER_MC)
    root = Path(env["STAGING_ROOT"])
    (release / "docker-compose.mc.yml").write_text("services: {}\n")
    # An explicit identity: CI runners have no global git user (#250 CI).
    _git(release, "add", "-A")
    _git(release, "commit", "-qm", "mc")
    sha = subprocess.run(["git", "-C", str(release), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    (root / "RELEASE").write_text(f"sha={sha}\ntag=abc1234\n")
    with (root / ".env").open("a") as f:
        f.write("MINIMOI_MODEL_GATEWAY_KEY='cos-master-key'\nCOS_AGENT_A_GATEWAY_TOKEN='cos-token'\n" + dot_env_extra)
    if enabled:
        (root / "state" / "mc.enabled").touch()
    if mc_env is not None:
        (root / "mc.env").write_text(mc_env)
        (root / "mc.env").chmod(0o600)
    return env, fake, root


def _mc(shell, env, *args):
    return subprocess.run([shell, str(SCRIPTS / "mc.sh"), *args], env={**env, "MC_WAIT_S": "5"},
                          capture_output=True, text=True)


def test_mc_up_uses_its_own_project_and_only_mc_env(tmp_path, shell):
    env, fake, root = _mc_world(tmp_path, mc_env="MC_OPENCLAW_GATEWAY_TOKEN=mc-token\nMC_RELAY_TOKEN=relay-token\n")
    result = _mc(shell, env, "up")
    assert result.returncode == 0, result.stderr
    line = (fake / "compose.log").read_text().strip()
    assert line.startswith("compose -p minimoi-staging-mc ")
    assert f"--env-file {root}/mc.env" in line and f"--env-file {root}/.env" not in line
    assert line.endswith("docker-compose.mc.yml up -d --no-build")
    for secret in ("mc-token", "cos-master-key", "cos-token"):
        assert secret not in result.stdout + result.stderr


def test_mc_up_needs_enablement_and_its_own_token(tmp_path, shell):
    env, fake, _ = _mc_world(tmp_path, enabled=False, mc_env="MC_OPENCLAW_GATEWAY_TOKEN=mc-token\n")
    result = _mc(shell, env, "up")
    assert result.returncode != 0 and "not enabled" in result.stderr
    env, fake, _ = _mc_world(tmp_path / "b", mc_env="")
    result = _mc(shell, env, "up")
    assert result.returncode != 0 and "MC_OPENCLAW_GATEWAY_TOKEN is missing" in result.stderr
    assert not (fake / "compose.log").exists()


@pytest.mark.parametrize("mc_env,needle", [
    ("MC_OPENCLAW_GATEWAY_TOKEN=cos-token\n", "MC_OPENCLAW_GATEWAY_TOKEN equals one of CoS's"),
    ("MC_OPENCLAW_GATEWAY_TOKEN=mc-token\nMC_MODEL_GATEWAY_KEY=cos-master-key\n", "MC_MODEL_GATEWAY_KEY equals one of CoS's"),
])
def test_mc_up_refuses_cos_credentials_without_printing_them(tmp_path, shell, mc_env, needle):
    env, fake, _ = _mc_world(tmp_path, mc_env=mc_env)
    result = _mc(shell, env, "up")
    assert result.returncode != 0 and needle in result.stderr
    assert "cos-master-key" not in result.stderr and "cos-token" not in result.stderr.replace("CoS's", "")
    assert not (fake / "compose.log").exists()


def test_mc_up_refuses_an_mc_secret_in_the_shared_env(tmp_path, shell):
    env, fake, _ = _mc_world(tmp_path, mc_env="MC_OPENCLAW_GATEWAY_TOKEN=mc-token\n",
                             dot_env_extra="MC_MODEL_GATEWAY_KEY='x'\n")
    result = _mc(shell, env, "up")
    assert result.returncode != 0 and "an MC secret name is in .env" in result.stderr


def test_mc_token_writes_mc_env_600_and_prints_nothing(tmp_path, shell):
    env, fake, root = _mc_world(tmp_path)
    result = _mc(shell, env, "token")
    assert result.returncode == 0, result.stderr
    content = (root / "mc.env").read_text()
    values = dict(line.split("=", 1) for line in content.splitlines())
    assert set(values) == {"MC_OPENCLAW_GATEWAY_TOKEN", "MC_RELAY_TOKEN"}
    assert values["MC_OPENCLAW_GATEWAY_TOKEN"] != values["MC_RELAY_TOKEN"]
    for token in values.values():
        assert len(token) == 64 and token not in result.stdout + result.stderr
    assert oct((root / "mc.env").stat().st_mode & 0o777) == "0o600"
    assert _mc(shell, env, "token").returncode == 0
    assert (root / "mc.env").read_text() == content          # never replaced


def test_mc_build_bakes_the_release_and_never_removes_volumes(tmp_path, shell):
    env, fake, root = _mc_world(tmp_path)
    result = _mc(shell, env, "build")
    assert result.returncode == 0, result.stderr
    build = (fake / "build.log").read_text()
    assert "-t minimoi-staging/mc-agent:abc1234" in build and "MINIMOI_RELEASE_SHA=" in build
    assert "docker/Dockerfile.mc-agent" in build
    text = (SCRIPTS / "mc.sh").read_text()
    assert "never removed by a script" in text
    assert "minimoi-staging\" " not in text   # never addresses the main project


# ── verify.sh: the isolated bridge check (a false FAIL on the first rollout) ──

FAKE_DOCKER_NET = """#!/bin/sh
# docker network inspect answers as Docker 29.5.2 does for an isolated bridge.
case "$*" in
  *"network inspect -f {{range .IPAM.Config}}"*) printf '%s\\n' "$FAKE_GATEWAY_LINE"; exit 0 ;;
  *"network inspect -f {{.Id}}"*) echo 3bc2e61a2209f00dfeedfacecafe0123456789abcdef0123456789abcdef01; exit 0 ;;
  *"com.docker.network.bridge.name"*) echo "<no value>"; exit 0 ;;
esac
exit 0
"""
FAKE_COLIMA = """#!/bin/sh
echo "$*" >> "$FAKE/colima.log"
[ -n "$FAKE_BRIDGE_ADDR" ] && echo "5: br-3bc2e61a2209    inet $FAKE_BRIDGE_ADDR brd 172.25.255.255 scope global br-3bc2e61a2209"
exit 0
"""


@pytest.mark.parametrize("line,expected", [
    ("invalid IP", ""),          # Docker 29.5.2, isolated bridge (the rollout's false FAIL)
    ("<no value>", ""),
    ("", ""),
    ("172.25.0.1", "172.25.0.1"),
])
def test_network_gateways_ignores_docker_renderings_of_no_gateway(tmp_path, shell, line, expected):
    from test_staging_environment import _lib
    bin_dir = tmp_path / "bin"
    _write_exe(bin_dir / "docker", FAKE_DOCKER_NET)
    result = _lib(shell, tmp_path, "network_gateways minimoi-staging-mc-net",
                  {"PATH": f"{bin_dir}:{os.environ['PATH']}", "FAKE_GATEWAY_LINE": line})
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == expected


@pytest.mark.parametrize("addr,expected", [("", ""), ("172.25.0.1/16", "172.25.0.1/16")])
def test_bridge_ipv4_reads_the_bridge_interface_in_the_vm(tmp_path, shell, addr, expected):
    from test_staging_environment import _lib
    bin_dir, fake = tmp_path / "bin", tmp_path / "fake"
    fake.mkdir()
    _write_exe(bin_dir / "docker", FAKE_DOCKER_NET)
    _write_exe(bin_dir / "colima", FAKE_COLIMA)
    result = _lib(shell, tmp_path, "bridge_ipv4 minimoi-staging-mc-net",
                  {"PATH": f"{bin_dir}:{os.environ['PATH']}", "FAKE": str(fake), "FAKE_BRIDGE_ADDR": addr})
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == expected
    assert "ip -4 -o addr show dev br-3bc2e61a2209" in (fake / "colima.log").read_text()


def test_verify_uses_the_normalized_gateway_and_the_bridge_interface():
    text = (SCRIPTS / "verify.sh").read_text()
    assert 'ipamgw=$(network_gateways "$STAGING_MC_NET"' in text
    assert 'bridge_addr=$(bridge_ipv4 "$STAGING_MC_NET"' in text
    assert "{{range .IPAM.Config}}{{.Gateway}}{{end}}" not in text


# ── stage B: the relay and the portal's side ─────────────────────────────────

def test_the_relay_is_one_way_small_and_holds_mcs_token_only():
    relay = _mc_render()["services"]["mc-relay"]
    assert relay["entrypoint"] == ["tini", "-g", "--", "node", "/opt/minimoi/mc-agent/relay.mjs"]
    assert sorted(relay["networks"]) == ["mc-front", "mc-net"]
    assert "ports" not in relay and "env_file" not in relay and "volumes" not in relay
    assert set(relay["environment"]) == {"MC_RELAY_TOKEN", "MC_OPENCLAW_GATEWAY_TOKEN", "MC_RELAY_TARGET"}
    assert relay["environment"]["MC_RELAY_TARGET"] == "http://mc-agent:18789"
    assert relay["read_only"] is True and relay["cap_drop"] == ["ALL"] and relay["oom_score_adj"] == 1000
    assert int(relay["mem_limit"]) == 128 * 1024 * 1024
    assert relay["restart"] == "on-failure:3"
    mc = _mc_render()["services"]["mc-agent"]
    assert list(mc["networks"]) == ["mc-net"]            # MC never on mc-front: it cannot reach the portal
    text = MC_FILE.read_text()
    assert "${MC_RELAY_TOKEN:?" in text


def test_the_portal_holds_only_the_relay_caller_token_and_the_switches_default_off():
    staging = _load(STAGING)
    portal = staging["services"]["portal"]
    env = dict(item.split("=", 1) for item in portal["environment"])
    assert env["MINIMOI_GUILD_MC"] == "${MINIMOI_GUILD_MC:-off}"
    assert env["MINIMOI_GUILD_MC_TURNS"] == "${MINIMOI_GUILD_MC_TURNS:-off}"
    assert env["MC_RUNTIME_URL"] == "http://mc-relay:8790/v1"
    assert env["MC_RUNTIME_TOKEN"] == "${MC_RELAY_TOKEN:-}"
    assert "MC_OPENCLAW_GATEWAY_TOKEN" not in STAGING.read_text()
    assert portal["networks"] == ["default", "iotconnect-edge", "mc-front", "records-net"]   # + Rooms (slice 4)
    assert staging["networks"]["mc-front"]["internal"] is True
    assert "MC_RUNTIME" not in PROD.read_text() and "MINIMOI_GUILD_MC" not in PROD.read_text()


def test_lib_passes_mc_env_for_interpolation_and_the_turn_switch(tmp_path, shell):
    env, fake, release = _staging_world(tmp_path)
    root = Path(env["STAGING_ROOT"])
    (root / "mc.env").write_text("MC_RELAY_TOKEN=r\n")
    (root / "mc.env").chmod(0o600)
    (root / "state" / "mc.mode").write_text("openclaw\n")
    (root / "state" / "mc.turns").write_text("on\n")
    _write_exe(Path(env["PATH"].split(":")[0]) / "docker", FAKE_DOCKER.replace(
        'compose) echo "$*" >> "$FAKE/compose.log"; exit 0 ;;',
        'compose) echo "MC=$MINIMOI_GUILD_MC TURNS=$MINIMOI_GUILD_MC_TURNS $*" >> "$FAKE/compose.log"; exit 0 ;;'))
    assert _up(shell, env).returncode == 0
    line = (fake / "compose.log").read_text().splitlines()[0]
    assert line.startswith("MC=openclaw TURNS=on ")
    assert f"--env-file {root}/mc.env" in line
    (root / "state" / "mc.turns").write_text("maybe\n")
    bad = _up(shell, env)
    assert bad.returncode != 0 and "use on or off" in bad.stderr


# ── Rooms R1: the worker is MC's second relay caller (ROOMS_R1.md §11) ───────

RECORDS_FILE = REPO / "docker-compose.records.yml"


def _records_render():
    return yaml.safe_load(_compose_config(RECORDS_FILE, env_extra={"MINIMOI_IMAGE_TAG": "abc1234",
                                                                    "MINIMOI_ROOT": "/tmp/staging-root"}))


def test_rooms_worker_reaches_only_records_and_the_relay():
    rendered = _records_render()
    assert set(rendered["services"]) == {"records", "rooms-worker", "records-door", "rooms-codex"}     # + the R2 door and Codex's connector
    worker = rendered["services"]["rooms-worker"]
    assert sorted(worker["networks"]) == ["mc-front", "records-net"]       # never mc-net: MC itself is unreachable
    assert rendered["networks"]["mc-front"] == {"name": "minimoi-staging-mc-front", "external": True}
    assert "ports" not in worker and "env_file" not in worker
    assert worker["read_only"] is True and worker["cap_drop"] == ["ALL"]
    assert worker["security_opt"] == ["no-new-privileges:true"]
    env = worker["environment"]
    assert env["MC_RELAY_URL"] == "http://mc-relay:8790" and env["RECORDS_URL"] == "http://minimoi-records:18880"
    assert not any("TOKEN" in k or "KEY" in k for k in env)                  # secrets only as files
    mounts = {m["target"]: m for m in worker["volumes"]}
    assert mounts["/run/secrets/rooms"]["read_only"] is True
    assert mounts["/run/secrets/rooms"]["source"] == "/tmp/staging-root/secrets/rooms-worker"
    assert mounts["/journal"]["source"] == "rooms-journal"
    assert rendered["volumes"]["rooms-journal"] == {"name": "minimoi-staging-rooms-journal", "external": True}
    records = rendered["services"]["records"]
    assert list(records["networks"]) == ["records-net"]                    # Records stays isolated
    assert "portal" not in json.dumps(worker).lower().replace("no portal", "")


def test_the_worker_uses_the_relays_own_caller_prefix():
    adapter = (REPO / "services" / "rooms_worker" / "adapter.py").read_text()
    relay = (REPO / "docker" / "mc-agent" / "relay.mjs").read_text()
    assert '"guild-mc:rooms:"' in adapter and 'startsWith("guild-mc:")' in relay
    assert "rooms-worker" in relay                                          # the second caller is named there


def test_records_sh_provisions_privately_and_never_prints_a_token():
    text = (SCRIPTS / "records.sh").read_text()
    provision = text[text.index("  provision)"):text.index("  down)")]
    assert "umask 077" in provision and 'chmod 700 "$WORKER_SECRETS"' in provision
    assert 'chmod 600 "$WORKER_SECRETS"/*.token' in provision and "unset relay" in provision
    assert "echo \"$relay\"" not in provision and "cat " not in provision
    assert "--volumes" in text and "refusing" in text                     # never removes data
    assert "records_compose up -d --no-build records" in text            # Records alone until provisioned


def test_records_preflight_never_counts_a_failed_probe_as_isolation():
    """Codex final check: no portal-unreachable claim (shared networks by design);
    each forbidden path needs attachment, name and address observations together."""
    text = (SCRIPTS / "records.sh").read_text()
    pre = text[text.index("  preflight)"):text.index("  down)")]
    assert "unreachable" not in pre.replace("not reachable", "")
    assert 'echo exec_failed' in pre and "probe_error:" in pre
    assert pre.count('forbidden "') == 4 and 'nxdomain && ( "$addr" == timeout || "$addr" == no_route )' in pre
    assert "(allowed)\" \"$(probe" in pre                                  # positive controls run first
    assert "minimoi-portal:5001" not in pre and "worker environment names no portal" in pre



# ── Rooms R2: the records-door sidecar and the Mac connector (ROOMS_R2.md §3.1-3.4) ──

def test_the_door_is_the_only_published_port_and_records_stays_sealed():
    rendered = _records_render()
    door = rendered["services"]["records-door"]
    assert door["ports"] == [{"mode": "ingress", "host_ip": "127.0.0.1", "target": 18881, "published": "18881",
                              "protocol": "tcp"}]
    assert sorted(door["networks"]) == ["records-door", "records-net"]
    assert door["entrypoint"] == ["python", "-m", "services.records_door.door"]
    assert "environment" not in door and "env_file" not in door and "volumes" not in door
    assert door["read_only"] is True and door["cap_drop"] == ["ALL"]
    assert rendered["networks"]["records-door"] == {"name": "minimoi-staging-records-door"}
    records = rendered["services"]["records"]
    assert "ports" not in records and list(records["networks"]) == ["records-net"]
    env = records["environment"]
    hosts = env["RECORDS_ALLOWED_HOSTS"] if isinstance(env, dict) else dict(e.split("=", 1) for e in env)["RECORDS_ALLOWED_HOSTS"]
    assert hosts == "minimoi-records:18880,127.0.0.1:18881"
    assert "ports" not in rendered["services"]["rooms-worker"]


def test_connector_script_writes_no_secret_into_its_plist_and_keeps_state_on_uninstall():
    text = (SCRIPTS / "connector.sh").read_text()
    plist = text[text.index("<plist"):text.index("</plist>")]
    assert "token" not in plist.lower() and "TOKEN" not in plist
    assert "RECORDS_URL</key><string>http://127.0.0.1:18881" in plist
    uninstall = text[text.index("  uninstall)"):text.index("  status)")]
    assert "rm -f \"$PLIST\"" in uninstall and "rm -rf" not in uninstall
    preflight = text[text.index("  preflight)"):]
    assert "allow_unproven=True" in preflight            # no-inference checks only


def test_records_sh_starts_the_door_only_once_the_connector_is_provisioned():
    text = (SCRIPTS / "records.sh").read_text()
    assert "connector_ready && grep -q \"records-door:\"" in text
    pre = text[text.index("  preflight)"):text.index("  down)")]
    assert '"HostIp":"127.0.0.1","HostPort":"18881"' in pre and 'curl exit 7 = connection refused' in pre


# ── Rooms R3b review B3-01: key rotation only on a proven stop ───────────────

@pytest.mark.parametrize("case,expect_rotated", [("stopped", True), ("absent", True), ("running", False), ("error", False)])
def test_rotate_session_key_needs_a_successful_docker_answer(tmp_path, case, expect_rotated):
    root = tmp_path / "staging"
    data = root / "data" / "records"
    data.mkdir(parents=True)
    key = data / "session-key.txt"
    key.write_text("old-key\n")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    replies = {"stopped": "echo false", "running": "echo true",
               "absent": "echo 'error: no such object: minimoi-records' >&2; exit 1",
               "error": "echo 'failed to connect to the docker API' >&2; exit 1"}
    (bin_dir / "docker").write_text(f"#!/bin/sh\n{replies[case]}\n")
    (bin_dir / "docker").chmod(0o755)
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "STAGING_ROOT": str(root)}
    out = subprocess.run(["bash", str(SCRIPTS / "records.sh"), "rotate-session-key"], env=env,
                         capture_output=True, text=True)
    rotated = key.read_text() != "old-key\n"
    assert rotated == expect_rotated, (case, out.stdout, out.stderr)
    assert (out.returncode == 0) == expect_rotated
    if case == "error":
        assert "nothing rotated" in out.stderr
