"""MC starts on a live config that an older image wrote (specs/mm13-path2.md section 20): settings this OpenClaw rejects are
taken out before anything loads the file. The function itself, then start.sh's own step 3 with a stand-in for OpenClaw that,
like 2026.12.16, refuses every config command on a file that holds one. Also the meaning of the one that was only moved: every
start ends with the Skill Workshop unable to learn in the background."""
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


def old_config():
    """The image's config as the 654f5e5d4 image left it in the volume, with what OpenClaw and a sign-in add."""
    c = copy.deepcopy(SEED)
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

OPENCLAW = r"""
const fs=require('fs'),live=process.env.OPENCLAW_CONFIG_PATH,[,,area,verb,,patch]=process.argv;
fs.appendFileSync(process.env.CALLS,verb+'\n');
const c=JSON.parse(fs.readFileSync(live)),bad=[];
if(c.agents?.defaults?.compaction?.mode!==undefined)bad.push('agents.defaults.compaction: Unrecognized key: "mode"');
for(const [k,a] of Object.entries(c.agents?.entries||{}))if('heartbeat' in a)bad.push(`agents.entries.${k}: Unrecognized key: "heartbeat"`);
if(c.skills?.workshop)bad.push('skills: Unrecognized key: "workshop"');
if(area!=='config'||bad.length){console.error('Invalid config at '+live+': '+bad.join(' '));process.exit(1);}
if(verb==='patch'){
  const isObj=v=>v&&typeof v==='object'&&!Array.isArray(v);
  const m=(l,p)=>{if(!isObj(p))return p;const o=isObj(l)?{...l}:{};for(const k in p)if(p[k]===null)delete o[k];else o[k]=m(o[k],p[k]);return o;};
  fs.writeFileSync(live,JSON.stringify(m(c,JSON.parse(fs.readFileSync(patch)))));
}
"""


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
    assert got["meta"] == old["meta"] and got["gateway"]["controlUi"]["allowedOrigins"] == ["http://localhost:18789"]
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
    assert json.loads(start.live.read_text()) == SEED and calls == ["validate"]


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
    before = json.dumps(old_config()).encode().replace(b'"2026.9.6"', b'"2026.9.6", "n": 9007199254740993')
    write(start.live, before)
    r, calls = start()
    assert r.returncode == 0 and calls == ["validate"], r.stderr
    assert b'"n": 9007199254740993' in start.live.read_bytes()


# ── The Skill Workshop stays off (section 20, "What the first version missed") ──

ADDED_BY_THE_GATEWAY = {"modelPolicyAllowlist": True, "skillLibraryToolSplit": True, "skillWorkshopPlugin": True, "utilityModelSeparation": True}


def before_this_policy():
    """What the 1.3 image left in a volume: neither the old setting nor anything in its new place."""
    c = copy.deepcopy(SEED)
    del c["plugins"]["deny"], c["plugins"]["entries"]["skill-workshop"]
    return c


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
    c = before_this_policy()
    c["plugins"].update(deny=["skill-workshop"])
    c["plugins"]["entries"]["skill-workshop"] = {"enabled": False}
    return c


def assert_workshop_off(config):
    plugins = config["plugins"]
    assert plugins["deny"] == ["skill-workshop"] and "skill-workshop" not in plugins["allow"]
    assert plugins["entries"]["skill-workshop"]["enabled"] is False
    assert "workshop" not in config["skills"]


@pytest.mark.parametrize("live, first", [
    (upgraded_volume, ["patch", "validate"]),
    (before_this_policy, ["patch", "validate"]),
    (production_shape, ["patch", "validate"]),
    (staging_shape, ["validate"]),
    (None, ["validate"]),
], ids=["old-setting-off", "never-had-it", "production-now", "staging-now", "fresh-volume"])
def test_every_starting_state_ends_with_the_skill_workshop_off(start, live, first):
    if live:
        write(start.live, live())
    r, calls = start()
    assert r.returncode == 0 and calls == first, r.stderr
    got = json.loads(start.live.read_text())
    assert_workshop_off(got)
    assert got.get("meta") == (live() if live else SEED).get("meta")
    r, calls = start()                                    # settled: the next start has nothing to patch
    assert r.returncode == 0 and calls == ["validate"], r.stderr


def test_a_gateway_that_allows_the_plugin_again_does_not_stop_the_next_start(start):
    """On a fresh volume the gateway's own migration may add it to plugins.allow, next to our deny."""
    r, _ = start()
    assert r.returncode == 0, r.stderr
    c = json.loads(start.live.read_text())
    c["plugins"]["allow"].append("skill-workshop")
    write(start.live, c)
    r, calls = start()
    assert r.returncode == 0 and calls == ["patch", "validate"], r.stderr
    assert_workshop_off(json.loads(start.live.read_text()))


def test_what_was_allowed_by_a_sign_in_or_denied_by_hand_stays(start):
    c = production_shape()
    c["plugins"]["allow"].append("codex")
    c["plugins"]["deny"] = ["another-plugin"]
    write(start.live, c)
    r, _ = start()
    assert r.returncode == 0, r.stderr
    got = json.loads(start.live.read_text())["plugins"]
    assert got["allow"] == SEED["plugins"]["allow"] + ["codex"] and got["deny"] == ["skill-workshop", "another-plugin"]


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
    c = before_this_policy()
    if deny is not None:
        c["plugins"]["deny"] = deny
    if entry is not None:
        c["plugins"]["entries"]["skill-workshop"] = entry
    return c


@pytest.mark.parametrize("config", [
    with_workshop(None, None), with_workshop([], {"config": {}}), with_workshop(["other"], {"enabled": True}),
    with_workshop("skill-workshop", None),                                     # not a list, so not a deny list
    with_workshop(None, {"config": {"autonomous": {"mode": "auto"}}}),
    with_workshop(None, {"config": {"autonomous": {"mode": "off"}}}),          # a gateway without the marker deletes it
    {},
], ids=["absent", "production-now", "enabled", "deny-is-text", "auto", "mode-off-only", "no-plugins"])
def test_a_config_in_which_it_could_learn_is_refused_by_name_only(config):
    r = validate({**config, "gateway": {"auth": {"token": "secret-value"}}}, {})
    assert r.returncode == 1
    assert "Skill Workshop could learn in the background" in r.stderr and "plugins.deny" in r.stderr
    assert "secret-value" not in r.stderr


@pytest.mark.parametrize("config", [with_workshop(["skill-workshop"], {"enabled": True}), with_workshop(None, {"enabled": False})],
                         ids=["denied", "disabled"])
def test_either_way_of_keeping_it_from_loading_is_enough(config):
    assert validate(config, {}).returncode == 0


def test_the_start_is_refused_if_the_policy_does_not_reach_the_installed_config(start, tmp_path):
    """OpenClaw's patch command says it worked but leaves the plugin on: the check after the patch stops the gateway."""
    write(start.live, production_shape())
    fake = tmp_path / "openclaw.cjs"
    fake.write_text(OPENCLAW.replace("if(verb==='patch'){", "if(verb==='patch'){process.exit(0);"))
    r, calls = start()
    assert r.returncode == 78 and calls == ["patch"]
    assert "Skill Workshop could learn in the background" in r.stderr and "REFUSED: installed model access policy refused" in r.stderr
