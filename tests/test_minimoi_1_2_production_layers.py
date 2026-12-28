"""Production layers for plan failover and the offered Grok API route. No host, no secret values."""
import json
import re
from pathlib import Path as _Path

import yaml

from scripts.operations import minimoi_1_2_prod_setup as setup


def _root():
    from pathlib import Path
    return Path(__file__).resolve().parents[1]


def _compose(name):
    return yaml.safe_load((_root() / name).read_text())


def _text(name):
    return (_root() / name).read_text()


LAYERS = (
    "docker-compose.minimoi-1-2-production.yml",
    "docker-compose.mc-1-2-production.yml",
)


XAI_TIERS = "minimoi-gateway/minimoi-xai-strong,minimoi-gateway/minimoi-xai-mid,minimoi-gateway/minimoi-xai-low"
FAILOVER_TIERS = ["minimoi-gateway/minimoi-openai-strong", "minimoi-gateway/minimoi-openai-mid", "minimoi-gateway/minimoi-openai-low",
                  "minimoi-gateway/minimoi-anthropic-strong", "minimoi-gateway/minimoi-anthropic-mid", "minimoi-gateway/minimoi-anthropic-low"]


def test_cos_runs_on_grok_unless_the_host_says_otherwise_with_the_plan_still_configured_and_claude_as_failover():
    env = _compose(LAYERS[0])["services"]["cos-agent-a"]["environment"]
    assert env["COS_PLAN_MODEL"] == "${MINIMOI_COS_PLAN_MODEL:-openai/gpt-6-astra}"
    assert env["COS_PLAN_ROUTES"] == "${MINIMOI_COS_PLAN_ROUTES:-openai/gpt-6-sol,openai/gpt-6-luna}"
    assert env["COS_RUNTIME_MODEL_ACCESS"] == "plan"
    # MC's twin (#567 wave 2): the deep and light aliases, reached only through cos-conversation's depth_routes.
    assert env["COS_METERED_ROUTES"] == XAI_TIERS + ",minimoi-gateway/minimoi-xai-strong-deep,minimoi-gateway/minimoi-xai-strong-light"
    # `-`, not `:-`: an empty setting on the host is a choice (the plan model), not a missing one.
    assert env["COS_PRIMARY_ROUTE"] == "${MINIMOI_COS_PRIMARY_ROUTE-minimoi-gateway/minimoi-xai-strong}"
    assert "xai" not in env["COS_FAILOVER_ROUTES"]
    assert env["COS_FAILOVER_ROUTES"].split(",") == FAILOVER_TIERS
    # CoS's capped key stays where docker-compose.prod.yml mounts it, the path the code reads by default.
    assert "COS_GATEWAY_KEY_FILE" not in env
    assert "/run/cos-key" in _text("docker-compose.prod.yml")
    assert "fallbacks" not in _text(LAYERS[0])


def test_mc_plan_settings_are_required_and_have_no_compose_default():
    env = _compose(LAYERS[1])["services"]["mc-agent"]["environment"]
    required = {
        "MC_RUNTIME_MODEL_ACCESS": "MINIMOI_MC_RUNTIME_MODEL_ACCESS",
        "MC_PLAN_MODEL": "MINIMOI_MC_PLAN_MODEL",
        "MC_PLAN_ROUTES": "MINIMOI_MC_PLAN_ROUTES",
        "MC_PLAN_AUTH_PROFILE": "MINIMOI_MC_PLAN_AUTH_PROFILE",
        "MC_MODEL_GATEWAY_KEY": "MINIMOI_MC_MODEL_GATEWAY_KEY",
    }
    for key, variable in required.items():
        assert env[key] == f"${{{variable}:?{env[key].split(':?', 1)[1]}"
        assert ":-" not in env[key]
    assert "openai/gpt-6-astra" in env["MC_PLAN_MODEL"]
    # The Grok tiers, then the deep (#586) and light (#593) aliases the production template pairs for mc-conversation.
    # Each revert takes its alias out here, out of MC_RELAY_ROUTES, and out of the template's depth_routes together.
    from core.model_routes import load_catalogue, route_of
    template = load_catalogue(_Path(__file__).resolve().parents[1] / "scripts/operations/production_route_catalogue.json")
    pair = template["roles"]["mc-conversation"]["depth_routes"]
    deep, light = route_of(template, pair["deep"]), route_of(template, pair["light"])
    assert env["MC_METERED_ROUTES"] == XAI_TIERS + f",{deep['provider']}/{deep['model']},{light['provider']}/{light['model']}"
    assert env["MC_PRIMARY_ROUTE"] == "${MINIMOI_MC_PRIMARY_ROUTE-minimoi-gateway/minimoi-xai-strong}"
    assert "xai" not in env["MC_FAILOVER_ROUTES"]
    assert env["MC_FAILOVER_ROUTES"].split(",") == FAILOVER_TIERS


def test_relay_knows_the_plan_targets_and_the_grok_api_route():
    env = _compose(LAYERS[1])["services"]["mc-relay"]["environment"]
    routes = json.loads(env["MC_RELAY_ROUTES"])
    assert routes["plan-openai-strong"] == "openai/gpt-6-astra"
    assert routes["api-openai-strong"] == "minimoi-gateway/minimoi-openai-strong"
    assert routes["api-xai-low"] == "minimoi-gateway/minimoi-xai-low"
    assert all("xai" not in ref for route_id, ref in routes.items() if route_id.startswith("plan-"))
    assert env["MC_RELAY_TOOL_STARTS"] == "/mc-state/mc-tool-starts"
    assert env["MC_RELAY_CHAT_DB"] == "/mc-state/agents/mc-chat/agent/openclaw-agent.sqlite"


def test_layers_create_nothing_and_carry_no_dev_values():
    for name in LAYERS:
        text = _text(name)
        assert "minimoi-staging" not in text
        value = _compose(name)
        for service in value["services"].values():
            for key, item in (service.get("environment") or {}).items():
                assert key != "COS_BACKGROUND_JOBS"
                assert item != "dev" and "minimoi-staging" not in str(item)
        for service in value["services"].values():
            for volume in service.get("volumes") or []:
                # A bind mount never creates its host path. A named volume (type: volume, e.g. mc-observations since
                # 8d81c0bf) has no host path and no bind options.
                if isinstance(volume, dict) and volume.get("type", "bind") == "bind":
                    assert volume["bind"]["create_host_path"] is False
        for service in value["services"].values():
            image = service.get("image")
            if image:
                assert ":?" in str(image) and ":-" not in str(image)
        if name.endswith("mc-1-2-production.yml"):
            assert text.count("immutable reviewed MC image digest required") == 2


def test_the_relay_routes_are_the_production_template_list():
    """The layer's pinned list can't drift from the production catalogue template."""
    from core.model_routes import load_catalogue, relay_routes
    pinned = json.loads(_compose(LAYERS[1])["services"]["mc-relay"]["environment"]["MC_RELAY_ROUTES"])
    assert pinned == relay_routes(load_catalogue(_Path(__file__).resolve().parents[1] / "scripts/operations/production_route_catalogue.json"))


def test_grok_is_nobodys_failover_in_the_catalogue_the_relay_reads():
    from core.model_routes import load_catalogue
    assert not [r["route_id"] for r in load_catalogue()["routes"] if r.get("failover") == "api-xai-low"]


def test_action_notices_are_on_by_a_mode_the_code_knows_and_stay_switchable():
    from minimoi_portal.action_waiting.settings import MODES, Settings
    value = _compose(LAYERS[0])["services"]["portal"]["environment"]["MINIMOI_ACTION_NOTICES"]
    assert value == "${MINIMOI_ACTION_NOTICES:-on}"     # `notices off` writes .env; a fixed value would override it
    assert "on" in MODES and Settings.from_environ({"MINIMOI_ACTION_NOTICES": "on"}).mode == "on"
    assert Settings.from_environ({"MINIMOI_ACTION_NOTICES": "1"}).mode == "off"    # the old value: off, silently


def test_voice_starts_are_admitted_in_production_by_what_the_layer_sets():
    from domains.cos import direct_voice
    from minimoi_portal import guild_mounts
    services = _compose(LAYERS[0])["services"]
    portal = {**services["portal"]["environment"], "MINIMOI_GUILD_VOICE_PRODUCTION": "1", "MINIMOI_MC_VOICE": "1",
              "MINIMOI_GUILD_CHAT": "mc", "MC_RUNTIME_URL": guild_mounts.PRODUCTION_MC_RELAY_URL, "MC_RUNTIME_TOKEN": "x"}
    environ = guild_mounts.production_environ(portal)
    assert environ[guild_mounts.DIRECT_VOICE_ADMITTED] == "1" and environ["MINIMOI_MC_VOICE_DIRECT"] == "1"
    del portal[guild_mounts.DIRECT_VOICE_PRODUCTION_FLAG]
    assert guild_mounts.production_environ(portal)[guild_mounts.DIRECT_VOICE_ADMITTED] == "0"
    cos = dict(services["cos-scheduler"]["environment"], MINIMOI_ROLE="production")
    assert direct_voice.may_start(cos)
    del cos[direct_voice.PRODUCTION_SWITCH]
    assert not direct_voice.may_start(cos)


def test_the_layer_leaves_both_voice_providers_available():
    from core.realtime_voice.capabilities import AGENT_CONVERSATION_MODE, providers_for_mode
    for name in LAYERS:
        for service in _compose(name)["services"].values():
            for key in service.get("environment") or {}:
                assert "VOICE" not in key or "PROVIDER" not in key, key     # nothing narrows or chooses the provider
    assert {c.provider for c in providers_for_mode(AGENT_CONVERSATION_MODE, "en-US")} >= {"openai", "xai"}


def test_the_board_database_password_is_not_a_compose_variable():
    text = _text(LAYERS[0])
    assert "MINIMOI_COS_BOARD_DATABASE_URL" not in text
    board = _compose(LAYERS[0])["services"]["cos-board"]
    assert "DATABASE_URL" not in board["environment"]
    mount = next(v for v in board["volumes"] if v["target"] == "/run/board-secrets")
    assert board["environment"]["DATABASE_URL_FILE"] == f"{mount['target']}/db.url" and mount["read_only"] is True
    # The partnership worker already reads its URL from a file (services/partnership_tasks/worker.py).
    assert "DATABASE_URL" not in _compose(LAYERS[0])["services"]["partnership-worker"]["environment"]
    assert f"{setup.SECRETS}/cos-board" in setup.FOLDERS and f"{setup.SECRETS}/partnership/db.url" in setup.BY_OPERATOR


def test_secret_folders_are_on_the_setup_list():
    folders = []
    for name in LAYERS:
        folders.extend(re.findall(r"MINIMOI_1_2_SECRETS:\?[^}]*\}/([a-z0-9-]+)", _text(name)))
    assert folders
    assert all(f"{setup.SECRETS}/{name}" in setup.FOLDERS for name in folders)


def test_voice_keys_come_by_file_from_a_folder_each_service_already_mounts_read_only():
    from scripts.operations import minimoi_1_2_prod_bind as bind
    services = _compose(LAYERS[0])["services"]
    for service, variable, name, folder in (
            ("portal", "MINIMOI_GATEWAY_KEY_VOICE_SUMMARY_MC_FILE", "voice-summary-mc.key", "portal-partnership"),
            ("cos-scheduler", "MINIMOI_GATEWAY_KEY_VOICE_SUMMARY_COS_FILE", "voice-summary-cos.key", "cos-partnership")):
        spec = services[service]
        assert spec["environment"][variable] == f"/run/secrets/partnership/{name}"
        mount = next(v for v in spec["volumes"] if v["target"] == "/run/secrets/partnership")
        assert mount["source"].endswith(f"/{folder}") and mount["read_only"] is True
        assert mount["bind"]["create_host_path"] is False
        assert f"{setup.SECRETS}/{folder}/{name}" in bind.GATEWAY_KEYS      # the operator writes that file, capped
        assert f"{setup.SECRETS}/{folder}/{name}" in setup.BY_OPERATOR
    assert "MINIMOI_GATEWAY_KEY_VOICE_SUMMARY_MC:" not in _text(LAYERS[0])      # no value through compose


def test_settings_production_removes_anyway_are_not_in_the_layer_and_mc_still_turns_on():
    from minimoi_portal import guild_mounts
    portal = _compose(LAYERS[0])["services"]["portal"]["environment"]
    assert not set(portal) & set(guild_mounts.PRODUCTION_MC_ADMITTED)
    environ = guild_mounts.production_environ({**portal, "MINIMOI_GUILD_CHAT": "mc", "MC_RUNTIME_URL": guild_mounts.PRODUCTION_MC_RELAY_URL,
                                               "MC_RUNTIME_TOKEN": "x"})
    assert environ["MINIMOI_GUILD_MC"] == "openclaw" and environ["MINIMOI_GUILD_MC_TURNS"] == "1" and environ["MINIMOI_GUILD_MC_STREAM"] == "1"


def test_the_owner_subject_has_no_default_and_its_one_form_is_owner_robert():
    from scripts.operations import minimoi_1_2_prod_bind as bind
    tasks = _compose(LAYERS[0])["services"]["partnership-tasks"]["environment"]
    assert tasks["PARTNERSHIP_OWNER_SUBJECT"].startswith("${MINIMOI_PARTNERSHIP_OWNER_SUBJECT:?")
    assert "owner:robert" in _text(LAYERS[0]) and f"owner:{bind.OWNER}" == "owner:robert"


HELPER_SERVICES = {"helper-apprentice": "apprentice", "helper-ea": "ea"}


def test_each_helper_runs_as_its_own_uid_on_a_closed_network_and_mounts_only_its_own_secrets():
    layer = _compose(LAYERS[0])
    assert layer["networks"]["helpers"]["internal"] is True and layer["networks"]["partnership"]["internal"] is True
    uids = set()
    for name, seat in HELPER_SERVICES.items():
        service = layer["services"][name]
        uid, gid = setup.HELPERS[seat]
        assert service["user"] == f"{uid}:{gid}" and uid != 0 and gid != 0
        uids.add(uid)
        assert service["read_only"] is True and service["cap_drop"] == ["ALL"] and service["security_opt"] == ["no-new-privileges:true"]
        assert service["profiles"] == ["minimoi-helpers"] and sorted(service["networks"]) == ["helpers", "partnership"]
        assert service["environment"]["PARTNERSHIP_ENVIRONMENT"] == "prod" and "HELPER_MODEL" in service["environment"]
        secrets = [v for v in service["volumes"] if "SECRETS" in v["source"]]
        assert [v["source"].rsplit("/", 1)[1] for v in secrets] == [f"helper-{seat}"] and secrets[0]["read_only"] is True
        writable = [v["target"] for v in service["volumes"] if not v.get("read_only")]
        assert writable == ["/state"]
    assert len(uids) == 2
    assert "/repo" not in [v["target"] for v in layer["services"]["helper-ea"]["volumes"]]


def test_the_helpers_join_a_release_only_after_the_marker_robert_approval_writes():
    from scripts.operations import minimoi_1_2_prod_bind as bind
    assert bind.HELPERS_ON == f"{setup.STATE}/helpers.on"
    for name in ("scripts/deploy.sh", "scripts/operations/deploy_scoped_release.sh"):
        text = _text(name)
        assert "[[ ! -f /opt/minimoi/state/1-2/helpers.on ]] || COMPOSE+=(--profile minimoi-helpers)" in text
    assert "helper-apprentice helper-ea" in _text("scripts/operations/deploy_scoped_release.sh")


def test_usage_folders_are_made_by_setup_and_each_writer_gets_only_its_own():
    layer = _compose(LAYERS[0])["services"]
    assert setup.SHARED_FOLDERS[setup.USAGE][1] == 65534      # the gateway's own uid
    for writer in setup.USAGE_WRITERS:
        assert f"{setup.USAGE}/{writer}" in setup.FOLDERS
    for name, writer in (("cos-bot", "cos-bot"), ("cos-scheduler", "cos-scheduler"), ("portal", "portal")):
        rows = [v for v in layer[name]["volumes"] if "/usage" in v["source"]]
        assert {v["source"].split("STATE:?}/")[1]: bool(v.get("read_only")) for v in rows} == {"usage": True, f"usage/{writer}": False}
    assert layer["cos-bot"]["environment"]["MINIMOI_USAGE_WRITER"] == "cos-bot"
    assert layer["cos-scheduler"]["environment"]["MINIMOI_USAGE_WRITER"] == "cos-scheduler"
    assert "MINIMOI_USAGE_WRITER" not in layer["portal"]["environment"]


def test_the_systems_light_stays_honest_where_there_is_no_operations_agent():
    """The Operations agent runs on the Mac under launchd. Production has no address to give the portal."""
    assert "GUILD_OPERATIONS_STATUS_URL" not in _compose(LAYERS[0])["services"]["portal"]["environment"]


def test_the_scheduler_image_holds_what_the_helpers_run():
    text = _text("docker/Dockerfile.cos-scheduler")
    assert "COPY services/helper_seats/" in text and "COPY config/partnership/charters/" in text


def test_mc_nightly_refresh_is_scheduled_by_the_refresh_script():
    text = _text("scripts/operations/deploy_mc_container_ec2.sh")
    assert 'bash "$REPO_REFRESH" install-cron' in text
    assert "scripts/mc_repo_refresh.sh refresh nightly >>" in _text("scripts/operations/mc_repo_refresh.sh")
    assert 'install -d -m 0711 -o root -g root "$MC_DIR"' in text and 'install -d -m 0700 -o root -g root "$MC_DIR"' not in text


def _mounts(layers, service, environ):
    """A service's mounts, {target: source}, as compose merges the layers: a later layer replaces a mount by its target."""
    out = {}
    for layer in layers:
        for mount in (layer["services"].get(service) or {}).get("volumes", []):
            source = re.sub(r"\$\{([A-Z0-9_]+)(?::?[-?][^}]*)?\}", lambda m: environ[m[1]], mount["source"])
            out[mount["target"]] = source
    return out


def test_with_the_action_log_the_worker_shares_no_folder_with_the_task_service():
    host = {"MINIMOI_1_2_STATE": "/h/state", "MINIMOI_1_2_SECRETS": "/h/secrets", "MINIMOI_ACTION_LOG_STATE": "/h/action-log",
            "MINIMOI_PARTNERSHIP_WORKER_STATE": "/h/worker-data", "MINIMOI_PARTNERSHIP_WORKER_SECRETS": "/h/worker-secrets"}
    base, layer = _compose(LAYERS[0]), _compose("docker-compose.action-log.yml")
    service, worker = (_mounts([base, layer], s, host) for s in ("partnership-tasks", "partnership-worker"))
    assert service == {"/data": "/h/state/partnership", "/run/secrets/partnership": "/h/secrets/partnership",
                       "/action-log": "/h/action-log"}
    assert worker == {"/data": "/h/worker-data", "/run/secrets/partnership": "/h/worker-secrets"}
    # Nothing else in either file reaches the Action Log's folder, and the layer names no other service.
    assert set(layer["services"]) == {"partnership-tasks", "partnership-worker"}
    assert all(m["bind"]["create_host_path"] is False for s in layer["services"].values() for m in s["volumes"])
    # The files the worker reads are the ones its own folder must hold; the spec's steps copy exactly these.
    read = {v.rsplit("/", 1)[1] for v in base["services"]["partnership-worker"]["environment"].values()
            if str(v).startswith("/run/secrets/partnership/")}
    assert read == {"drainer.token", "runner-seats.json", "db.url", "notices.token"}
    steps = _text("specs/action-log.md")
    assert all(name in steps for name in read)


def test_without_the_action_log_layer_the_production_layer_is_as_it_was():
    host = {"MINIMOI_1_2_STATE": "/h/state", "MINIMOI_1_2_SECRETS": "/h/secrets"}
    base = _compose(LAYERS[0])
    shared = {"/data": "/h/state/partnership", "/run/secrets/partnership": "/h/secrets/partnership"}
    assert _mounts([base], "partnership-tasks", host) == _mounts([base], "partnership-worker", host) == shared
    assert "ACTION_LOG" not in _text(LAYERS[0]) and "ACTION_LOG" not in _text("docker-compose.prod.yml")
