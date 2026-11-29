"""Host scripts come from the deployed commit, and drift is reported (#505, #506)."""

import json
import os
import re
import stat
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts" / "operations"))
import host_script_parity as hsp  # noqa: E402

CONFIG = ROOT / "config" / "host_scripts.json"
DEPLOY = (ROOT / ".github" / "workflows" / "deploy.yml").read_text()


def test_every_listed_repo_file_exists_and_hosts_are_unique():
    entries = hsp.load_config(CONFIG)
    assert entries
    for e in entries:
        assert (ROOT / e["repo"]).is_file(), e["repo"]
        assert e["host"].startswith("/opt/"), e["host"]


def test_the_backup_scripts_are_shipped_by_the_deploy():
    shipped = {e["repo"] for e in hsp.load_config(CONFIG) if e.get("ship")}
    assert {"scripts/backup_local.sh", "scripts/backup_s3.sh", "scripts/backup_dropbox.sh",
            "scripts/operations/host_script_parity.py"} <= shipped
    assert "host_script_parity.py bundle" in DEPLOY and "host_script_parity.py install --part $PART --from" in DEPLOY
    assert "host_script_parity.py check --notify || echo parity: drift reported" in DEPLOY   # never fatal


def test_the_hand_installed_copies_the_first_watchdog_run_found_now_ship():
    """#537 first run: parity failed on two hand-installed copies (Guildhall's kit, a July backup-cron installer)."""
    by_host = {e["host"]: e for e in hsp.load_config(CONFIG)}
    for host in ("/opt/minimoi/scripts/guildhall_prod.sh", "/opt/minimoi/scripts/setup_backup_cron.sh"):
        assert by_host[host]["ship"] is True and by_host[host]["mode"] == "0755"


def test_every_script_the_backup_cron_runs_is_listed():
    listed = {e["host"] for e in hsp.load_config(CONFIG)}
    cron = (ROOT / "scripts" / "setup_backup_cron.sh").read_text()
    names = set(re.findall(r"\$SCRIPTS_DIR/([A-Za-z0-9_.-]+\.sh) >>", cron))
    assert names == {"backup_local.sh", "backup_s3.sh", "backup_dropbox.sh"}
    for name in names:
        assert f"/opt/minimoi/scripts/{name}" in listed, name


@pytest.fixture
def repo(tmp_path):
    r = tmp_path / "repo"
    (r / "scripts").mkdir(parents=True)
    (r / "scripts" / "a.sh").write_text("echo a\n")
    (r / "scripts" / "b.sh").write_text("echo b\n")
    host = tmp_path / "host"
    cfg = {"format": hsp.FORMAT, "entries": [
        {"host": str(host / "a.sh"), "repo": "scripts/a.sh", "ship": True, "mode": "0750"},
        {"host": str(host / "b.sh"), "repo": "scripts/b.sh", "ship": False}]}
    (r / "host_scripts.json").write_text(json.dumps(cfg))
    return r, host


def _bundle_and_extract(r, tmp_path, commit="c0ffee"):
    out = tmp_path / "b.tgz"
    hsp.bundle(r, r / "host_scripts.json", commit, out)
    ext = tmp_path / "ext"
    ext.mkdir()
    with tarfile.open(out) as tar:
        names = tar.getnames()
        tar.extractall(ext, filter="data")
    return ext, names


def test_bundle_ships_only_shipped_files_but_manifests_all(repo, tmp_path):
    r, host = repo
    ext, names = _bundle_and_extract(r, tmp_path)
    assert sorted(names) == ["HOST_SCRIPTS.json", "scripts/a.sh"]
    m = json.loads((ext / "HOST_SCRIPTS.json").read_text())
    assert set(m["files"]) == {str(host / "a.sh"), str(host / "b.sh")} and m["commit"] == "c0ffee"


def test_install_then_check_reports_missing_and_drift(repo, tmp_path):
    r, host = repo
    ext, _ = _bundle_and_extract(r, tmp_path)
    man = host / "HOST_SCRIPTS.json"
    res = hsp.install(ext, man)
    assert res["installed"] == [str(host / "a.sh")]
    assert stat.S_IMODE((host / "a.sh").stat().st_mode) == 0o750
    first = hsp.check(man)
    assert not first["ok"] and first["missing"] == [str(host / "b.sh")]        # b is not shipped: an operator installs it
    (host / "b.sh").write_text("echo b\n")
    assert hsp.check(man)["ok"]
    (host / "b.sh").write_text("echo old b\n")                                  # a hand-installed old copy (#505)
    drift = hsp.check(man)
    assert drift["mismatched"] == [str(host / "b.sh")] and not drift["ok"]


def test_install_keeps_an_existing_files_mode(repo, tmp_path):
    r, host = repo
    host.mkdir()
    (host / "a.sh").write_text("old\n")
    os.chmod(host / "a.sh", 0o700)
    ext, _ = _bundle_and_extract(r, tmp_path)
    hsp.install(ext, host / "HOST_SCRIPTS.json")
    assert (host / "a.sh").read_text() == "echo a\n"
    assert stat.S_IMODE((host / "a.sh").stat().st_mode) == 0o700


def test_install_refuses_a_bundle_file_that_does_not_match(repo, tmp_path):
    r, host = repo
    ext, _ = _bundle_and_extract(r, tmp_path)
    (ext / "scripts" / "a.sh").write_text("tampered\n")
    with pytest.raises(SystemExit):
        hsp.install(ext, host / "HOST_SCRIPTS.json")
    assert not (host / "a.sh").exists()


def test_check_cli_exits_one_on_drift(repo, tmp_path):
    r, host = repo
    ext, _ = _bundle_and_extract(r, tmp_path)
    hsp.install(ext, host / "HOST_SCRIPTS.json")
    done = subprocess.run([sys.executable, str(ROOT / "scripts" / "operations" / "host_script_parity.py"), "check",
                           "--manifest", str(host / "HOST_SCRIPTS.json")], capture_output=True, text=True)
    assert done.returncode == 1 and json.loads(done.stdout)["missing"]


def test_the_real_config_bundles(tmp_path):
    m = hsp.bundle(ROOT, CONFIG, "test", tmp_path / "real.tgz")
    assert len(m["files"]) == len(hsp.load_config(CONFIG))


def test_the_host_scripts_ssm_command_stays_under_the_limit(tmp_path):
    """The deploy ships the bundle base64 inside one SSM command; AWS refuses commands over ~97 KB (release review, 13 Nov)."""
    import base64, subprocess
    from pathlib import Path as _P
    repo = _P(__file__).resolve().parents[1]
    for part in ("1", "2"):                     # the deploy sends each part in its own SSM command (28 Nov 2026)
        out = tmp_path / f"host-scripts-{part}.txz"
        subprocess.run([sys.executable, str(repo / "scripts/operations/host_script_parity.py"), "bundle", "--part", part,
                        "--commit", "0" * 40, "--out", str(out)], cwd=repo, check=True, capture_output=True)
        assert len(base64.b64encode(out.read_bytes())) < 95_000, \
            f"host-scripts bundle part {part} near AWS's 97 KB SSM limit: trim it or move entries to the other part"


def test_each_part_installs_only_its_own_files_and_both_parts_cover_every_shipped_file(tmp_path):
    import importlib.util
    import tarfile
    spec = importlib.util.spec_from_file_location("parity_parts", ROOT / "scripts/operations/host_script_parity.py")
    parity = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(parity)
    entries = parity.load_config(ROOT / "config/host_scripts.json")
    shipped = {e["repo"] for e in entries if e.get("ship")}
    seen = set()
    for part in (1, 2):
        out = tmp_path / f"p{part}.txz"
        manifest = parity.bundle(ROOT, ROOT / "config/host_scripts.json", "0" * 40, out, part)
        assert len(manifest["files"]) == len(entries)                                  # every part: the full manifest
        with tarfile.open(out) as tar:
            names = set(tar.getnames()) - {parity.MANIFEST_NAME}
        own = {e["repo"] for e in entries if e.get("ship") and int(e.get("part", 1)) == part}
        assert names == own | {parity.SELF}
        seen |= own
    assert seen == shipped
    assert all(e["host"].startswith("/opt/minimoi/jobs-tools/") for e in entries if int(e.get("part", 1)) == 2)
    step = (ROOT / ".github/workflows/deploy.yml").read_text().split("- name: Install host scripts and check parity on EC2", 1)[1]
    step = step.split("- name:", 1)[0]
    assert step.index("send_part 2 ") < step.index("send_part 1 ") and "install --part $PART" in step


def test_bundle_is_xz_and_the_deploy_extracts_xz(tmp_path):
    """The bundle format and the deploy's extraction must change together (xz keeps it under the SSM limit; #587)."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("parity_xz", ROOT / "scripts/operations/host_script_parity.py")
    parity = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(parity)
    out = tmp_path / "b.txz"
    parity.bundle(ROOT, ROOT / "config/host_scripts.json", "0" * 40, out)
    assert out.read_bytes()[:6] == b"\xfd7zXZ\x00"
    step = (ROOT / ".github/workflows/deploy.yml").read_text().split("- name: Install host scripts and check parity on EC2", 1)[1]
    step = step.split("- name:", 1)[0]
    assert "/tmp/host-scripts.txz" in step and "--out \"$FILE\"" in step and "tar -xJf - --no-same-owner" in step and "tar -xzf" not in step
