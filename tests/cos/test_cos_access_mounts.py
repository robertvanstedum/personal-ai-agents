"""CoS's wide test-phase access never reaches a credential (Robert, 26 Oct 2026; #215).

Read everything, write in its own folders — but no .env, mc.env, MC's portal secrets, auth files,
private stores, backups, SSH keys or the Docker socket; no writable copy of scripts root runs; and with CoS's own key,
no master key in its environment.
"""
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
COMPOSE = yaml.safe_load((REPO / "docker-compose.prod.yml").read_text())
FORBIDDEN = re.compile(r"(^|/)(\.env[^/]*|mc\.env|gateway-keys\.env|vault-reader\.env|auth|private|backups|operators|"
                       r"\.ssh|docker\.sock|portal|vault[^/]*)$")


def _mounts(service):
    out = []
    for v in COMPOSE["services"][service]["volumes"]:
        if isinstance(v, str):
            parts = v.replace("${MINIMOI_ROOT:-/opt/minimoi}", "/opt/minimoi").split(":")
            out.append((parts[0], parts[1],
                        len(parts) > 2 and parts[2] == "ro"))
    return out


def test_cos_agent_mounts_no_credential_source():
    sources = [s for s, _, _ in _mounts("cos-agent-a") if s.startswith("/")]
    assert "/opt/minimoi" not in sources
    for s in sources:
        assert not FORBIDDEN.search(s), s


def test_cos_agent_folders_and_modes():
    m = {target: (source, ro) for source, target, ro in _mounts("cos-agent-a")}
    assert m["/minimoi/scripts"][1] is True                 # root runs these: never writable by an agent
    assert m["/minimoi/cos/inbox"] == ("/opt/minimoi/cos/inbox", True)
    # #757: read-only inside her workspace too, the only place her image tool opens a picture.
    assert m["/home/node/.openclaw/workspace-cos-agent-a/cos-inbox"] == ("/opt/minimoi/cos/inbox", True)
    assert m["/minimoi/cos/outbox"] == ("/opt/minimoi/cos/outbox", False)
    assert m["/minimoi/cos/conversations"] == ("/opt/minimoi/cos/conversations", True)
    assert m["/minimoi/planning-studio"] == ("/opt/minimoi/planning/tree", True)
    assert "/minimoi/prototype-lab" not in m               # a link in the image, into the /minimoi/repo mount
    assert m["/minimoi/repo"] == ("/opt/minimoi/mc/repo", True)
    assert m["/run/cos-key"] == ("/opt/minimoi/cos/agent-key", True)
    for t in ("/minimoi/mc/work", "/minimoi/mc/workshops", "/minimoi/mc/artifacts"):
        assert m[t][1] is True


def test_scheduler_writes_inbox_and_only_reads_the_outbox():
    m = {target: (source, ro) for source, target, ro in _mounts("cos-scheduler")}
    assert m["/app/data/cos-files/inbox"] == ("/opt/minimoi/cos/inbox", False)
    assert m["/app/data/cos-files/outbox"] == ("/opt/minimoi/cos/outbox", True)
    env = COMPOSE["services"]["cos-scheduler"]["environment"]
    assert "COS_AGENT_INBOX=/home/node/.openclaw/workspace-cos-agent-a/cos-inbox" in env and "COS_AGENT_OUTBOX=/minimoi/cos/outbox" in env


def test_keep_planning_copies_only_what_the_live_mirror_lacks(tmp_path):
    old, live, out = tmp_path / "old", tmp_path / "live", tmp_path / "out"
    (old / "notes").mkdir(parents=True)
    (live / "notes").mkdir(parents=True)
    (old / "notes" / "hers.md").write_text("written by CoS\n")
    (old / "shared.md").write_text("same\n")
    (live / "shared.md").write_text("same\n")
    (old / "edited.md").write_text("her edit\n")
    (live / "edited.md").write_text("live\n")
    env = {"COS_PLANNING_OLD": str(old), "PLANNING_TREE": str(live), "COS_PLANNING_KEEP": str(out),
           "PATH": "/usr/bin:/bin"}
    run = subprocess.run(["bash", str(REPO / "scripts/operations/cos_prod.sh"), "keep-planning"],
                         env=env, capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    kept = list(out.glob("planning-studio-kept-*"))
    assert len(kept) == 1
    assert (kept[0] / "notes" / "hers.md").read_text() == "written by CoS\n"
    assert (kept[0] / "edited.md").read_text() == "her edit\n"
    assert not (kept[0] / "shared.md").exists()
    assert (old / "notes" / "hers.md").is_file()


def test_master_key_is_withheld_once_cos_has_its_own():
    env = COMPOSE["services"]["cos-agent-a"]["environment"]
    (line,) = [e for e in env if e.startswith("MINIMOI_MODEL_GATEWAY_KEY=")]
    assert line.startswith("MINIMOI_MODEL_GATEWAY_KEY=${COS_AGENT_MASTER_KEY-${MINIMOI_MODEL_GATEWAY_KEY:?")


def _apply(tmp_path, key_text, master, **extra):
    script = (REPO / "docker/cos-agent-a/apply-config.sh").read_text()
    shutil.copy(REPO / "docker/cos-agent-a/openclaw.json", tmp_path)
    (tmp_path / "AGENTS.md").write_text("# policy")
    script = script.replace("PINNED_CONFIG=/opt/minimoi/cos-agent-a/openclaw.json", f"PINNED_CONFIG={tmp_path}/openclaw.json")
    script = script.replace("PINNED_POLICY=/opt/minimoi/cos-agent-a/AGENTS.md", f"PINNED_POLICY={tmp_path}/AGENTS.md")
    script = script.replace("/opt/minimoi/cos-agent-a/plan-access.cjs", str(REPO / "docker/cos-agent-a/plan-access.cjs"))
    (tmp_path / "apply.sh").write_text(script)
    keyfile = tmp_path / "key"
    if key_text is not None:
        keyfile.write_text(key_text)
    env = {"PATH": os.environ["PATH"], "OPENCLAW_CONFIG_PATH": str(tmp_path / "state/openclaw.json"),
           "COS_GATEWAY_KEY_FILE": str(keyfile), **extra}
    if master is not None:
        env["MINIMOI_MODEL_GATEWAY_KEY"] = master
    return subprocess.run(["sh", str(tmp_path / "apply.sh"), "sh", "-c", 'printf %s "$MINIMOI_MODEL_GATEWAY_KEY"'],
                          env=env, capture_output=True, text=True)


def test_apply_config_prefers_cos_own_key(tmp_path):
    got = _apply(tmp_path, "sk-cosownkey0123456789\n", "")
    assert got.returncode == 0 and got.stdout == "sk-cosownkey0123456789"
    assert "CoS's own capped key" in got.stderr and "sk-" not in got.stderr


def test_apply_config_falls_back_to_master_and_refuses_bad_or_no_key(tmp_path):
    got = _apply(tmp_path, None, "sk-mastermaster0123456")
    assert got.returncode == 0 and got.stdout == "sk-mastermaster0123456" and "master" in got.stderr
    assert _apply(tmp_path, "not-a-key", "sk-mastermaster0123456").returncode == 1
    assert _apply(tmp_path, None, "").returncode == 1


@pytest.mark.parametrize("key_file,env_key,capped,said", [
    ("sk-cosownkey0123456789\n", "sk-mastermaster0123456", None, "CoS's own capped key (key file)"),
    ("sk-cosownkey0123456789\n", "sk-otherownkey01234567", "1", "CoS's own capped key (key file)"),
    ("sk-mastermaster0123456\n", "sk-mastermaster0123456", None, "master (the CoS key file holds the same key)"),
    (None, "sk-cosownkey0123456789", "1", "CoS's own capped key (setting COS_MODEL_GATEWAY_KEY)"),
    (None, "sk-mastermaster0123456", None, "master (no CoS key file, no COS_MODEL_GATEWAY_KEY)"),
    (None, "sk-mastermaster0123456", "0", "master (no CoS key file, no COS_MODEL_GATEWAY_KEY)"),
])
def test_the_start_log_names_where_her_key_comes_from_and_never_the_key(tmp_path, key_file, env_key, capped, said):
    got = _apply(tmp_path, key_file, env_key, **({} if capped is None else {"COS_GATEWAY_KEY_CAPPED": capped}))
    assert got.returncode == 0 and got.stdout == (key_file or env_key).strip()
    assert [line for line in got.stderr.splitlines() if "gateway key" in line] == [f"cos-agent-a: gateway key: {said}"]
    assert "sk-" not in got.stderr


def test_cos_prod_script_parses_and_never_prints_the_key():
    path = REPO / "scripts/operations/cos_prod.sh"
    subprocess.run(["bash", "-n", str(path)], check=True)
    text = path.read_text()
    assert "echo \"$out\"" not in text and "cat \"$KEY_FILE\"\n" not in text
    assert '"$ROOT/scripts/deploy_scoped_release.sh" "$tag" cos-agent-a' in text


def test_cos_loads_only_its_allowed_plugins_and_no_paired_node_tools():
    import json
    config = json.loads((REPO / "docker/cos-agent-a/openclaw.json").read_text())
    allow = config["plugins"]["allow"]
    # cos-github was added after this test; cos-bound replaces cos-actions (F2 step 5) and cos-board (F2 M2, the
    # Board key no longer lives in the agent).
    assert set(allow) == {"memory-core", "anthropic", "xai", "openai", "cos-bounded-search", "mc-cutoff-delivery",
                          "cos-bound", "cos-github", "skill-workshop"}         # the last one proposes only (section 21)
    assert "cos-actions" not in allow and "cos-board" not in allow
    for stock in ("file-transfer", "device-pair", "linux-node", "browser", "canvas", "cua-computer", "github"):
        assert stock not in allow


def test_757_a_picture_is_handed_to_her_at_a_path_her_image_tool_opens(tmp_path):
    """#757: OpenClaw's image tool opens a local file only under the agent's workspace (or its state media/tmp roots).
    The path her turn names for a picture must lie inside her workspace, on a read-only mount of the same inbox."""
    import json as _json
    from domains.cos.files import CosFiles
    config = _json.loads((REPO / "docker/cos-agent-a/openclaw.json").read_text())
    workspace = config["agents"]["entries"]["cos-agent-a"]["workspace"].rstrip("/") + "/"
    env = dict(e.split("=", 1) for e in COMPOSE["services"]["cos-scheduler"]["environment"] if isinstance(e, str) and "=" in e)
    agent_inbox = env["COS_AGENT_INBOX"]
    assert agent_inbox.startswith(workspace)
    mounts = {c: (s, ro) for s, c, ro in _mounts("cos-agent-a")}
    assert mounts[agent_inbox] == ("/opt/minimoi/cos/inbox", True)
    inbox, outbox = tmp_path / "in", tmp_path / "out"
    inbox.mkdir(), outbox.mkdir()
    files = CosFiles(inbox, outbox, agent_inbox, "/minimoi/cos/outbox")
    meta = files.save_upload("screenshot.png", b"\x89PNG\r\n\x1a\nfake")
    turn = files.compose_turn("What does this show?", [meta["file_id"]])
    assert f"at {agent_inbox}/{meta['file_id']}/screenshot.png" in turn and "view_image" in turn


def _bind_check(root, sources, cos_sources=()):
    """The release script's own bind source check, with compose standing in as lists of sources."""
    script = (REPO / "scripts/operations/deploy_scoped_release.sh").read_text()
    block = script[script.index("# ---- bind source check: begin"):script.index("# ---- bind source check: end")]
    volumes = lambda paths: {"volumes": [{"type": "bind", "source": str(p)} for p in paths]
                             + [{"type": "volume", "source": "state"}]}
    config = {"services": {"other": volumes(sources), "cos-agent-a": volumes(cos_sources)}}
    run = ('set -euo pipefail\n' + block + '\nfake(){ printf "%s" "$CONFIG"; }\nCOMPOSE=(fake)\n'
           'bind_source_check "$1"')
    return subprocess.run(["bash", "-c", run, "x", str(root)], capture_output=True, text=True,
                          env={**os.environ, "CONFIG": json.dumps(config)})


@pytest.fixture
def host(tmp_path):
    root = tmp_path.resolve() / "minimoi"
    for folder in ("data/guild/mc-evidence", "data/curator", "docs/specs", "elsewhere"):
        (root / folder).mkdir(parents=True)
    return root


def test_bind_check_passes_real_paths_and_makes_a_missing_evidence_folder(host):
    new = host / "data/guild/mc-agent-evidence"
    run = _bind_check(host, [host / "data/curator", host / "docs/specs"], [host / "data", new])
    assert run.returncode == 0, run.stderr
    assert new.is_dir() and new.stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize("link", ["data/guild/mc-evidence", "data/guild", "data/curator", "docs/specs"])
def test_bind_check_refuses_a_link_at_a_source_or_above_it(host, link):
    target = host / link
    target.rename(host / "moved-away")
    target.symlink_to(host / "elsewhere")
    source = host / ("data/guild/mc-evidence" if link == "data/guild" else link)
    run = _bind_check(host, [source])
    assert run.returncode == 3 and "is a link" in run.stderr, (run.returncode, run.stderr)


def test_bind_check_refuses_a_cos_source_docker_would_have_to_make(host):
    run = _bind_check(host, [], [host / "data/mc-lessons"])
    assert run.returncode == 1 and "is missing" in run.stderr and not (host / "data/mc-lessons").exists()


def test_bind_check_fails_when_compose_gives_no_config(host):
    script = (REPO / "scripts/operations/deploy_scoped_release.sh").read_text()
    block = script[script.index("# ---- bind source check: begin"):script.index("# ---- bind source check: end")]
    run = subprocess.run(["bash", "-c", "set -euo pipefail\n" + block + '\nCOMPOSE=(false)\nbind_source_check "$1"',
                          "x", str(host)], capture_output=True)
    assert run.returncode not in (0, 3)


def test_the_release_checks_after_stopping_cos_and_before_starting_anything():
    script = (REPO / "scripts/operations/deploy_scoped_release.sh").read_text()
    steps = [script.index(s) for s in ("\n  snapshot_agent_a_volumes\n", '\n  bind_source_check "${MINIMOI_ROOT',
                                       '\n"${COMPOSE[@]}" up -d --no-deps --remove-orphans')]
    assert steps == sorted(steps)


@pytest.mark.parametrize("mounts,refused", [
    ("/minimoi/data\n/minimoi/docs", True), ("/minimoi/data\n/minimoi/data/guild", False), ("", False)])
def test_manual_deploy_waits_until_cos_has_the_current_mounts(mounts, refused):
    script = (REPO / "scripts/deploy.sh").read_text()
    block = script[script.index('cos_mounts="$('):script.index("aws ecr get-login-password")]
    run = subprocess.run(["bash", "-c", f'set -euo pipefail\ndocker(){{ printf "{mounts}"; }}\n{block}'],
                         capture_output=True, text=True)
    assert (run.returncode != 0) is refused
