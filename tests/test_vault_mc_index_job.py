"""scripts/operations/vault_mc_index.sh: MC's Vault index job comes from the release (#848). Stub docker and crontab, temporary
folders; the stub docker runs the script's own Python against this repository, as the portal image would."""
from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts/operations/vault_mc_index.sh"
# As recorded on the host on 28 Nov 2026 (shortened: the same job, rules and marker).
BY_HAND = ("7,22,37,52 * * * * /usr/bin/env -i PATH=/usr/bin /bin/bash -c 'docker run --rm img python -m core.memory_index.mc_index build "
           "--rules /vault-mc/rules.mc.json --private /vault-mc/career_filter.private.json --require-private' >> /x.log 2>&1 "
           "# minimoi-vault-mc-index-594")
OTHERS = ["0 2 * * * /opt/minimoi/scripts/backup_local.sh >> /opt/minimoi/logs/backup.log 2>&1",
          "*/15 * * * * /usr/bin/python3 /opt/minimoi/vault-tools/x/vault_apply.py run --execute # minimoi-vault-apply-20261018",
          "CRON_TZ=America/Chicago", "7-59/15 0-5 * * * /usr/bin/python3 vault_apply.py seed --execute # minimoi-vault-meaning-seed"]
OPEN = (REPO / "config/vault/career_filter.default.json").read_text()
LIMITED = (REPO / "config/vault/career_filter.restricted.json").read_text()
EMPTY_PRIVATE = '{"schema": "minimoi.career-filter.v1", "terms": []}'

DOCKER = """#!{python}
import os, subprocess, sys
a = sys.argv[1:]
with open(os.environ["CALLS"], "a") as f: f.write(" ".join(a).replace("\\n", " ") + "\\n")
if a[0] == "inspect": print("sha256:portal"); sys.exit(0)
if os.environ.get("DOCKER_FAIL"): sys.exit(125)
rest = a[a.index("python") + 1:]
if rest[0] == "-m": sys.exit(0)
rules = [m.split(":")[0] for m in a if m.endswith(":/rules.json:ro")]
rest = [r.replace("/vault-mc/", os.environ["MINIMOI_ROOT"] + "/vault-mc/").replace("/rules.json", (rules or [""])[0]) for r in rest]
sys.exit(subprocess.run([sys.executable, *rest], cwd={repo!r}, env={{**os.environ, "PYTHONPATH": {repo!r}}}).returncode)
"""
CRONTAB = """#!/bin/bash
if [[ "$1" == -l ]]; then
  [[ -z "${CRONTAB_UNREADABLE:-}" ]] || { echo "permission denied" >&2; exit 1; }
  [[ -f "$TAB" ]] || { echo "no crontab for root" >&2; exit 1; }
  cat "$TAB"; exit
fi
[[ -z "${CRONTAB_READONLY:-}" || "$1" != - ]] || { cat > /dev/null; exit 1; }
[[ -z "${CRONTAB_MANGLES:-}" || "$1" != - ]] || { cat > /dev/null; echo "0 0 * * * /half" > "$TAB"; exit 1; }
[[ -z "${CRONTAB_BROKEN:-}" ]] || { echo "0 0 * * * /half" > "$TAB"; exit 1; }
if [[ "$1" == - ]]; then cat > "$TAB.new"; else cat "$1" > "$TAB.new"; fi
mv "$TAB.new" "$TAB"
"""


class Host:
    def __init__(self, tmp: Path):
        self.root, self.etc, self.tab, self.calls = tmp / "opt", tmp / "etc", tmp / "crontab", tmp / "calls"
        stubs = tmp / "bin"
        stubs.mkdir()
        self.root.mkdir()
        self.calls.write_text("")
        for name, body in (("docker", DOCKER.format(python=sys.executable, repo=str(REPO))), ("crontab", CRONTAB)):
            (stubs / name).write_text(body)
            (stubs / name).chmod(0o755)
        self.env = {**os.environ, "VAULT_MC_TEST_PATH": str(stubs), "MINIMOI_ROOT": str(self.root), "MINIMOI_ETC": str(self.etc),
                    "TAB": str(self.tab), "CALLS": str(self.calls), "VAULT_MC_NEXT_RULES": str(REPO / "config/vault/career_filter.default.json")}
        self.vmc = self.root / "vault-mc"
        self.cron = self.etc / "cron.d/minimoi-vault-mc-index"

    def activated(self, rules=OPEN, private=EMPTY_PRIVATE, by_hand=True):
        """Production as it is: folders, the two rules files and the line in root's crontab."""
        (self.vmc / "index").mkdir(parents=True)
        for name, text in (("rules.mc.json", rules), ("career_filter.private.json", private)):
            (self.vmc / name).write_text(text)
            (self.vmc / name).chmod(0o600)
        self.tab.write_text("\n".join([*OTHERS[:2], *([BY_HAND] if by_hand else []), *OTHERS[2:]]) + "\n")
        return self

    def do(self, action, **env):
        return subprocess.run(["/bin/bash", str(SCRIPT), action], env={**self.env, **env}, capture_output=True, text=True)

    def published(self, digest):
        con = sqlite3.connect(self.vmc / "index/memory-mc.sqlite")
        con.execute("CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        con.execute("INSERT INTO meta VALUES('career_filter_digest', ?)", (digest,))
        con.commit()
        con.close()


@pytest.fixture
def host(tmp_path):
    return Host(tmp_path)


def release_digest():
    from core.memory_index import career_filter
    return career_filter.load().digest


def test_install_takes_over_the_line_made_by_hand_and_touches_no_other(host):
    host.activated()
    before = host.tab.read_text()
    done = host.do("install")
    assert done.returncode == 0, done.stdout + done.stderr
    assert host.tab.read_text().splitlines() == OTHERS
    lines = host.cron.read_text().splitlines()
    assert lines[1] == ("7,22,37,52 * * * * root /opt/minimoi/scripts/vault_mc_index.sh run "
                        ">> /opt/minimoi/logs/vault_mc_index.log 2>&1") and len(lines) == 2
    assert host.cron.stat().st_mode & 0o777 == 0o644
    copies = list(host.vmc.glob("root-crontab.before-*"))
    assert len(copies) == 1 and copies[0].read_text() == before and copies[0].stat().st_mode & 0o077 == 0
    # the hand-edited rules are no longer read, so they no longer sit where someone would edit them
    assert not (host.vmc / "rules.mc.json").exists() and (host.vmc / "rules.mc.json.retired").read_text() == OPEN
    again = host.do("install")
    assert again.returncode == 0 and host.tab.read_text().splitlines() == OTHERS
    assert len(list(host.vmc.glob("root-crontab.before-*"))) == 1


@pytest.mark.parametrize("rules", [LIMITED, OPEN.replace('"exclude_providers": []', '"exclude_providers": ["minimoi-cos"]')])
def test_a_release_never_opens_what_the_host_still_limits(host, rules):
    host.activated(rules=rules)
    before = host.tab.read_text()
    done = host.do("install")
    assert done.returncode == 4 and "the old schedule stays" in done.stdout
    assert host.tab.read_text() == before and not host.cron.exists() and (host.vmc / "rules.mc.json").read_text() == rules


def test_a_host_that_matches_the_running_release_is_not_opened_by_a_looser_new_one(host, tmp_path):
    """The deploy installs this before it starts the new image, so the new release's rules are compared too."""
    host.activated()
    (tmp_path / "next.json").write_text(LIMITED)                        # any difference refuses, in either direction
    for rules in (tmp_path / "next.json", tmp_path / "missing.json"):
        before = host.tab.read_text()
        done = host.do("install", VAULT_MC_NEXT_RULES=str(rules))
        assert done.returncode in (1, 4) and "the old schedule stays" in done.stdout
        assert host.tab.read_text() == before and not host.cron.exists() and (host.vmc / "rules.mc.json").exists()


@pytest.mark.parametrize("line", [BY_HAND.replace("--rules /", "--rules=/"), BY_HAND.replace("rules.mc.json", "other.json"),
                                  BY_HAND.replace("--rules /vault-mc/rules.mc.json ", ""), BY_HAND + "\n" + BY_HAND.replace("7,22", "8,23")])
def test_a_line_it_does_not_know_is_left_to_a_person_and_stays_the_only_schedule(host, line):
    host.activated(rules=LIMITED)
    host.tab.write_text(host.tab.read_text().replace(BY_HAND, line))
    host.cron.parent.mkdir(parents=True)
    host.cron.write_text("left by an interrupted takeover")
    before = host.tab.read_text()
    assert host.do("install").returncode == 4
    assert host.tab.read_text() == before and not host.cron.exists() and (host.vmc / "rules.mc.json").exists()


def test_a_rules_file_whose_line_is_gone_is_compared_too(host):
    host.activated(rules=LIMITED, by_hand=False)
    done = host.do("install")
    assert done.returncode == 4 and "nothing was changed" in done.stdout
    assert not host.cron.exists() and (host.vmc / "rules.mc.json").exists()
    (host.vmc / "rules.mc.json").write_text(OPEN)
    assert host.do("install").returncode == 0
    assert host.cron.exists() and not (host.vmc / "rules.mc.json").exists() and (host.vmc / "rules.mc.json.retired").exists()


def test_a_crontab_that_cannot_be_put_back_is_said_and_the_index_keeps_its_schedule(host):
    host.activated()
    done = host.do("install", CRONTAB_BROKEN="1")
    assert done.returncode == 1 and "not as it was" in done.stdout and "stays" not in done.stdout and host.cron.exists()


def test_the_private_file_still_limits_and_does_not_block_the_takeover(host):
    host.activated(private='{"schema": "minimoi.career-filter.v1", "exclude_providers": ["minimoi-cos"]}')
    assert host.do("install").returncode == 0
    host.published(release_digest())
    done = host.do("status")
    assert done.returncode == 1 and "current: no" in done.stdout         # the private limit asks for a rebuild


@pytest.mark.parametrize("env,code", [({"DOCKER_FAIL": "1"}, 1), ({"CRONTAB_UNREADABLE": "1"}, 1), ({"CRONTAB_READONLY": "1"}, 1), ({"CRONTAB_MANGLES": "1"}, 1)])
def test_a_failure_leaves_the_old_schedule_as_the_only_one(host, env, code):
    host.activated()
    before = host.tab.read_text()
    assert host.do("install", **env).returncode == code
    assert host.tab.read_text() == before and not host.cron.exists() and (host.vmc / "rules.mc.json").exists()


def test_a_missing_private_file_is_never_replaced_by_an_empty_one(host):
    host.activated()
    (host.vmc / "career_filter.private.json").unlink()
    before = host.tab.read_text()
    for action in ("install", "setup"):
        assert host.do(action).returncode == 4
        assert not (host.vmc / "career_filter.private.json").exists() and host.tab.read_text() == before


def test_a_host_without_the_index_is_left_alone_and_setup_makes_a_new_one(host):
    assert host.do("install").returncode == 3 and not host.vmc.exists() and not host.cron.exists()
    done = host.do("setup")
    assert done.returncode == 0, done.stdout + done.stderr
    private = host.vmc / "career_filter.private.json"
    assert private.stat().st_mode & 0o777 == 0o600 and (host.vmc / "memory-ask").is_dir() and host.cron.exists()
    private.write_text('{"schema": "minimoi.career-filter.v1", "terms": ["kept"]}')
    assert host.do("setup").returncode == 0 and "kept" in private.read_text()


def test_run_reads_the_rules_of_the_running_release(host):
    host.activated(by_hand=False)
    assert host.do("run").returncode == 0
    call = host.calls.read_text().splitlines()[-1]
    assert "sha256:portal python -m core.memory_index.mc_index build" in call and "--rules" not in call
    assert "--private /vault-mc/career_filter.private.json --require-private" in call
    for guard in ("--read-only", "--cap-drop ALL", "no-new-privileges:true", "--network minimoi-vault-embed", "/vault:ro"):
        assert guard in call


def test_status_says_whether_the_published_index_has_this_releases_rules(host):
    host.activated()
    assert "still has a line made by hand" in host.do("status").stdout
    host.do("install")
    host.published(release_digest())
    done = host.do("status")
    assert done.returncode == 0 and "current: yes" in done.stdout and release_digest()[:12] in done.stdout


def test_the_deploy_ships_the_script_and_reports_what_install_did(tmp_path):
    entries = json.loads((REPO / "config/host_scripts.json").read_text())["entries"]
    entry = next(e for e in entries if e["repo"] == "scripts/operations/vault_mc_index.sh")
    assert entry["ship"] and entry["host"] == "/opt/minimoi/scripts/vault_mc_index.sh" and entry["mode"] == "0755"
    rules = next(e for e in entries if e["repo"] == "config/vault/career_filter.default.json")
    assert rules["ship"] and f'NEXT_RULES="${{VAULT_MC_NEXT_RULES:-{rules["host"]}}}"' in SCRIPT.read_text()
    spec = importlib.util.spec_from_file_location("parity_vmi", REPO / "scripts/operations/host_script_parity.py")
    parity = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(parity)
    assert parity.VAULT_MC_INDEX == entry["host"]
    stub = tmp_path / "s.sh"
    assert parity.install_vault_mc_index(str(stub)) == "not_shipped"
    for code, word in ((0, "installed"), (3, "not_set_up"), (4, "refused"), (1, "failed")):
        stub.write_text(f"exit {code}\n")
        assert parity.install_vault_mc_index(str(stub)) == word
