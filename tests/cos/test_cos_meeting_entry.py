"""F2 step 5: the cos-meeting agent entry, the cos-bound plugin config, and where the tool credential and binding
store may live. Config checks only; the native probe against a running container is part of the B4 Dev package."""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONFIG = json.loads((ROOT / "docker/cos-agent-a/openclaw.json").read_text())
NATIVE = {"read", "ls", "write", "edit", "apply_patch", "exec", "process", "web_fetch", "browser", "memory_search",
          "memory_get"}


def meeting():
    return CONFIG["agents"]["entries"]["cos-meeting"]


def test_cos_meeting_has_only_bound_tools_and_bounded_search():
    tools = meeting()["tools"]
    assert tools["alsoAllow"] == ["web_search", "cos_actions", "cos_tasks", "cos_vault", "cos_github_issues"]
    assert NATIVE <= set(tools["deny"]) and {"group:fs", "group:runtime", "cos_board", "cos_send_to_mc", "cos_send_telegram",
                                             "gateway"} <= set(tools["deny"])
    assert tools["fs"] == {"workspaceOnly": True} and tools["elevated"] == {"enabled": False}
    assert meeting()["workspace"] != CONFIG["agents"]["entries"]["cos-agent-a"]["workspace"]
    assert meeting()["skills"] == [] and "heartbeat" not in meeting()
    assert {"skill_workshop", "skill_library"} <= set(tools["deny"])          # a meeting only talks: no review, no draft


def test_owner_entry_keeps_native_tools_per_robert_q1():
    owner = CONFIG["agents"]["entries"]["cos-agent-a"]["tools"]["alsoAllow"]
    assert {"write", "edit", "exec", "cos_actions"} <= set(owner)


def test_cos_bound_replaces_cos_actions_and_is_configured_for_both_entries():
    plugins = CONFIG["plugins"]
    assert "cos-actions" not in plugins["allow"] and "cos-actions" not in plugins["entries"]
    cfg = plugins["entries"]["cos-bound"]["config"]
    assert cfg["enabled"] is True and cfg["outputEnabled"] is True and cfg["agents"] == ["cos-agent-a", "cos-meeting"]
    assert cfg["acceptCredentialReadableBy"] == ["cos-agent-a"]          # the recorded Q1 residual, owner entry only
    assert re.fullmatch(r"http://cos-scheduler:\d+/internal/cos/v1", cfg["endpoint"])
    schema = json.loads((ROOT / "docker/cos-agent-a/plugins/cos-bound/openclaw.plugin.json").read_text())
    assert set(cfg) <= set(schema["configSchema"]["properties"])


def _agent_container_mounts():
    """Container paths mounted into any CoS/MC agent service in the compose files."""
    mounts = set()
    for compose in ROOT.glob("docker-compose*.yml"):
        text = compose.read_text()
        for block in re.split(r"\n  (?=[a-z0-9-]+:\n)", text):
            if not re.match(r"(cos-agent|mc-agent|minimoi-mc-agent)", block.strip()):
                continue
            for line in block.splitlines():
                m = re.match(r"\s+- (\S+)$", line)
                if not m or ":" not in m.group(1):
                    continue
                parts = m.group(1).strip("'\"").split(":")
                target = parts[-2] if parts[-1] in ("ro", "rw") else parts[-1]
                if target.startswith("/minimoi") or target.startswith("/home/") or target.startswith("/run/"):
                    mounts.add(target.rstrip("/"))
    return mounts


def test_credential_is_outside_the_meeting_workspace_and_binding_store_outside_agent_mounts():
    token = CONFIG["plugins"]["entries"]["cos-bound"]["config"]["tokenFile"]
    assert not token.startswith(meeting()["workspace"] + "/")
    mounts = _agent_container_mounts()
    assert "/minimoi/data" in mounts                       # the reason the store may not live under data/
    store = "/minimoi-private/cos-bindings/bindings.sqlite3"   # the path B4 provisions for cos-scheduler only
    assert not any(store == m or store.startswith(m + "/") for m in mounts)


def test_every_loaded_plugin_is_installed_by_the_image():
    """Review M1: a plugin the config loads must be copied into the image at that path, root-owned (the agent cannot
    rewrite it), and no plugin is copied that the config does not load."""
    dockerfile = (ROOT / "docker/Dockerfile.cos-agent-a").read_text()
    copied = {path: owner for owner, path in re.findall(
        r"^COPY --chown=(\S+) docker/cos-agent-a/plugins/\S+ (/opt/minimoi/openclaw-plugins/\S+)$", dockerfile, re.M)}
    loaded = set(CONFIG["plugins"]["load"]["paths"])
    assert loaded == set(copied)
    assert copied["/opt/minimoi/openclaw-plugins/cos-bound"] == "root:root"


def test_cos_closed_has_no_tools_at_all():
    closed = CONFIG["agents"]["entries"]["cos-closed"]["tools"]
    assert closed["alsoAllow"] == []
    assert {"web_search", "cos_actions", "cos_tasks", "cos_vault", "cos_github_issues"} | NATIVE <= set(closed["deny"])
    assert "cos-closed" not in CONFIG["plugins"]["entries"]["cos-bound"]["config"]["agents"]


def test_the_v1_actions_route_is_not_registered_when_tools_are_bound(tmp_path):
    from flask import Flask
    from domains.cos.store.api import install
    token = tmp_path / "t"; token.write_text("actions-test-token-0123456789")
    for bound, want in ((True, 404), (False, 401)):
        app = Flask(__name__)
        env = {"COS_STORE_DIR": str(tmp_path / f"s{bound}"), "COS_STORE_ENVIRONMENT": "dev",
               "COS_ACTIONS_TOKEN_FILE": str(token)}
        if bound:
            env["COS_TOOL_BINDINGS_FILE"] = str(tmp_path / "b.sqlite3")
        writer = install(app, environ=env)
        assert writer is not None
        assert app.test_client().get("/internal/cos-actions/v1/items").status_code == want
