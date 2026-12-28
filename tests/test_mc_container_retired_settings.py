"""MC starts on a live config that an older image wrote (specs/mm13-path2.md section 20): settings this OpenClaw rejects are
taken out before anything loads the file. The function itself, then start.sh's own step 3 with a stand-in for OpenClaw that,
like 2026.12.16, refuses every config command on a file that holds one. Also the meaning of the one that was only moved: every
start ends with the Skill Workshop only proposing (the owner's word of 25 December), or off where a host denies it."""
import copy
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest

REPO = Path(__file__).resolve().parents[1]
IMAGE = REPO / "docker/mc-agent-container"
ACCESS = IMAGE / "model-access.cjs"
SEED = json.loads((IMAGE / "openclaw.json").read_text())
NAMES = ["agents.defaults.compaction.mode", "agents.entries.mc-agent.heartbeat", "agents.entries.mc-chat.heartbeat", "skills.workshop"]
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="needs node")


MARK, LIBRARY_MARK = "skillWorkshopPlugin", "skillLibraryToolSplit"
MARKED = {MARK: True, LIBRARY_MARK: True}


def before_this_policy():
    """What the 1.3 image left in a volume: nothing about the Skill Workshop or its tools, and no marker of OpenClaw's."""
    c = without_the_tools(copy.deepcopy(SEED))
    c["plugins"]["allow"].remove("skill-workshop")
    del c["plugins"]["entries"]["skill-workshop"]
    return c


def without_the_tools(c):
    for agent in c["agents"]["entries"].values():
        agent["tools"]["deny"].remove("skill_library")
    c["agents"]["entries"]["mc-chat"]["tools"]["alsoAllow"].remove("skill_workshop")
    return c


def old_config():
    """The image's config as the 654f5e5d4 image left it in the volume, with what OpenClaw and a sign-in add."""
    c = before_this_policy()
    c["agents"]["defaults"]["compaction"]["mode"] = "safeguard"
    for agent in c["agents"]["entries"].values():
        agent["heartbeat"] = {"every": "0m"}
    c["skills"]["workshop"] = {"autonomous": {"mode": "off"}}
    c["meta"] = {"lastTouchedVersion": "2026.9.6"}
    c["gateway"]["controlUi"]["allowedOrigins"] = ["http://localhost:18789"]
    return c


def without_retired(config):
    c = copy.deepcopy(config)
    c["agents"]["defaults"]["compaction"].pop("mode", None)
    for agent in c["agents"]["entries"].values():
        agent.pop("heartbeat", None)
    c["skills"].pop("workshop", None)
    return c


def write(path, config):
    path.write_bytes(config if isinstance(config, bytes) else (config if isinstance(config, str) else json.dumps(config)).encode())
    path.chmod(0o640)
    return path


def retire(live):
    js = "try{console.log(JSON.stringify(require(process.argv[1]).retireSettings(process.argv[2])))}catch(e){console.error(e.message);process.exit(1)}"
    return subprocess.run(["node", "-e", js, str(ACCESS), str(live)], capture_output=True, text=True, timeout=20)


# ── The function ──

def test_the_listed_settings_go_and_everything_else_stays(tmp_path):
    live = write(tmp_path / "openclaw.json", old_config())
    backup = write(tmp_path / "openclaw.json.bak", old_config())
    before, kept = live.stat(), backup.read_bytes()
    r = retire(live)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == NAMES
    assert json.loads(live.read_text()) == without_retired(old_config())        # meta and the sign-in's additions included
    after = live.stat()
    assert (after.st_mode, after.st_uid, after.st_gid) == (before.st_mode, before.st_uid, before.st_gid)
    assert after.st_ino != before.st_ino                                        # replaced by a rename, never written in place
    assert backup.read_bytes() == kept
    assert sorted(p.name for p in tmp_path.iterdir()) == ["openclaw.json", "openclaw.json.bak"]


def test_nothing_to_remove_means_the_file_is_not_written(tmp_path):
    live = write(tmp_path / "openclaw.json", SEED)
    before = live.stat()
    r = retire(live)
    assert (r.returncode, json.loads(r.stdout)) == (0, [])
    after = live.stat()
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)


def test_the_wildcard_takes_every_agent_and_only_there(tmp_path):
    config = {"agents": {"defaults": {"heartbeat": {"every": "1h"}}, "entries": {"a": {"heartbeat": {}}, "b": {"name": "B"}, "c.d": {"heartbeat": None}}},
              "heartbeat": 1, "plugins": {"entries": {"x": {"heartbeat": 1}}}}
    live = write(tmp_path / "openclaw.json", config)
    assert json.loads(retire(live).stdout) == ["agents.entries.a.heartbeat", "agents.entries.c.d.heartbeat"]
    config["agents"]["entries"] = {"a": {}, "b": {"name": "B"}, "c.d": {}}
    assert json.loads(live.read_text()) == config


@pytest.mark.parametrize("config", [
    {"unknown": {"mode": 1}, "agents": {"defaults": {"compaction": {"enabled": True, "other": 1}}, "entries": {"a": {"unknown": 1}}}, "skills": {"other": {}}},
    {"agents": {"defaults": {"compaction": "x"}, "entries": [{"heartbeat": 1}]}, "skills": None},
    {},
], ids=["unknown-settings", "other-shapes", "empty"])
def test_what_is_not_on_the_list_is_left_alone(tmp_path, config):
    live = write(tmp_path / "openclaw.json", config)
    before = live.read_bytes()
    assert json.loads(retire(live).stdout) == []
    assert live.read_bytes() == before


@pytest.mark.parametrize("text", ['{"skills": {"workshop": {}}, "token": secret-value}', "", "[]", "null", '"text"'])
def test_a_file_that_is_no_json_object_is_refused_untouched_and_not_quoted(tmp_path, text):
    live = write(tmp_path / "openclaw.json", text)
    r = retire(live)
    assert r.returncode == 1 and ("not valid JSON" in r.stderr or "not a JSON object" in r.stderr)
    assert "secret-value" not in r.stdout + r.stderr
    assert live.read_text() == text


# Every other byte stays (specs/mm13-path2.md section 20, "Nothing else may change").

WORKSHOP = b'"workshop": {"autonomous": {"mode": "off"}}'


@pytest.mark.parametrize("value", [
    b"9007199254740993", b"-9007199254740993", b"123456789012345678901234567890", b"1.0", b"1e3", b"1E+3", b"-0", b"-0.0", b"1e400", b"1e-400",
    b"0.1000000000000000055511151231257827", b"[1.50, {\"n\": 9007199254740993}]",
    b'{"twice": 1, "twice": 2}', b'{"__proto__": {"a": 1.0}}', b'{"10": 1, "2": 2, "b": 3, "a": 4}',
    b'"\\u00e9 \\/ \\ud800 \\" } , ] \\\\"', "\"\u00e9 \U0001f600 \u2028\"".encode(), b'"workshop"', b'{"workshop": 1}', b"[ ]", b"{ }",
], ids=lambda v: v.decode()[:24].encode("ascii", "backslashreplace").decode())
def test_every_other_byte_stays_as_it_was_written(tmp_path, value):
    """Around the setting on both sides, in the file's own odd spacing."""
    before = b'\t{ "x" :' + value + b',\r\n  "skills": {"n":' + value + b' ,  ' + WORKSHOP + b' , "m": ' + value + b'}, "y":' + value + b" }\n\n"
    after = before.replace(b" ,  " + WORKSHOP, b"")
    live = write(tmp_path / "openclaw.json", before)
    r = retire(live)
    assert (r.returncode, r.stdout) == (0, '["skills.workshop"]\n'), r.stderr
    assert live.read_bytes() == after
    ino = live.stat().st_ino
    r = retire(live)                                      # the same values with nothing to remove: not refused and not written
    assert (r.returncode, r.stdout) == (0, "[]\n"), r.stderr
    assert live.read_bytes() == after and live.stat().st_ino == ino


@pytest.mark.parametrize("before, after", [
    (b'{"skills":{%s}}', b'{"skills":{}}'),
    (b'{"skills":{%s,"a":1}}', b'{"skills":{"a":1}}'),
    (b'{"skills":{"a":1,%s}}', b'{"skills":{"a":1}}'),
    (b'{"skills":{"a":1,%s,"b":2}}', b'{"skills":{"a":1,"b":2}}'),
    (b'{"skills":{%s,"a":1,%s}}', b'{"skills":{"a":1}}'),
    (b'{"skills":{"a":1,%s,%s}}', b'{"skills":{"a":1}}'),
    (b'{"skills":{%s,"a":1.0},"skills":{"b":2,%s}}', b'{"skills":{"a":1.0},"skills":{"b":2}}'),
    (b'{"skills":{"\\u0077orkshop":9007199254740993,"a":1}}', b'{"skills":{"a":1}}'),
    (b'{\n  "skills": {\n    "a": 1,\n    %s\n  }\n}\n', b'{\n  "skills": {\n    "a": 1\n  }\n}\n'),
], ids=["only", "first", "last", "middle", "twice-apart", "twice-together", "parent-twice", "escaped-key", "indented"])
def test_the_cut_takes_the_setting_and_its_comma_wherever_it_stands(tmp_path, before, after):
    live = write(tmp_path / "openclaw.json", before.replace(b"%s", WORKSHOP))
    r = retire(live)
    assert (r.returncode, r.stdout) == (0, '["skills.workshop"]\n'), r.stderr
    assert live.read_bytes() == after


def test_a_byte_that_is_not_utf8_refuses_the_rewrite_and_is_not_quoted(tmp_path):
    before = b'{"token": "secret-value\xff", "skills": {' + WORKSHOP + b"}}"
    live = write(tmp_path / "openclaw.json", before)
    r = retire(live)
    assert r.returncode == 1 and "not valid UTF-8" in r.stderr
    assert "secret-value" not in r.stdout + r.stderr
    assert live.read_bytes() == before and [p.name for p in tmp_path.iterdir()] == ["openclaw.json"]


def test_a_byte_that_is_not_utf8_is_left_alone_when_nothing_has_to_go(tmp_path):
    before = b'{"other": "\xff", "skills": {}}'
    live = write(tmp_path / "openclaw.json", before)
    ino = live.stat().st_ino
    r = retire(live)
    assert (r.returncode, r.stdout) == (0, "[]\n"), r.stderr
    assert live.read_bytes() == before and live.stat().st_ino == ino


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores the folder's mode")
def test_a_file_that_cannot_be_replaced_is_refused_and_kept(tmp_path):
    folder = tmp_path / "state"
    folder.mkdir()
    live = write(folder / "openclaw.json", old_config())
    before = live.read_bytes()
    folder.chmod(0o500)
    try:
        r = retire(live)
    finally:
        folder.chmod(0o700)
    assert r.returncode == 1 and "cannot be replaced" in r.stderr
    assert live.read_bytes() == before and [p.name for p in folder.iterdir()] == ["openclaw.json"]


def test_the_image_sets_nothing_that_is_on_the_list():
    js = ("const p=require(process.argv[1]);console.log(JSON.stringify([p.RETIRED_SETTINGS,"
          "p.removeRetired(JSON.parse(require('fs').readFileSync(process.argv[2])))]))")
    r = subprocess.run(["node", "-e", js, str(ACCESS), str(IMAGE / "openclaw.json")], capture_output=True, text=True, check=True, timeout=20)
    paths, in_image = json.loads(r.stdout)
    assert in_image == []
    assert not any(path[0] == "meta" for path in paths)


# ── start.sh, step 3 ──

# Its handling of the Skill Workshop's policy, of skill_library and of the two markers is written after OpenClaw's own source at
# v2026.12.16 (src/config/skill-workshop-plugin-migration.ts, skill-library-tool-split-migration.ts, io.meta.ts and
# src/cli/config-cli-runner.ts); the real program has not run these tests.
OPENCLAW = r"""
const fs=require('fs'),live=process.env.OPENCLAW_CONFIG_PATH,[,,area,verb,,patch]=process.argv;
fs.appendFileSync(process.env.CALLS,verb+'\n');
const c=JSON.parse(fs.readFileSync(live)),bad=[];
if(c.agents?.defaults?.compaction?.mode!==undefined)bad.push('agents.defaults.compaction: Unrecognized key: "mode"');
for(const [k,a] of Object.entries(c.agents?.entries||{}))if('heartbeat' in a)bad.push(`agents.entries.${k}: Unrecognized key: "heartbeat"`);
if(c.skills?.workshop)bad.push('skills: Unrecognized key: "workshop"');
if(area!=='config'||bad.length){console.error('Invalid config at '+live+': '+bad.join(' '));process.exit(1);}
if(verb==='patch'){
  const W='skill-workshop',p=JSON.parse(fs.readFileSync(patch));
  if(p.meta){console.error('meta is auto-managed by OpenClaw and cannot be edited');process.exit(1);}
  const marked=c.meta?.migrations?.skillWorkshopPlugin===true;
  if(!marked&&(c.plugins?.entries?.[W]||c.plugins?.deny?.includes(W))){console.error('must be migrated first. Run "openclaw doctor --fix"');process.exit(1);}
  const isObj=v=>v&&typeof v==='object'&&!Array.isArray(v);
  const m=(l,p)=>{if(!isObj(p))return p;const o=isObj(l)?{...l}:{};for(const k in p)if(p[k]===null)delete o[k];else o[k]=m(o[k],p[k]);return o;};
  const n=m(c,p);
  if(!marked&&(n.plugins.allow.includes(W)||c.plugins.allow.includes(W)))n.meta={...n.meta,migrations:{...n.meta?.migrations,skillWorkshopPlugin:true}};
  if(c.meta?.migrations?.skillLibraryToolSplit!==true){
    const at=(o,t)=>t.reduce((v,k)=>v?.[k],o);
    const walk=(o,t)=>{for(const k of Object.keys(o||{})){const v=o[k],here=[...t,k];
      if(['allow','alsoAllow','toolsAllow','deny'].includes(k)&&Array.isArray(v)){
        if(v.includes('skill_workshop')&&!v.includes('skill_library')&&JSON.stringify(at(c,here))===JSON.stringify(v))v.push('skill_library');}
      else if(isObj(v))walk(v,here);}};
    for(const root of ['tools','agents','channels','gateway'])walk(n[root],[root]);
    n.meta={...n.meta,migrations:{...n.meta?.migrations,skillLibraryToolSplit:true}};
  }
  fs.writeFileSync(live,JSON.stringify(n));
}
"""


def tool_lists(config):
    """Every list of tool names in a config, as (kind, names)."""
    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key in ("allow", "alsoAllow", "toolsAllow", "deny") and isinstance(value, list):
                    yield key, value
                else:
                    yield from walk(value)
    for root in ("tools", "agents", "channels", "gateway"):
        yield from walk(config.get(root))


def library_is_shut(config):
    """No list allows skill_library, and both agents deny it."""
    return (not any("skill_library" in names for kind, names in tool_lists(config) if kind != "deny")
            and all("skill_library" in a["tools"]["deny"] for a in config["agents"]["entries"].values()))


def gateway_starts(path):
    """What the gateway does to the file when it starts (materializeSkillWorkshopPlugin and materializeSkillLibraryToolSplit, same
    source): each once, without its marker."""
    c = json.loads(path.read_text())
    if c.get("meta", {}).get("migrations", {}).get(LIBRARY_MARK) is not True:
        for _, names in tool_lists(c):
            if "skill_workshop" in names and "skill_library" not in names:
                names.append("skill_library")
        c.setdefault("meta", {}).setdefault("migrations", {})[LIBRARY_MARK] = True
        path.write_text(json.dumps(c))
    if c.get("meta", {}).get("migrations", {}).get(MARK) is not True:
        plugins = c["plugins"]
        plugins["entries"].pop("skill-workshop", None)
        plugins["deny"] = [p for p in plugins.get("deny", []) if p != "skill-workshop"]
        if "skill-workshop" not in plugins["allow"]:
            plugins["allow"].append("skill-workshop")
        c.setdefault("meta", {}).setdefault("migrations", {})[MARK] = True
        path.write_text(json.dumps(c))
    return c


@pytest.fixture
def start(tmp_path):
    """Runs start.sh's opening lines and its step 3 as they are, on a state folder; only the image's fixed paths change."""
    sh = (IMAGE / "start.sh").read_text()
    head, step = sh[:sh.index("\n# 1. Provider credentials")], sh[sh.index("\n# 3. Config"):sh.index("\n# 4. MiniMoi tools")]
    fake = tmp_path / "openclaw.cjs"
    fake.write_text(OPENCLAW)
    for fixed, here in (("IMAGE_DIR=/opt/minimoi/mc-agent\n", f"IMAGE_DIR='{IMAGE}'\n"), ("node /app/openclaw.mjs", f"node {fake}")):
        assert head.count(fixed) == 1
        head = head.replace(fixed, here)
    script = tmp_path / "step3.sh"
    script.write_text(head + step.replace("/tmp/", f"{tmp_path}/") + "\n")
    state, calls = tmp_path / "state", tmp_path / "calls"
    state.mkdir()

    def run():
        calls.write_text("")
        r = subprocess.run(["/bin/sh", str(script)], capture_output=True, text=True, timeout=30,
                           env={"PATH": os.environ["PATH"], "HOME": str(tmp_path), "OPENCLAW_STATE_DIR": str(state), "CALLS": str(calls)})
        return r, calls.read_text().split()
    run.live = state / "openclaw.json"
    return run


def test_the_start_gets_past_an_older_image_s_config_and_says_what_it_removed(start):
    old = old_config()
    old["update"]["checkOnStart"] = True                  # and something the image's policy still has to patch
    write(start.live, old)
    r, calls = start()
    assert r.returncode == 0, r.stderr
    assert calls == ["patch", "validate"]
    lines = [line for line in r.stderr.splitlines() if "removed from the live config" in line]
    assert lines == ["mc-agent[start]: removed from the live config, no longer accepted by this OpenClaw: " + ", ".join(NAMES)]
    assert "safeguard" not in r.stderr and "0m" not in r.stderr
    got = json.loads(start.live.read_text())
    assert got == without_retired(got) and got["update"]["checkOnStart"] is False
    assert got["meta"] == {**old["meta"], "migrations": MARKED} and got["gateway"]["controlUi"]["allowedOrigins"] == ["http://localhost:18789"]
    r, calls = start()                                    # the settings do not come back, and the next start has nothing to say
    assert r.returncode == 0 and "removed from the live config" not in r.stderr and calls == ["validate"]


def test_the_stand_in_refuses_the_older_config_without_the_step(start, tmp_path):
    """The fault itself: without this the test above would prove nothing."""
    write(start.live, old_config())
    script = tmp_path / "step3.sh"
    sh = script.read_text()
    assert sh.count(".retireSettings(process.argv[1])") == 1
    script.write_text(sh.replace(".retireSettings(process.argv[1])", ".removeRetired({})"))
    r, _ = start()
    assert r.returncode == 78 and 'Unrecognized key: "mode"' in r.stderr


def test_a_first_start_copies_the_image_s_config(start):
    r, calls = start()
    assert r.returncode == 0, r.stderr
    assert json.loads(start.live.read_text()) == {**SEED, "meta": {"migrations": MARKED}} and calls == ["patch", "validate"]
    assert [p.name for p in start.live.parent.iterdir()] == ["openclaw.json"]


def test_a_broken_live_config_refuses_the_start(start):
    write(start.live, "{broken")
    r, calls = start()
    assert r.returncode == 78 and calls == []
    assert "the live config is not valid JSON" in r.stderr and "REFUSED: retired settings" in r.stderr
    assert start.live.read_text() == "{broken"


def test_a_config_that_cannot_be_rewritten_without_loss_refuses_the_start(start):
    before = json.dumps(old_config()).encode().replace(b"http://localhost:18789", b"http://local\xffhost")
    assert b"\xff" in before
    write(start.live, before)
    r, calls = start()
    assert r.returncode == 78 and calls == []
    assert "not valid UTF-8" in r.stderr and "REFUSED: retired settings" in r.stderr and "http://local" not in r.stderr
    assert start.live.read_bytes() == before


def test_a_number_no_program_can_hold_does_not_stop_the_start_and_is_kept(start):
    c = {**old_config(), "plugins": SEED["plugins"]}     # nothing else to patch, so only this step writes
    for name, agent in c["agents"]["entries"].items():
        agent["tools"] = SEED["agents"]["entries"][name]["tools"]
    c["meta"]["migrations"] = MARKED
    before = json.dumps(c).encode().replace(b'"2026.9.6"', b'"2026.9.6", "n": 9007199254740993')
    write(start.live, before)
    r, calls = start()
    assert r.returncode == 0 and calls == ["validate"], r.stderr
    assert b'"n": 9007199254740993' in start.live.read_bytes()


# ── The Skill Workshop only proposes (section 20) ──

ADDED_BY_THE_GATEWAY = {**MARKED, "modelPolicyAllowlist": True, "utilityModelSeparation": True}
ENTRY = {"enabled": True, "config": {"autonomous": {"mode": "propose", "channelNotices": False}}}


def upgraded_volume():
    c = before_this_policy()
    c["skills"]["workshop"] = {"autonomous": {"mode": "off"}}
    return c


def production_shape():
    """Production on 25 December: the gateway allowed the plugin by itself and left it an empty config, so it learns."""
    c = before_this_policy()
    c["plugins"]["allow"] += ["skill-workshop"]
    c["plugins"]["entries"]["skill-workshop"] = {"config": {}}
    c["meta"] = {"migrations": ADDED_BY_THE_GATEWAY}
    return c


def staging_shape():
    """Denied by hand, or by the image that denied it: the same file, and it carries the marker, or OpenClaw would not obey it."""
    c = before_this_policy()
    c["plugins"].update(deny=["skill-workshop"])
    c["plugins"]["entries"]["skill-workshop"] = {"enabled": False}
    c["meta"] = {"migrations": ADDED_BY_THE_GATEWAY}
    return c


def marked_auto():
    c = production_shape()
    c["plugins"]["entries"]["skill-workshop"] = {"config": {"autonomous": {"mode": "auto"}}}
    return c


@pytest.mark.parametrize("live, deny", [
    (upgraded_volume, None), (before_this_policy, None), (production_shape, None), (staging_shape, ["skill-workshop"]), (None, None),
    (marked_auto, None),
], ids=["old-setting-off", "never-had-it", "production-now", "staging-now-denied", "fresh-volume", "set-to-auto"])
def test_every_starting_state_ends_proposing_or_denied_and_the_gateway_leaves_it(start, live, deny):
    if live:
        write(start.live, live())
    r, calls = start()
    assert r.returncode == 0 and calls == ["patch", "validate"], r.stderr
    assert ("Skill Workshop: denied on this host" if deny else "Skill Workshop: mode propose") in r.stderr
    settled = json.loads(start.live.read_text())
    assert settled["plugins"]["entries"]["skill-workshop"] == ENTRY and settled["plugins"].get("deny") == deny
    assert "skill-workshop" in settled["plugins"]["allow"] and "workshop" not in settled["skills"]
    assert library_is_shut(settled) and "skill_workshop" in settled["agents"]["entries"]["mc-chat"]["tools"]["alsoAllow"]
    assert gateway_starts(start.live) == settled
    r, calls = start()                                    # settled: the next start has nothing to patch
    assert r.returncode == 0 and calls == ["validate"], r.stderr


@pytest.mark.parametrize("by_the_gateway", [False, True], ids=["the-first-patch", "the-gateway"])
def test_a_first_config_with_the_tool_in_it_would_get_skill_library(start, tmp_path, by_the_gateway):
    """The fault staging showed on a new volume, and why the first config leaves skill_workshop out: whichever writes first adds
    the tool. The start then refuses, and the next one is right again, because the marker is there by then."""
    c = copy.deepcopy(SEED)
    del c["plugins"]["entries"]["skill-workshop"]
    write(start.live, c)
    if by_the_gateway:
        assert not library_is_shut(gateway_starts(start.live))
    else:
        r, calls = start()
        assert r.returncode == 78 and calls == ["patch"]
        assert "agents.entries.mc-chat.tools.alsoAllow" in r.stderr and "REFUSED: installed model access policy refused" in r.stderr
        r, calls = start()
        assert r.returncode == 0 and calls == ["patch", "validate"], r.stderr
        assert library_is_shut(json.loads(start.live.read_text()))


def test_a_tool_list_added_by_hand_that_allows_skill_library_refuses_the_start(start):
    c = production_shape()
    c["agents"]["entries"]["mc-agent"]["tools"]["alsoAllow"] = ["skill_library"]
    before = write(start.live, c).read_bytes()
    r, calls = start()
    assert r.returncode == 78 and calls == [] and start.live.read_bytes() == before
    assert "see agents.entries.mc-agent.tools.alsoAllow\n" in r.stderr


def test_a_policy_copied_into_a_new_volume_would_be_thrown_away_by_the_gateway(tmp_path):
    """Why the first config leaves the entry out. The same happens to a deny, so an image that only denies the plugin does not
    hold on a new volume either."""
    live = write(tmp_path / "openclaw.json", {**SEED, "plugins": {**SEED["plugins"], "deny": ["skill-workshop"]}})
    got = gateway_starts(live)["plugins"]
    assert "skill-workshop" not in got["entries"] and got["deny"] == [] and "skill-workshop" in got["allow"]


@pytest.mark.parametrize("plugins", [{"deny": ["skill-workshop"]}, {"entry": {"enabled": False}}, {"entry": ENTRY}], ids=["deny", "disabled", "propose"])
def test_a_policy_openclaw_would_ignore_refuses_the_start_before_anything_is_changed(start, plugins):
    c = before_this_policy()
    if "deny" in plugins:
        c["plugins"]["deny"] = plugins["deny"]
    else:
        c["plugins"]["entries"]["skill-workshop"] = plugins["entry"]
    before = write(start.live, c).read_bytes()
    r, calls = start()
    assert r.returncode == 78 and calls == [] and start.live.read_bytes() == before
    assert "OpenClaw would ignore the Skill Workshop policy" in r.stderr and "plugins.deny" in r.stderr


def test_lifting_a_host_s_deny_leaves_it_proposing(start):
    write(start.live, staging_shape())
    assert start()[0].returncode == 0
    c = json.loads(start.live.read_text())
    del c["plugins"]["deny"]
    write(start.live, c)
    r, calls = start()
    assert r.returncode == 0 and calls == ["validate"] and "Skill Workshop: mode propose" in r.stderr


def test_what_was_allowed_by_a_sign_in_or_denied_by_hand_stays(start):
    c = production_shape()
    c["plugins"]["allow"].append("codex")
    c["plugins"]["deny"] = ["another-plugin"]
    write(start.live, c)
    r, _ = start()
    assert r.returncode == 0, r.stderr
    got = json.loads(start.live.read_text())["plugins"]
    assert got["allow"] == SEED["plugins"]["allow"] + ["codex"] and got["deny"] == ["another-plugin"]


def test_an_allowed_plugin_nobody_approved_still_refuses_the_start(start):
    c = production_shape()
    c["plugins"]["allow"].append("unknown-plugin")
    write(start.live, c)
    r, calls = start()
    assert r.returncode == 78 and calls == []
    assert "plugins not permitted: unknown-plugin\n" in r.stderr


def validate(config, env):
    js = "try{require(process.argv[1]).validate(JSON.parse(process.argv[2]),process.env)}catch(e){console.error(e.message);process.exit(1)}"
    return subprocess.run(["node", "-e", js, str(ACCESS), json.dumps(config)], capture_output=True, text=True, timeout=20,
                          env={"PATH": os.environ["PATH"], **env})


def with_workshop(deny, entry):
    c = copy.deepcopy(SEED)
    c["plugins"]["allow"].remove("skill-workshop")
    del c["plugins"]["entries"]["skill-workshop"]
    if deny is not None:
        c["plugins"]["deny"] = deny
    if entry is not None:
        c["plugins"]["entries"]["skill-workshop"] = entry
    return c


def mode(value, **entry):
    return {**entry, "config": {"autonomous": {"mode": value}}}


@pytest.mark.parametrize("config", [
    with_workshop(None, None), with_workshop([], {"config": {}}), with_workshop(["other"], {"enabled": True}),
    with_workshop("skill-workshop", None),                                     # not a list, so not a deny list
    with_workshop(None, mode("auto")), with_workshop(None, mode("off")), with_workshop(None, mode("Propose")),
    with_workshop(None, {"config": {"autonomous": {"channelNotices": False}}}),
    {},
], ids=["absent", "production-now", "enabled", "deny-is-text", "auto", "off", "misspelt", "unset", "no-plugins"])
def test_any_mode_but_the_approved_one_is_refused_by_name_only(config):
    r = validate({**config, "gateway": {"auth": {"token": "secret-value"}}}, {})
    assert r.returncode == 1
    assert "Skill Workshop could change skills on its own" in r.stderr and "autonomous.mode must be propose" in r.stderr
    assert "secret-value" not in r.stderr and "auto," not in r.stderr


@pytest.mark.parametrize("config", [with_workshop(["skill-workshop"], mode("auto")), with_workshop(None, mode("auto", enabled=False)),
                                    with_workshop(None, mode("propose"))], ids=["denied", "disabled", "propose"])
def test_propose_or_not_loaded_is_accepted(config):
    assert validate(config, {}).returncode == 0


def with_tools(change):
    c = copy.deepcopy(SEED)
    change(c)
    return c


def agent_tools(c, name):
    return c["agents"]["entries"][name]["tools"]


@pytest.mark.parametrize("change, place", [
    (lambda c: agent_tools(c, "mc-chat")["deny"].remove("skill_library"), "agents.entries.mc-chat.tools.deny"),
    (lambda c: agent_tools(c, "mc-agent")["deny"].remove("skill_library"), "agents.entries.mc-agent.tools.deny"),
    (lambda c: agent_tools(c, "mc-agent").pop("deny"), "agents.entries.mc-agent.tools.deny"),
    (lambda c: agent_tools(c, "mc-agent").update(deny="skill_library"), "agents.entries.mc-agent.tools.deny"),
    (lambda c: c["agents"]["entries"].update(third={}), "agents.entries.third.tools.deny"),
    (lambda c: c["agents"]["entries"].pop("mc-chat"), "agents.entries.mc-chat.tools.deny"),
    (lambda c: agent_tools(c, "mc-chat")["alsoAllow"].append("skill_library"), "agents.entries.mc-chat.tools.alsoAllow"),
    (lambda c: agent_tools(c, "mc-agent").update(allow=["Skill_Library "]), "agents.entries.mc-agent.tools.allow"),
    (lambda c: c["tools"].update(alsoAllow=["skill_library"]), "tools.alsoAllow"),
    (lambda c: c["tools"].update(byProvider={"xai": {"allow": ["skill_library"]}}), "tools.byProvider.xai.allow"),
    (lambda c: c["gateway"].update(tools={"allow": ["skill_library"]}), "gateway.tools.allow"),
], ids=["chat-not-denied", "agent-not-denied", "no-deny-list", "deny-is-text", "another-agent", "agent-missing", "chat-allowed", "agent-allowed",
        "all-allowed", "per-provider", "gateway"])
def test_a_config_where_an_agent_could_publish_skills_is_refused_by_name_only(change, place):
    c = with_tools(change)
    c["gateway"]["auth"] = {"token": "secret-value"}
    r = validate(c, {})
    assert r.returncode == 1 and "skill_library" in r.stderr and place in r.stderr
    assert "secret-value" not in r.stderr


def test_the_image_denies_skill_library_to_both_agents_and_allows_it_nowhere():
    assert library_is_shut(SEED) and validate(SEED, {}).returncode == 0


def test_the_image_sets_the_one_approved_mode():
    r = subprocess.run(["node", "-p", "require(process.argv[1]).WORKSHOP_MODE", str(ACCESS)], capture_output=True, text=True, check=True, timeout=20)
    assert r.stdout == "propose\n"
    assert SEED["plugins"]["entries"]["skill-workshop"] == ENTRY and "deny" not in SEED["plugins"]


@pytest.mark.parametrize("fault, live, said", [
    ("if(verb==='patch'){process.exit(0);", production_shape, "Skill Workshop could change skills on its own"),
    ("if(verb==='patch'){c.meta=null;", before_this_policy, "meta.migrations.skillWorkshopPlugin is missing"),
    ("if(verb==='patch'){", before_this_policy, "meta.migrations.skillLibraryToolSplit is missing"),
], ids=["patch-did-nothing", "marker-not-written", "library-marker-not-written"])
def test_the_start_is_refused_if_the_policy_does_not_hold_in_the_installed_config(start, tmp_path, fault, live, said):
    write(start.live, live())
    text = OPENCLAW.replace("if(verb==='patch'){", fault)
    if "meta=null" in fault:
        text = text.replace("migrations:{...n.meta?.migrations,skillWorkshopPlugin:true}", "migrations:{}")
    if "skillLibraryToolSplit" in said:
        text = text.replace("migrations:{...n.meta?.migrations,skillLibraryToolSplit:true}", "migrations:{...n.meta?.migrations}")
    (tmp_path / "openclaw.cjs").write_text(text)
    r, calls = start()
    assert r.returncode == 78 and calls == ["patch"]
    assert said in r.stderr and "REFUSED" in r.stderr


@pytest.mark.parametrize("agent", ["mc-agent", "mc-chat"])
def test_an_agent_without_its_own_list_of_skills_is_refused_by_name(agent):
    """Without a list OpenClaw loads every skill it finds, one that a partner wrote included (section 20, the second barrier)."""
    js = "try{console.log(require(process.argv[1]).workshopState(JSON.parse(process.argv[2])))}catch(e){console.log('refused: '+e.message)}"
    state = lambda c: subprocess.run(["node", "-e", js, str(ACCESS), json.dumps(c)], capture_output=True, text=True, check=True, timeout=20).stdout
    good = {**copy.deepcopy(SEED), "meta": {"migrations": {"skillWorkshopPlugin": True, "skillLibraryToolSplit": True}}}
    assert state(good) == "mode propose\n"
    del good["agents"]["entries"][agent]["skills"]
    assert state(good).startswith(f"refused: agents.entries.{agent}.skills is not a list")


@pytest.mark.parametrize("change, place", [
    (lambda p: p.update(enabled=False), "plugins.enabled"), (lambda p: p.update(deny=["minimoi-tools"]), "plugins.deny"),
    (lambda p: p["allow"].remove("minimoi-tools"), "plugins.allow"), (lambda p: p["entries"]["minimoi-tools"].update(enabled=False), "plugins.entries.minimoi-tools.enabled"),
], ids=["all-plugins-off", "denied", "not-allowed", "disabled"])
def test_propose_mode_is_refused_without_the_plugin_that_holds_its_reviews(change, place):
    """Issue 997: with depth proof off, only that plugin refuses the program of an unwatched review."""
    js = "try{console.log(require(process.argv[1]).workshopState(JSON.parse(process.argv[2])))}catch(e){console.log('refused: '+e.message)}"
    state = lambda c: subprocess.run(["node", "-e", js, str(ACCESS), json.dumps(c)], capture_output=True, text=True, check=True, timeout=20).stdout
    c = {**copy.deepcopy(SEED), "meta": {"migrations": {"skillWorkshopPlugin": True, "skillLibraryToolSplit": True}}}
    change(c["plugins"])
    assert state(c).startswith("refused: ") and state(c).endswith(f"minimoi-tools: see {place}\n")
    c["plugins"]["deny"] = [*c["plugins"].get("deny", []), "skill-workshop"]
    assert state(c) == "denied on this host (plugins.deny); no drafts\n"


def test_a_host_that_denies_that_plugin_does_not_start_in_propose_mode(start):
    c = copy.deepcopy(SEED)
    c["meta"] = {"migrations": {"skillWorkshopPlugin": True, "skillLibraryToolSplit": True}}
    c["plugins"]["deny"] = ["minimoi-tools"]                                # the start keeps a host's deny, so it must judge it
    write(start.live, c)
    r, _ = start()
    assert r.returncode == 78 and "minimoi-tools: see plugins.deny\n" in r.stderr


# ── Code mode runs on the isolated engine only (section 20) ──

ENGINE = {"enabled": "auto", "executor": "quickjs"}


def test_the_image_names_the_isolated_engine_and_leaves_code_mode_to_the_model():
    """An object without `enabled` would switch code mode off (docs/tools/code-mode/configuration.md, v2026.12.16)."""
    assert SEED["tools"]["codeMode"] == ENGINE
    assert not any("codeMode" in a["tools"] for a in SEED["agents"]["entries"].values())
    r = subprocess.run(["node", "-p", "require(process.argv[1]).CODE_ENGINE", str(ACCESS)], capture_output=True, text=True, check=True, timeout=20)
    assert r.stdout == "quickjs\n"


@pytest.mark.parametrize("setting", [None, "auto", False, {"enabled": "auto"}, {"enabled": "auto", "executor": "node", "timeoutMs": 5000}],
                         ids=["absent", "word", "off", "no-engine", "other-engine"])
def test_a_live_config_from_before_gets_the_engine_at_its_next_start(start, setting):
    c = production_shape()
    del c["tools"]["codeMode"]
    if setting is not None:
        c["tools"]["codeMode"] = setting
    write(start.live, c)
    r, calls = start()
    assert r.returncode == 0 and calls == ["patch", "validate"], r.stderr
    assert "Skill Workshop: mode propose; code mode engine quickjs\n" in r.stderr
    extra = {"timeoutMs": 5000} if isinstance(setting, dict) and "timeoutMs" in setting else {}
    assert json.loads(start.live.read_text())["tools"]["codeMode"] == {**extra, **ENGINE}
    r, calls = start()
    assert r.returncode == 0 and calls == ["validate"], r.stderr


def test_an_engine_set_by_hand_for_one_agent_refuses_the_start(start):
    """The image sets the general setting only, and an agent's own beats it, so the merge cannot put this right."""
    c = production_shape()
    agent_tools(c, "mc-chat")["codeMode"] = {"executor": "node"}
    before = write(start.live, c).read_bytes()
    r, calls = start()
    assert r.returncode == 78 and calls == [] and start.live.read_bytes() == before
    assert "must be quickjs: agents.entries.mc-chat.tools.codeMode.executor\n" in r.stderr


def test_a_patch_that_did_not_bring_the_engine_refuses_the_start(start, tmp_path):
    c = production_shape()
    del c["tools"]["codeMode"]
    write(start.live, c)
    (tmp_path / "openclaw.cjs").write_text(OPENCLAW.replace("const n=m(c,p);", "delete p.tools.codeMode;const n=m(c,p);"))
    r, calls = start()
    assert r.returncode == 78 and calls == ["patch"]
    assert "tools.codeMode.executor" in r.stderr and "REFUSED: installed model access policy refused" in r.stderr


@pytest.mark.parametrize("change, places", [
    (lambda c: c.pop("tools"), "tools.codeMode.executor"),
    (lambda c: c["tools"].pop("codeMode"), "tools.codeMode.executor"),
    (lambda c: c["tools"].update(codeMode=True), "tools.codeMode.executor"),
    (lambda c: c["tools"].update(codeMode=False), "tools.codeMode.executor"),
    (lambda c: c["tools"].update(codeMode="auto"), "tools.codeMode.executor"),
    (lambda c: c["tools"].update(codeMode={"enabled": "auto"}), "tools.codeMode.executor"),
    (lambda c: c["tools"].update(codeMode={"executor": "other-value"}), "tools.codeMode.executor"),
    (lambda c: c["tools"].update(codeMode={"executor": "QuickJS"}), "tools.codeMode.executor"),
    (lambda c: agent_tools(c, "mc-agent").update(codeMode={"executor": None}), "agents.entries.mc-agent.tools.codeMode.executor"),
    (lambda c: (c["tools"].pop("codeMode"), agent_tools(c, "mc-agent").update(codeMode={"executor": "other-value"})),
     "tools.codeMode.executor, agents.entries.mc-agent.tools.codeMode.executor"),
], ids=["no-tools", "absent", "on", "off", "auto", "no-engine", "other", "misspelt", "agent-null", "both"])
@pytest.mark.parametrize("env", [{}, {"MC_PLAN_MODEL": "openai/gpt-6-sol", "MC_PLAN_AUTH_PROFILE": "openai:owner"}], ids=["legacy-plan", "plan"])
def test_code_mode_on_another_engine_is_refused_by_name_only(change, places, env):
    r = validate(with_tools(change), env)
    assert r.returncode == 1
    assert r.stderr == f"Code mode could run on an engine that is not isolated: must be quickjs: {places}\n"


@pytest.mark.parametrize("own", [True, "auto", {"enabled": False}, {"executor": "quickjs"}])
def test_an_agent_s_own_setting_that_keeps_the_engine_is_accepted(own):
    assert validate(with_tools(lambda c: agent_tools(c, "mc-chat").update(codeMode=own)), {}).returncode == 0
