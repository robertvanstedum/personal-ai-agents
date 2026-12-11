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
    assert not (tmp_path / "portal/core/mc_tools/tools.json").exists()   # made on the host from the portal's own image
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
    host.check_overlay_adds_only({"files": []}, "mc-agent", tmp_path / "o.json", ["/mine"], {})
    with pytest.raises(host.Refused, match="changes image"):
        host.check_overlay_adds_only({"files": []}, "mc-agent", tmp_path / "o.json", ["/mine"], {})


def test_the_portal_overlay_may_add_the_pack_setting_and_no_other(monkeypatch, tmp_path):
    base = {"environment": {"A": "1"}, "volumes": []}
    after = {"environment": {"A": "1", **host.PORTAL_ENV}, "volumes": [{"target": "/mine"}]}
    renders = iter([base, after, base, {**after, "environment": {**after["environment"], "B": "2"}}])
    monkeypatch.setattr(host, "render", lambda *a: next(renders))
    host.check_overlay_adds_only({"files": []}, "portal", tmp_path / "o.json", ["/mine"], host.PORTAL_ENV)
    with pytest.raises(host.Refused, match="environment"):
        host.check_overlay_adds_only({"files": []}, "portal", tmp_path / "o.json", ["/mine"], host.PORTAL_ENV)


def test_other_differences_are_named():
    image = {"Cmd": ["serve"], "Entrypoint": None, "User": "app"}
    info = {"Config": {"Cmd": ["serve"], "Entrypoint": None, "User": "app"},
            "HostConfig": {"PortBindings": {"5001/tcp": [{"HostIp": "", "HostPort": "5001"}]}, "CapDrop": ["CAP_ALL"]},
            "NetworkSettings": {"Networks": {"p_default": {}}},
            "Mounts": [{"Type": "volume", "Name": "p_state", "Destination": "/state"}]}
    service = {"ports": [{"target": 5001, "published": "5001", "protocol": "tcp"}], "cap_drop": ["ALL"],
               "x_networks": ["p_default"], "x_volumes": {"/state": "p_state"}}
    assert host.shape_drift(service, info, image) == []
    changed = {**service, "command": ["other"], "ports": [], "x_networks": ["q_default"],
               "x_volumes": {"/state": "q_state"}, "cap_drop": [], "privileged": True}
    assert host.shape_drift(changed, info, image) == ["command", "ports", "networks", "volume:/state", "cap_drop",
                                                      "privileged"]


def test_leaving_the_pack_ignores_only_the_packs_own_mounts_and_setting():
    service, info = running()
    info["Mounts"].append({"Type": "bind", "Source": str(host.PACKS / "light-a/persona"), "Destination": "/pack"})
    info["Config"]["Env"].append("MINIMOI_CARD_PACKS=/p")
    ignore = ({"/pack"}, {"MINIMOI_CARD_PACKS"})
    assert host.drift(service, info, {"BAKED": "x"}, "sha256:one", *ignore) == []
    assert host.drift(service, info, {"BAKED": "x"}, "sha256:one") == ["env:MINIMOI_CARD_PACKS", "mount:/pack"]


def test_only_the_staging_projects_are_touched(monkeypatch, tmp_path):
    (tmp_path / "mc").mkdir()
    (tmp_path / "mc/RELEASE").write_text("x")
    monkeypatch.setattr(host, "ROOT", tmp_path)
    host.require_staging({"project": "minimoi-mc"}, "mc-agent")
    with pytest.raises(host.Refused, match="not the staging host"):
        host.require_staging({"project": "minimoi"}, "portal")


@pytest.fixture
def fake_host(monkeypatch, tmp_path):
    """Two containers whose compose files are all the state there is."""
    packs = tmp_path / "packs"
    packs.mkdir()
    files = {"mc-agent": ["/s/mc.yml"], "portal": ["/s/portal.yml"]}
    log = []
    monkeypatch.setattr(host, "PACKS", packs)
    monkeypatch.setattr(host, "inspect", lambda name: {"State": {"Health": {"Status": "healthy"}}})
    monkeypatch.setattr(host, "running", lambda service: (
        {"Image": "i", "Mounts": []}, {"project": "p", "files": list(files[service]), "env_files": [], "hash": "h"}))
    monkeypatch.setattr(host, "check_render_matches_running", lambda *a: None)
    monkeypatch.setattr(host, "check_overlay_adds_only", lambda *a: None)
    monkeypatch.setattr(host, "differences_from", lambda *a: [])
    monkeypatch.setattr(host, "service_hash", lambda *a: "h")
    monkeypatch.setattr(host, "wait_idle", lambda: None)
    version = lambda: "light-1" if any(str(packs) in f for f in files["mc-agent"]) else "0.1.36"
    monkeypatch.setattr(host, "persona_now", lambda: "# contract persona " + version())
    monkeypatch.setattr(host, "skills_now", lambda: [version()])
    monkeypatch.setattr(host, "portal_serves", lambda m: any(str(packs) in f for f in files["portal"]))
    monkeypatch.setattr(host, "from_image", lambda *a: "cards")

    def recreate(spec, new, service):
        log.append((service, [f for f in new]))
        files[service] = list(new)
    monkeypatch.setattr(host, "recreate", recreate)

    def prepare(payload, pack, *images):
        folder = packs / "light-x"
        (folder / "portal/core/mc_tools").mkdir(parents=True, exist_ok=True)
        (folder / "portal" / host.CARDS_PY).write_text("cards")
        (folder / "base_hashes.json").write_text(json.dumps({host.CARDS_PY: "other"}))
        overlays = {s: folder / f"overlay.{s}.json" for s in files}
        return folder, {"version": "light-1", "skills": ["light-1"]}, overlays, {s: [] for s in files}
    monkeypatch.setattr(host, "prepare", prepare)
    return files, log, recreate


def test_light_then_current_leaves_neither_container_on_the_pack(fake_host, capsys):
    files, log, _ = fake_host
    host.to_pack("", "light", False)
    assert [s for s, _ in log] == ["portal", "mc-agent"] and host.load_state()["persona"].endswith("0.1.36")
    log.clear()
    host.to_current(False, False)
    assert [s for s, _ in log] == ["mc-agent", "portal"]                     # MC stops asking before cards stop
    assert files == {"mc-agent": ["/s/mc.yml"], "portal": ["/s/portal.yml"]} and host.load_state() is None
    host.to_current(False, False)
    assert "already_current" in capsys.readouterr().out


def test_the_record_follows_a_deploy_that_took_one_container_off_the_pack(fake_host):
    files, _, _ = fake_host
    host.to_pack("", "light", False)
    files["mc-agent"] = ["/s/mc-new.yml"]                                    # a staging deploy, without the overlay
    host.to_pack("", "light", False)
    state = host.load_state()
    assert state["mc-agent"]["files"] == ["/s/mc-new.yml"] and state["portal"]["files"] == ["/s/portal.yml"]


def test_a_failed_switch_puts_back_both_containers(fake_host, monkeypatch):
    files, log, recreate = fake_host
    monkeypatch.setattr(host, "skills_now", lambda: ["wrong"])
    with pytest.raises(host.Refused, match="skill list"):
        host.to_pack("", "light", False)
    assert files == {"mc-agent": ["/s/mc.yml"], "portal": ["/s/portal.yml"]}
    assert [s for s, _ in log] == ["portal", "mc-agent", "mc-agent", "portal"]


def test_current_refuses_to_carry_other_changes_unless_forced(fake_host, monkeypatch):
    files, log, _ = fake_host
    host.to_pack("", "light", False)
    monkeypatch.setattr(host, "differences_from", lambda *a: ["env:X"])
    with pytest.raises(host.Refused, match="--force"):
        host.to_current(False, False)
    host.to_current(False, True)
    assert files == {"mc-agent": ["/s/mc.yml"], "portal": ["/s/portal.yml"]}
