"""Chief of Staff proposes skills and never changes one herself, and nothing starts a model turn on a schedule
(specs/mm13-path2.md section 21; issue 981). The start script runs as it is, with only its image folder moved. What OpenClaw does to
the file is a stand-in written from its source at v2026.12.16, so these tests prove our steps, not OpenClaw."""
import copy
import json
import os
import re
import shutil
import sqlite3
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
IMAGE = ROOT / "docker/cos-agent-a"
PINNED = json.loads((IMAGE / "openclaw.json").read_text())
MC_ACCESS = ROOT / "docker/mc-agent-container/model-access.cjs"
MC_PLUGIN = ROOT / "services/mc_operations/plugins/minimoi-tools/index.mjs"
ENTRY = {"enabled": True, "config": {"autonomous": {"mode": "propose", "channelNotices": False}}}
ENGINE = {"enabled": "auto", "executor": "quickjs"}
MARKS = {"skillWorkshopPlugin": True, "skillLibraryToolSplit": True}
PLAN = {"COS_RUNTIME_MODEL_ACCESS": "plan", "COS_PLAN_MODEL": "openai/gpt-6-astra", "COS_PLAN_ROUTES": "openai/gpt-6-sol",
        "COS_PLAN_AUTH_PROFILE": "openai:owner"}
METERED = {"COS_METERED_ROUTES": "minimoi-gateway/minimoi-xai-strong", "COS_GATEWAY_KEY_CAPPED": "1"}
MODES = {"gateway": {}, "metered": METERED, "plan": PLAN, "plan-metered": {**PLAN, **METERED, "COS_PRIMARY_ROUTE": METERED["COS_METERED_ROUTES"]}}
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="needs node")


def gateway_starts(config):
    """What the gateway makes of the file when it starts: materializeSkillWorkshopPlugin and materializeSkillLibraryToolSplit."""
    c = copy.deepcopy(config)
    marks = c.setdefault("meta", {}).setdefault("migrations", {})
    if marks.get("skillWorkshopPlugin") is not True:
        c["plugins"]["entries"].pop("skill-workshop", None)
        c["plugins"]["deny"] = [p for p in c["plugins"].get("deny", []) if p != "skill-workshop"]
        if "skill-workshop" not in c["plugins"]["allow"]:
            c["plugins"]["allow"].append("skill-workshop")
        marks["skillWorkshopPlugin"] = True
    if marks.get("skillLibraryToolSplit") is not True:
        for agent in c["agents"]["entries"].values():
            for names in (agent["tools"].get("alsoAllow", []), agent["tools"].get("deny", [])):
                if "skill_workshop" in names and "skill_library" not in names:
                    names.append("skill_library")
        marks["skillLibraryToolSplit"] = True
    return c


@pytest.fixture
def start(tmp_path):
    image = tmp_path / "image"
    image.mkdir()
    for name in ("openclaw.json", "plan-access.cjs", "AGENTS.md"):
        shutil.copy(IMAGE / name, image)
    script = tmp_path / "apply-config.sh"
    script.write_text((IMAGE / "apply-config.sh").read_text().replace("/opt/minimoi/cos-agent-a/", f"{image}/"))
    state = tmp_path / "state"
    state.mkdir()
    marker = tmp_path / "gateway-started"

    def run(**env):
        marker.unlink(missing_ok=True)
        r = subprocess.run(["sh", str(script), "touch", str(marker)], capture_output=True, text=True, timeout=30, env={
            "PATH": os.environ["PATH"], "OPENCLAW_CONFIG_PATH": str(state / "openclaw.json"),
            "MINIMOI_MODEL_GATEWAY_KEY": "sk-synthetic-master-0000000000", "COS_GATEWAY_KEY_FILE": str(tmp_path / "no-key"), **env})
        assert marker.exists() is (r.returncode == 0)          # refused means the gateway never ran
        return r
    run.image, run.live, run.db = image / "openclaw.json", state / "openclaw.json", state / "state/openclaw.sqlite"
    return run


def jobs(path, *rows):
    path.parent.mkdir(exist_ok=True)
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE cron_jobs(name TEXT NOT NULL, enabled INTEGER NOT NULL)")
        db.executemany("INSERT INTO cron_jobs VALUES (?, ?)", rows)
    db.close()


# ── The image's file ──

def test_the_image_s_file_has_none_of_the_five_errors_openclaw_named():
    assert "skills" not in PINNED and PINNED["agents"]["ownership"] == "explicit"
    assert not any("heartbeat" in agent for agent in [PINNED["agents"]["defaults"], *PINNED["agents"]["entries"].values()])


def test_the_mode_and_its_marks_are_in_the_image_and_the_gateway_leaves_the_file_as_it_is():
    assert PINNED["plugins"]["entries"]["skill-workshop"] == ENTRY and "skill-workshop" in PINNED["plugins"]["allow"]
    assert PINNED["meta"] == {"migrations": MARKS}
    assert gateway_starts(PINNED) == PINNED


def test_without_its_marks_the_same_file_would_learn_on_its_own_and_hand_out_a_publishing_tool():
    """Why the marks ship: the fault itself, from OpenClaw's source."""
    c = copy.deepcopy(PINNED)
    del c["meta"]
    c["agents"]["entries"]["cos-agent-a"]["tools"]["deny"].remove("skill_library")
    c["plugins"]["deny"] = ["skill-workshop"]
    got = gateway_starts(c)
    assert "skill-workshop" not in got["plugins"]["entries"] and got["plugins"]["deny"] == []       # no mode is "auto"
    assert "skill_library" in got["agents"]["entries"]["cos-agent-a"]["tools"]["alsoAllow"]


def test_only_the_conversation_agent_can_be_reviewed():
    """OpenClaw reviews a conversation only where the agent has the tool. Meetings only talk (section 3)."""
    entries = PINNED["agents"]["entries"]
    assert [name for name, a in entries.items() if "skill_workshop" in a["tools"]["alsoAllow"]] == ["cos-agent-a"]
    for name, agent in entries.items():
        assert "skill_library" in agent["tools"]["deny"] and "skill_library" not in agent["tools"]["alsoAllow"]
        assert ("skill_workshop" in agent["tools"]["deny"]) is (name != "cos-agent-a")


# ── The twins ──

def test_both_partners_have_the_same_mode_word_and_the_same_actions():
    js = "console.log(JSON.stringify(process.argv.slice(1).map(f=>require(f).WORKSHOP_MODE)))"
    words = json.loads(subprocess.run(["node", "-e", js, str(IMAGE / "plan-access.cjs"), str(MC_ACCESS)], capture_output=True, text=True, check=True).stdout)
    mc = json.loads((ROOT / "docker/mc-agent-container/openclaw.json").read_text())
    assert words == ["propose", "propose"]
    assert mc["plugins"]["entries"]["skill-workshop"] == PINNED["plugins"]["entries"]["skill-workshop"]
    actions = [re.findall(r"const WORKSHOP_ACTIONS = .*", p.read_text()) for p in (IMAGE / "plugins/cos-bound/index.mjs", MC_PLUGIN)]
    assert actions[0] == actions[1] == ["const WORKSHOP_ACTIONS = new Set(['list', 'view', 'draft']);"]
    gates = [re.search(r"export function workshopGate\(.*?\n}\n", p.read_text(), re.S)[0] for p in (IMAGE / "plugins/cos-bound/index.mjs", MC_PLUGIN)]
    assert gates[0] == gates[1] and "skill_folder_write" in gates[0]          # the same rules in the same words


def test_both_partners_run_code_mode_on_the_same_engine_and_check_it_in_the_same_words():
    """An object without `enabled` would switch code mode off (OpenClaw's docs/tools/code-mode/configuration.md)."""
    mc = json.loads((ROOT / "docker/mc-agent-container/openclaw.json").read_text())
    assert PINNED["tools"]["codeMode"] == mc["tools"]["codeMode"] == ENGINE
    assert not any("codeMode" in a["tools"] for a in PINNED["agents"]["entries"].values())
    checks = [re.search(r"const CODE_ENGINE = .*?\nfunction codeEngine\(.*?\n}\n", p.read_text(), re.S)[0] for p in (IMAGE / "plan-access.cjs", MC_ACCESS)]
    assert checks[0] == checks[1] and "const CODE_ENGINE = 'quickjs';" in checks[0]


# ── The start ──

def old_9_6():
    c = copy.deepcopy(PINNED)
    c["meta"] = {"lastTouchedVersion": "2026.9.6"}
    c["plugins"]["allow"].remove("skill-workshop")
    del c["plugins"]["entries"]["skill-workshop"], c["agents"]["ownership"]
    c["skills"] = {"workshop": {"autonomous": {"mode": "off"}}}
    for agent in c["agents"]["entries"].values():
        agent["heartbeat"] = {"every": "0m"}
    return c


def running_now():
    c = copy.deepcopy(PINNED)
    del c["tools"]["codeMode"]
    c["meta"]["lastTouchedVersion"] = "2026.12.16"
    c["plugins"]["entries"]["skill-workshop"] = {"config": {"autonomous": {"mode": "off"}}}
    return c


def set_to_auto():
    c = running_now()
    c["tools"]["codeMode"] = {"enabled": True, "executor": "node"}
    c["plugins"]["entries"]["skill-workshop"] = {"config": {"autonomous": {"mode": "auto"}}}
    return c


@pytest.mark.parametrize("env", MODES.values(), ids=MODES)
@pytest.mark.parametrize("live", [None, old_9_6, running_now, set_to_auto], ids=["fresh", "old-9.6", "running-now", "set-to-auto"])
def test_every_starting_state_proposes_in_every_model_mode_twice(start, live, env):
    if live:
        start.live.write_text(json.dumps(live()))
    for _ in range(2):
        r = start(**env)
        assert r.returncode == 0, r.stderr
        assert "cos-agent-a: Skill Workshop: mode propose; no heartbeat, no scheduled jobs; code mode engine quickjs\n" in r.stderr
        got = json.loads(start.live.read_text())
        assert got["plugins"] == PINNED["plugins"] and got["meta"] == PINNED["meta"] and got["cron"] == {"enabled": False}
        assert {n: a["tools"] for n, a in got["agents"]["entries"].items()} == {n: a["tools"] for n, a in PINNED["agents"]["entries"].items()}
        assert got["agents"]["ownership"] == "explicit" and gateway_starts(got) == got
        assert got["tools"]["codeMode"] == ENGINE              # also where the live file had none, or another one


@pytest.mark.parametrize("env", MODES.values(), ids=MODES)
def test_a_host_s_deny_outlives_the_file_and_nothing_else_does(start, env):
    c = running_now()
    c["plugins"]["deny"] = ["skill-workshop", "another-plugin"]
    c["plugins"]["allow"].append("unknown-plugin")
    start.live.write_text(json.dumps(c))
    for _ in range(2):
        r = start(**env)
        assert r.returncode == 0 and "Skill Workshop: denied on this host (plugins.deny); no drafts" in r.stderr
        got = json.loads(start.live.read_text())
        assert got["plugins"] == {**PINNED["plugins"], "deny": ["skill-workshop"]} and gateway_starts(got) == got
    del got["plugins"]["deny"]                                # lifted by hand: she proposes again
    start.live.write_text(json.dumps(got))
    assert "Skill Workshop: mode propose" in start(**env).stderr


def test_a_live_file_that_cannot_be_read_is_replaced_and_the_log_says_so(start):
    start.live.write_text('{"secret-looking": broken')
    r = start()
    assert r.returncode == 0 and "a Skill Workshop deny in it is lost" in r.stderr and "secret-looking" not in r.stderr
    assert json.loads(start.live.read_text()) == PINNED


def without(path):
    def change(c):
        *parents, last = path
        for key in parents:
            c = c[key]
        del c[last]
    return change


def mode(value):
    return lambda c: c["plugins"]["entries"].update({"skill-workshop": {"config": {"autonomous": {"mode": value}}}})


@pytest.mark.parametrize("change, named", [
    (mode("auto"), "autonomous.mode must be propose"), (mode("off"), "autonomous.mode must be propose"), (mode("Propose"), "autonomous.mode must be propose"),
    (lambda c: c["plugins"]["entries"].update({"skill-workshop": {"enabled": True}}), "autonomous.mode must be propose"),
    (without(["plugins", "entries", "skill-workshop"]), "autonomous.mode must be propose"),
    (without(["meta"]), "meta.migrations.skillWorkshopPlugin is missing"),
    (without(["meta", "migrations", "skillLibraryToolSplit"]), "meta.migrations.skillLibraryToolSplit is missing"),
    (lambda c: (c.pop("meta"), c["plugins"].update(deny=["skill-workshop"])), "skillWorkshopPlugin is missing"),   # a deny it would delete
    (lambda c: c["agents"]["entries"]["cos-closed"].update(heartbeat={"every": "0m"}), "heartbeat is set for cos-closed"),
    (lambda c: c["agents"]["defaults"].update(heartbeat={"every": "30m"}), "heartbeat is set for defaults"),
    (without(["agents", "entries", "cos-agent-a", "skills"]), "agents.entries.cos-agent-a.skills is not a list"),   # it would load every skill it finds
    (without(["cron"]), "cron.enabled must be false"), (lambda c: c["cron"].update(enabled=True), "cron.enabled must be false"),
    (without(["plugins", "entries", "memory-core"]), "dreaming must be disabled"),
    (without(["tools", "codeMode"]), "must be quickjs: tools.codeMode.executor\n"),
    (without(["tools", "codeMode", "executor"]), "must be quickjs: tools.codeMode.executor\n"),
    (lambda c: c["tools"].update(codeMode={"executor": "node"}), "must be quickjs: tools.codeMode.executor\n"),
    (lambda c: c["tools"].update(codeMode=False), "must be quickjs: tools.codeMode.executor\n"),
    (lambda c: c["agents"]["entries"]["cos-agent-a"]["tools"].update(codeMode={"executor": "node"}), "must be quickjs: agents.entries.cos-agent-a.tools.codeMode.executor\n"),
])
def test_an_image_that_could_act_on_its_own_does_not_start(start, change, named):
    c = copy.deepcopy(PINNED)
    change(c)
    start.image.write_text(json.dumps(c))
    r = start()
    assert r.returncode == 1 and named in r.stderr and "refusing to start" in r.stderr


GATE_OFF = [
    (lambda p: p.update(enabled=False), "plugins.enabled"), (lambda p: p.update(deny=["cos-bound"]), "plugins.deny"),
    (lambda p: p["allow"].remove("cos-bound"), "plugins.allow"), (lambda p: p.pop("allow"), "plugins.allow"),
    (lambda p: p["entries"].pop("cos-bound"), "plugins.entries.cos-bound.enabled"),
    (lambda p: p["entries"]["cos-bound"].update(enabled=False), "plugins.entries.cos-bound.enabled"),
]


@pytest.mark.parametrize("change, place", GATE_OFF)
def test_propose_mode_does_not_start_without_the_plugin_that_holds_its_reviews(start, change, place):
    """Issue 997: with depth proof off, only that plugin refuses the program of an unwatched review. A host that denies the Workshop needs no such rule."""
    c = copy.deepcopy(PINNED)
    change(c["plugins"])
    start.image.write_text(json.dumps(c))
    r = start()
    assert r.returncode == 1 and f"the plugin that holds its reviews, cos-bound: see {place}\n" in r.stderr
    c["plugins"]["deny"] = [*c["plugins"].get("deny", []), "skill-workshop"]
    start.image.write_text(json.dumps(c))
    r = start()
    assert r.returncode == 0 and "Skill Workshop: denied on this host (plugins.deny); no drafts" in r.stderr


def test_both_partners_check_that_plugin_in_the_same_words():
    checks = [re.search(r"const GATE_PLUGIN = '(.*?)';\n(.*?\nfunction reviewGate\(.*?\n}\n)", p.read_text(), re.S).groups() for p in (IMAGE / "plan-access.cjs", MC_ACCESS)]
    assert [name for name, _ in checks] == ["cos-bound", "minimoi-tools"] and checks[0][1] == checks[1][1]


def test_the_plugin_disabled_in_the_image_is_accepted(start):
    c = copy.deepcopy(PINNED)
    c["plugins"]["entries"]["skill-workshop"] = {"enabled": False}
    start.image.write_text(json.dumps(c))
    assert "Skill Workshop: disabled; no drafts" in start().stderr


def test_disabled_jobs_pass_and_an_enabled_one_refuses_the_start_by_name(start):
    jobs(start.db, ("Proactive check (cos-agent-a)", 0), ("Proactive check (cos-closed)", 0))
    assert start().returncode == 0
    with sqlite3.connect(start.db) as db:
        db.execute("UPDATE cron_jobs SET enabled = 1 WHERE name LIKE '%closed%'")
    db.close()
    r = start()
    assert r.returncode == 1 and "scheduled jobs are enabled: Proactive check (cos-closed)\n" in r.stderr


def test_a_database_without_jobs_passes_and_one_that_cannot_be_read_refuses(start):
    start.db.parent.mkdir()
    sqlite3.connect(start.db).close()
    assert start().returncode == 0
    start.db.write_bytes(b"not a database, and long enough to be looked at" * 40)
    r = start()
    assert r.returncode == 1 and "the scheduled jobs could not be read" in r.stderr
