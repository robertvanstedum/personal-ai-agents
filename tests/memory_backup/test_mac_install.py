"""scripts/vault/mac_install.py: the Mac's Vault jobs from one command (#848). A stand-in launchctl keeps its state in a folder;
every path is temporary, so no real job, Vault or launchd is touched."""
from __future__ import annotations

import importlib.util
import json
import os
import plistlib
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("mac_install", REPO / "scripts/vault/mac_install.py")
M = importlib.util.module_from_spec(spec)
spec.loader.exec_module(M)
COMMIT = "a" * 40
LAUNCHCTL = """#!/bin/bash
# loaded/<label> = loaded; running/<label> = running now; refuse/<label> = its NEW launchd file does not load
S="{state}"; echo "$*" >> "$S/calls"
case "$1" in
  print) l="${{2##*/}}"; [ -e "$S/loaded/$l" ] || exit 113
         if [ -e "$S/running/$l" ]; then printf '\\tstate = running\\n'; else printf '\\tstate = not running\\n'; fi ;;
  bootout) rm -f "$S/loaded/${{2##*/}}" ;;
  bootstrap) l="$(basename "$3" .plist)"; if [ -e "$S/refuse/$l" ] && grep -q vault-mac "$3"; then exit 5; fi; touch "$S/loaded/$l" ;;
esac
"""


class Mac:
    def __init__(self, tmp: Path, monkeypatch):
        self.tmp, self.home, self.agents, self.state = tmp, tmp / "vault-mac", tmp / "agents", tmp / "state"
        for d in (self.agents, *(self.state / n for n in ("loaded", "running", "refuse"))):
            d.mkdir(parents=True)
        stub = tmp / "launchctl"
        stub.write_text(LAUNCHCTL.format(state=self.state))
        stub.chmod(0o755)
        monkeypatch.setenv("LAUNCHCTL", str(stub))
        monkeypatch.setattr(M.R, "dependency_receipt", lambda py: {"python": "test", "packages": {}})
        monkeypatch.setattr(M.time, "sleep", lambda s: None)
        age = tmp / "age"
        age.write_text("")
        age.chmod(0o755)
        self.profile = {"python": sys.executable, "shelf_root": str(tmp / "shelf"), "inbox_root": str(tmp / "inbox"),
                        "jobs_root": str(tmp / "jobs"), "logs_root": str(tmp / "logs"), "ask_registry": str(tmp / "ask.json"),
                        "age_bin": str(age), "age_version": "v1.3.2", "backup_dest": "s3://example/vault",
                        "public_recipient": "age1" + "q" * 58, "launch_agents": str(self.agents),
                        "mc_pull_identity": "keychain:example/age-identity"}
        (tmp / "shelf/sessions-raw/one").mkdir(parents=True)
        (tmp / "jobs").mkdir()

    def own_profile(self):
        self.home.mkdir(exist_ok=True)
        (self.home / "profile.json").write_text(json.dumps(self.profile))
        return self

    def hand_made(self):
        """This Mac on 8 Dec 2026: jobs from an older pin, and a backup and a watchdog installed another way."""
        pin = self.tmp / "older/runtime" / ("b" * 64)
        (pin / "config").mkdir(parents=True)
        (pin / "config/runtime.json").write_text(json.dumps(self.profile))
        for job in M.LABELS:
            if job == "cos_pull":
                continue
            program = {"backup": ["python3", "/elsewhere/backup_external.py", "--execute"],
                       "watchdog": ["python3", "/elsewhere/watchdog.py"],
                       "ask": ["python3", "-m", "core.memory_ask.service"]}.get(job, ["python3", f"{pin}/scripts/{job}.py"])
            self.plist(job).write_bytes(plistlib.dumps({"Label": M.LABELS[job], "ProgramArguments": program, "WorkingDirectory": str(pin)}))
            (self.state / "loaded" / M.LABELS[job]).touch()
        (self.state / "running" / M.LABELS["ask"]).touch()          # a service: always running, never a reason to stop
        return self

    def plist(self, job):
        return self.agents / f"{M.LABELS[job]}.plist"

    def files(self):
        return {p.name: p.read_bytes() for p in self.agents.iterdir()}

    def loaded(self):
        return {p.name for p in (self.state / "loaded").iterdir()}

    def do(self, *args):
        return M.main([*args, "--commit", COMMIT, "--home", str(self.home), "--agents", str(self.agents)])


@pytest.fixture
def mac(tmp_path, monkeypatch):
    yield Mac(tmp_path, monkeypatch)
    for d in sorted(tmp_path.rglob("*")):                           # the pins are read-only; let pytest remove them
        if d.is_dir() and not d.is_symlink():
            d.chmod(0o700)


def test_apply_moves_the_hand_made_setup_and_undo_puts_it_back_exactly(mac, capsys):
    mac.hand_made()
    files, loaded = mac.files(), mac.loaded()
    assert mac.do("apply") == 2 and "--keep backup" in capsys.readouterr().out
    assert mac.files() == files and not mac.home.exists()           # refused before any change
    assert mac.do("apply", "--keep", "backup", "--replace", "watchdog") == 0
    out = capsys.readouterr().out
    assert "installed 7 jobs" in out and "intact" in out and "started the first canary run" in out
    assert mac.files()[mac.plist("backup").name] == files[mac.plist("backup").name]
    pins = {M.installed_pin(mac.plist(j)) for j in M.LABELS if j not in ("backup", "cos_pull")}
    assert len(pins) == 1 and str(mac.home) in str(pins.pop())
    assert json.loads((mac.home / "profile.json").read_text())["keep_jobs"] == "backup"
    assert mac.loaded() == loaded
    calls = (mac.state / "calls").read_text()
    assert "bootout" in calls and f"bootout gui/{os.getuid()}/{M.LABELS['backup']}" not in calls
    assert mac.do("apply") == 0                                     # the second time, the choices are remembered
    assert mac.do("undo") == 0 and mac.do("undo") == 0
    assert mac.files() == files and mac.loaded() == loaded and mac.do("undo") == 2


def test_plan_and_verify_write_nothing(mac):
    mac.hand_made()
    before = sorted(str(p) for p in mac.tmp.rglob("*") if p.name != "calls")
    assert mac.do("plan") == 2 and mac.do("plan", "--keep", "backup", "--replace", "watchdog") == 0 and mac.do("verify") == 2
    assert sorted(str(p) for p in mac.tmp.rglob("*") if p.name != "calls") == before


@pytest.mark.parametrize("bad", ["canary", "watchdog"])
def test_one_job_that_does_not_load_puts_every_job_back(mac, bad, capsys):
    mac.hand_made()
    files, loaded = mac.files(), mac.loaded()
    (mac.state / "refuse" / M.LABELS[bad]).touch()
    with pytest.raises(SystemExit) as stop:
        mac.do("apply", "--keep", "backup", "--replace", "watchdog")
    assert stop.value.code == 1 and "every job was put back as it was" in capsys.readouterr().out
    assert mac.files() == files and mac.loaded() == loaded and not (mac.home / M.RECORD).exists()


@pytest.mark.parametrize("fails", [False, True])
def test_a_job_that_was_switched_off_is_off_again_after_undo_or_a_failure(mac, fails, capsys):
    mac.hand_made()
    (mac.state / "loaded" / M.LABELS["mc_pull"]).unlink()
    files, loaded = mac.files(), mac.loaded()
    mac.do("plan", "--keep", "backup", "--replace", "watchdog")
    assert "turn on mc_pull" in capsys.readouterr().out
    if fails:
        (mac.state / "refuse" / M.LABELS["watchdog"]).touch()
        with pytest.raises(SystemExit):
            mac.do("apply", "--keep", "backup", "--replace", "watchdog")
    else:
        assert mac.do("apply", "--keep", "backup", "--replace", "watchdog") == 0 and M.LABELS["mc_pull"] in mac.loaded()
        assert mac.do("undo") == 0
    assert mac.files() == files and mac.loaded() == loaded


def test_a_loaded_job_whose_file_is_gone_stops_apply_and_undo(mac, capsys):
    """It could not be put back, so nothing is touched."""
    mac.hand_made()
    kept = mac.plist("sync").read_bytes()
    for action in (("apply", "--keep", "backup", "--replace", "watchdog"), ("undo",)):
        mac.plist("sync").unlink()
        files, loaded = mac.files(), mac.loaded()
        assert mac.do(*action) != 0 and "launchd file is gone" in "".join(capsys.readouterr())
        assert mac.files() == files and mac.loaded() == loaded
        mac.plist("sync").write_bytes(kept)
        if action[0] == "apply":
            assert mac.do(*action) == 0
            kept = mac.plist("sync").read_bytes()
    assert mac.do("undo") == 0


def test_a_running_job_is_never_interrupted(mac, capsys):
    mac.hand_made()
    files = mac.files()
    (mac.state / "running" / M.LABELS["sync"]).touch()
    assert mac.do("apply", "--keep", "backup", "--replace", "watchdog") == 2
    assert "sync: running now" in capsys.readouterr().out and mac.files() == files
    (mac.state / "running" / M.LABELS["sync"]).unlink()
    assert mac.do("apply", "--keep", "backup", "--replace", "watchdog") == 0
    (mac.state / "running" / M.LABELS["index"]).touch()
    assert mac.do("undo") == 2


def test_a_new_mac_needs_a_profile_and_its_vault_back_first(mac, capsys):
    assert mac.do("apply") == 2 and "no profile" in capsys.readouterr().out
    mac.own_profile()
    (mac.tmp / "shelf/sessions-raw/one").rmdir()
    assert mac.do("apply") == 2 and "restore it first" in capsys.readouterr().out and mac.files() == {}
    assert mac.do("apply", "--new-vault") == 0
    assert set(mac.files()) == {mac.plist(j).name for j in M.LABELS if j != "cos_pull"}      # no identity named: no such job


def test_the_watchdog_list_leaves_out_other_tools_that_never_ran_here(mac):
    mac.own_profile()

    def watched():
        release = Path(json.loads((mac.home / M.RECORD).read_text())["release"])
        rows = json.loads(next(release.glob("runtime/*/config/scheduled_jobs.json")).read_text())["jobs"]
        return {r["id"] for r in rows if r["host"] == "mac" and not r.get("retired")}

    assert mac.do("apply") == 0
    assert "canary-emit" in watched() and "vault-backup" in watched()
    assert not watched() & {"rooms-production-codex", "vault-cos-pull"}
    trace = mac.tmp / "jobs/rooms-production-codex.json"
    trace.write_text("{}")
    mac.do("apply")
    assert "rooms-production-codex" in watched()
    trace.unlink()                                                  # gone quiet is what a watchdog is for: it stays on the list
    mac.do("apply")
    assert "rooms-production-codex" in watched()


def test_verify_notices_a_changed_job_an_unloaded_job_and_changed_code(mac, capsys):
    mac.own_profile()
    assert mac.do("apply") == 0
    capsys.readouterr()
    (mac.state / "loaded" / M.LABELS["canary"]).unlink()
    mac.plist("sync").write_bytes(b"edited")
    pin = M.installed_pin(mac.plist("index"))
    (pin / "core/jobs/judge.py").chmod(0o600)
    (pin / "core/jobs/judge.py").write_text("# edited")
    assert mac.do("verify") == 1
    out = capsys.readouterr().out
    assert "canary-emit: not loaded" in out and "vault-sync: its launchd file was changed" in out and "pinned code changed or missing: 1" in out
    assert mac.do("undo") == 2                                      # someone's edit is not thrown away


def test_the_pin_holds_every_file_the_jobs_code_opens_beside_itself(mac):
    """embedder_probe.json was missing from a fresh pin, so the index job would have refused to embed."""
    mac.own_profile()
    assert mac.do("apply") == 0
    pin = M.installed_pin(mac.plist("index"))
    for root in M.R.ROOTS:
        for path in (REPO / root).iterdir():
            if path.is_file() and path.suffix != ".pyc":
                assert (pin / root / path.name).is_file(), f"{root}/{path.name}"
    code = "from core.memory_index import embedder as e; assert e.load_probe()[0]"
    subprocess.run([sys.executable, "-B", "-c", code], cwd=pin, env={**os.environ, "PYTHONPATH": str(pin)}, check=True)


def test_the_launcher_exports_the_named_commit_and_refuses_an_unmerged_one(tmp_path):
    """mac_install.sh, on a small repository of its own: the checkout's branch and files do not matter, and stay as they are."""
    repo = tmp_path / "repo"
    (repo / "scripts/vault").mkdir(parents=True)
    for d in ("core", "utils", "config"):
        (repo / d).mkdir()
        (repo / d / "x").write_text("")
    (repo / "requirements-vault.txt").write_text("")
    (repo / "scripts/vault/mac_install.py").write_text("import sys; print('merged', *sys.argv[1:])")

    def git(*args):
        return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.test", *args],
                              check=True, capture_output=True, text=True).stdout.strip()

    git("init", "-q")
    git("add", ".")
    git("commit", "-qm", "merged")
    merged = git("rev-parse", "HEAD")
    git("update-ref", "refs/remotes/origin/main", merged)
    (repo / "scripts/vault/mac_install.py").write_text("print('not merged')")
    git("commit", "-qam", "not merged")

    def launch(**env):
        base = {k: v for k, v in os.environ.items() if not k.startswith(("MINIMOI_", "GIT_"))}
        return subprocess.run(["/bin/bash", "-s", "--", "plan"], input=(REPO / "scripts/vault/mac_install.sh").read_text(), cwd=repo,
                              env={**base, "TMPDIR": str(tmp_path), **env}, capture_output=True, text=True)

    done = launch()
    assert done.stdout.strip() == f"merged plan --commit {merged}", done.stderr
    assert launch(MINIMOI_REF="HEAD").returncode == 2
    assert "not merged" in launch(MINIMOI_REF="HEAD", MINIMOI_UNMERGED="1").stdout
    assert git("status", "--porcelain") == "" and not list(tmp_path.glob("minimoi-vault-src.*"))
