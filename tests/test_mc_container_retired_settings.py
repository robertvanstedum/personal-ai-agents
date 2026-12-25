"""MC starts on a live config that an older image wrote (specs/mm13-path2.md section 20): settings this OpenClaw rejects are
taken out before anything loads the file. The function itself, then start.sh's own step 3 with a stand-in for OpenClaw that,
like 2026.12.16, refuses every config command on a file that holds one."""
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
    path.write_text(config if isinstance(config, str) else json.dumps(config))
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
