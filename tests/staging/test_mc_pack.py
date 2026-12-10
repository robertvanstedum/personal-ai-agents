"""The staging pack switch (scripts/staging/mc_pack.py and its host half), without a host or Docker."""
import base64
import copy
import json
import re

import pytest

from scripts.staging import mc_pack, mc_pack_host as host

TOOLS = (mc_pack.REPO / "core/mc_tools/tools.json").read_text()
CONFIG = (mc_pack.REPO / "docker/mc-agent-container/openclaw.json").read_text()


def request():
    return mc_pack.request_for("light", False)


def test_the_payload_is_the_pack_and_the_portal_files_and_fits_one_ssm_command(tmp_path):
    r = request()
    host.unpack(r["payload"], tmp_path)
    assert (tmp_path / "persona/AGENTS.md").read_bytes() == (mc_pack.PACKS / "light/AGENTS.md").read_bytes()
    assert (tmp_path / "portal/core/mc_tools/cards.py").exists()
    assert (tmp_path / "portal/packs/light/skills/mc-advise-merge/SKILL.md").exists()
    assert not (tmp_path / "portal/packs/light/AGENTS.md").exists()
    assert r["payload"] == request()["payload"]                       # same files, same folder on the host
    import gzip
    assert len(base64.b64encode(gzip.compress(mc_pack.host_script(r).encode()))) < 90_000


def test_the_pack_only_cards_are_the_three_new_skills():
    manifest = json.loads((mc_pack.PACKS / "light/manifest.json").read_text())
    assert sorted(host.pack_cards(manifest)) == ["mc-advise-merge", "mc-confirm-release", "mc-give-status"]


def test_the_config_gets_the_packs_skills_and_nothing_else():
    new = json.loads(host.config_with_skills(CONFIG, ["mc-give-status"]))
    old = json.loads(CONFIG)
    for name in ("mc-chat", "mc-agent"):
        assert new["agents"]["entries"][name]["skills"] == ["mc-give-status"]
        new["agents"]["entries"][name]["skills"] = old["agents"]["entries"][name]["skills"]
    assert new == old


def test_only_the_card_name_changes_in_the_plugins_tool_file():
    old = json.loads(TOOLS)
    card = next(t for t in old["tools"] if t["name"] == "minimoi_open_card")
    card["parameters"]["properties"]["name"] = {"type": "string", "enum": ["mc-building"]}
    new = json.loads(host.tools_with_any_card_name(json.dumps(old)))
    changed = next(t for t in new["tools"] if t["name"] == "minimoi_open_card")
    assert changed["parameters"]["properties"]["name"] == host.CARD_NAME
    assert re.fullmatch(host.CARD_NAME["pattern"], "mc-advise-merge")
    changed["parameters"] = card["parameters"]
    assert new == old


def test_current_is_the_compose_files_without_the_overlay():
    files = ["/opt/minimoi-staging/mc-release/docker-compose.mc.prod.yml", "/opt/minimoi-staging/operators/x/mc.json"]
    assert host.base_files(files + [f"{host.PACKS}/light-abc/overlay.mc.json"]) == files


def running():
    info = {"Image": "sha256:one", "Config": {"Env": ["A=1", "BAKED=x", "D=a$b"]},
            "Mounts": [{"Type": "bind", "Source": "/h/repo", "Destination": "/minimoi/repo"},
                       {"Type": "volume", "Name": "p_state", "Destination": "/state"}]}
    service = {"environment": {"A": "1", "D": "a$$b"},
               "volumes": [{"type": "bind", "source": "/h/repo", "target": "/minimoi/repo"},
                           {"type": "volume", "source": "state", "target": "/state"}]}
    return service, info


def test_a_render_that_matches_the_container_has_no_drift():
    service, info = running()
    assert host.drift(service, info, {"BAKED": "x"}, "sha256:one") == []


def test_drift_names_what_differs_and_never_a_value():
    service, info = running()
    changed = copy.deepcopy(service)
    changed["environment"]["A"] = "SECRET-VALUE"
    changed["volumes"][0]["source"] = "/h/other"
    found = host.drift(changed, info, {"BAKED": "x"}, "sha256:two")
    assert found == ["image", "env:A", "mount-source:/minimoi/repo"]
    assert "SECRET-VALUE" not in " ".join(found)


def test_an_overlay_may_only_add_its_own_mounts(monkeypatch, tmp_path):
    base = {"image": "i", "environment": {}, "volumes": [{"target": "/a"}]}
    renders = iter([base, {**base, "volumes": [{"target": "/a"}, {"target": "/mine"}]},
                    base, {**base, "image": "j", "volumes": [{"target": "/a"}, {"target": "/mine"}]}])
    monkeypatch.setattr(host, "render", lambda *a: next(renders))
    host.check_only_mounts_added({"files": []}, "mc-agent", tmp_path / "o.json", ["/mine"])
    with pytest.raises(host.Refused, match="changes image"):
        host.check_only_mounts_added({"files": []}, "mc-agent", tmp_path / "o.json", ["/mine"])
