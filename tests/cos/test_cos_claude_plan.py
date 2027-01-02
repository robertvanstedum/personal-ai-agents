"""Chief of Staff on Claude's plan (issue 962): offered only where a host names it, through Claude's own CLI, its tools refused."""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
PLAN = ROOT / "docker/cos-agent-a/plan-access.cjs"
MC = ROOT / "docker/mc-agent-container/model-access.cjs"
CLAUDE = ["anthropic/claude-opus-5-5", "anthropic/claude-sonnet-5-5", "anthropic/claude-haiku-5-5"]
OPENAI = {"COS_RUNTIME_MODEL_ACCESS": "plan", "COS_PLAN_MODEL": "openai/gpt-6-astra", "COS_PLAN_ROUTES": "openai/gpt-6-sol",
          "COS_PLAN_AUTH_PROFILE": "openai:owner"}
ENV = {**OPENAI, "COS_PLAN_ROUTES": ",".join(["openai/gpt-6-sol", *CLAUDE])}
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="needs node")


def _node(*args, **env):
    return subprocess.run(["node", str(PLAN), *map(str, args)], capture_output=True, text=True,
                          env={"PATH": shutil.os.environ["PATH"], "COS_MC_MODEL_ACCESS": str(MC), **env})


def _config(tmp_path, **env):
    target = tmp_path / "openclaw.json"
    shutil.copy(ROOT / "docker/cos-agent-a/openclaw.json", target)
    return _node(target, **env), json.loads(target.read_text())


def test_claude_runs_only_through_its_own_cli_and_the_default_stays(tmp_path):
    run, config = _config(tmp_path, **ENV)
    assert run.returncode == 0, run.stderr
    for agent in [config["agents"]["defaults"], *config["agents"]["entries"].values()]:
        assert agent["model"] == {"primary": "openai/gpt-6-astra", "fallbacks": []}
        assert {ref: agent["models"][ref]["agentRuntime"]["id"] for ref in CLAUDE} == dict.fromkeys(CLAUDE, "claude-cli")
        assert agent["models"]["openai/gpt-6-sol"]["agentRuntime"]["id"] == "openclaw"
    assert "models" not in config and list(config["auth"]["profiles"]) == ["openai:owner"]


@pytest.mark.parametrize("key", ["ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN"])
def test_a_key_beside_the_plan_refuses_the_start(tmp_path, key):
    run, _ = _config(tmp_path, **ENV, **{key: "synthetic"})
    assert run.returncode != 0 and "No Anthropic key" in run.stderr and "synthetic" not in run.stderr
    assert _config(tmp_path, **OPENAI, **{key: "synthetic"})[0].returncode == 0        # without a Claude route, as before


def test_claudes_own_tools_are_refused_with_mcs_list(tmp_path):
    out = tmp_path / "settings.json"
    run = _node("claude-settings", out, **ENV)
    assert run.returncode == 0, run.stderr
    settings = json.loads(out.read_text())
    assert {"B*", "Bash", "Read", "Write", "WebFetch"} <= set(settings["permissions"]["deny"])
    [rule] = settings["hooks"]["PreToolUse"]
    assert rule["matcher"] == "^(?!mcp__openclaw__)" and "exit 2" in rule["hooks"][0]["command"] and " MC " not in json.dumps(rule)
    assert out.stat().st_mode & 0o777 == 0o600


def test_nothing_is_written_without_a_claude_route(tmp_path):
    for env in (OPENAI, {}):
        assert _node("claude-settings", tmp_path / "s.json", **env).returncode == 0 and not (tmp_path / "s.json").exists()


def test_a_missing_block_stops_the_start(tmp_path):
    assert _node("claude-settings", tmp_path / "s.json", **{**ENV, "COS_MC_MODEL_ACCESS": str(tmp_path / "none.cjs")}).returncode != 0
    script = (ROOT / "docker/cos-agent-a/apply-config.sh").read_text()
    assert re.search(r"claude-settings .*\\\n\s+\|\| \{.*exit 1; \}", script)


def test_the_image_carries_mcs_claude_version_and_list_and_the_sign_in_has_its_own_volume():
    image, mc = (ROOT / "docker/Dockerfile.cos-agent-a").read_text(), (ROOT / "docker/mc-agent-container/Dockerfile").read_text()
    pin = re.compile(r"^ARG CLAUDE_CODE_VERSION=(\S+)$", re.M)
    assert pin.findall(image) == pin.findall(mc) and len(pin.findall(image)) == 1
    assert "docker/mc-agent-container/model-access.cjs /opt/minimoi/cos-agent-a/mc-model-access.cjs" in image
    layer = yaml.safe_load((ROOT / "docker-compose.minimoi-1-2-production.yml").read_text())
    assert {"type": "volume", "source": "cos-claude-home", "target": "/home/node/.claude"} in layer["services"]["cos-agent-a"]["volumes"]
    assert layer["volumes"]["cos-claude-home"]["name"] == "minimoi-cos-claude-home"
    mine = yaml.safe_load((ROOT / "docker-compose.mc.prod.yml").read_text())["volumes"]["mc-claude-home"]["name"]
    assert mine != layer["volumes"]["cos-claude-home"]["name"]


def test_production_offers_her_claude_and_gives_her_room_for_its_open_processes():
    """A host without her sign-in falls back to the file in core, so that one stays closed."""
    def hers(path):
        routes = json.loads((ROOT / path).read_text())["routes"]
        return [r["offered"]["cos"] for r in routes if r["route_id"].startswith("plan-anthropic-")]
    assert hers("scripts/operations/production_route_catalogue.json") == ["available"] * 3
    assert len(hers("core/model_routes/catalogue.json")) == 3 and "available" not in hers("core/model_routes/catalogue.json")
    layer = yaml.safe_load((ROOT / "docker-compose.minimoi-1-2-production.yml").read_text())
    assert layer["services"]["cos-agent-a"]["mem_limit"] == "3072m"
