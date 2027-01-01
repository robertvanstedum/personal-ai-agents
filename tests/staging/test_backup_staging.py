"""The daily staging backup (job staging-backup; Robert, 13 Nov 2026: staging had no backups). No AWS, no Docker: the
producer is a local command and the uploader writes to a file, so every byte kept and every checksum can be checked."""
from __future__ import annotations

import gzip
import hashlib
import importlib.util
import json
import os
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("backup_staging", REPO / "scripts/staging/backup_staging.py")
backup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(backup)


def file_uploader(store: Path):
    """An uploader that keeps what it is sent at store/<the key after the bucket prefix>."""
    def make(dest: str) -> list[str]:
        target = store / dest.replace("s3://", "")
        target.parent.mkdir(parents=True, exist_ok=True)
        return ["sh", "-c", f"cat > '{target}'"]
    return make


def test_stream_forwards_every_byte_and_returns_the_checksum_of_what_was_uploaded(tmp_path):
    digest = backup.stream(["printf", "hello staging"], "s3://b/x/plain.txt", uploader=file_uploader(tmp_path))
    kept = (tmp_path / "b/x/plain.txt").read_bytes()
    assert kept == b"hello staging" and digest == hashlib.sha256(kept).hexdigest()


def test_stream_can_gzip_on_the_way(tmp_path):
    digest = backup.stream(["printf", "dump"], "s3://b/x/db.sql.gz", compress=True, uploader=file_uploader(tmp_path))
    kept = (tmp_path / "b/x/db.sql.gz").read_bytes()
    assert gzip.decompress(kept) == b"dump" and digest == hashlib.sha256(kept).hexdigest()


def test_a_failing_producer_or_upload_is_an_error_never_a_kept_piece(tmp_path):
    for producer, uploader in ((["sh", "-c", "exit 3"], file_uploader(tmp_path)),
                               (["printf", "x"], lambda dest: ["sh", "-c", "cat >/dev/null; exit 1"])):
        try:
            backup.stream(producer, "s3://b/x/y", uploader=uploader)
        except RuntimeError:
            continue
        raise AssertionError("a failure was reported as kept")


def test_a_night_writes_every_piece_a_manifest_and_an_ok_status(tmp_path):
    plan = lambda with_images: [("files/a.txt", ["printf", "a"], False), ("databases/p.sql.gz", ["printf", "p"], True)]
    code = backup.run(label="daily", with_images=False, jobs_root=str(tmp_path / "jobs"), prefix="s3://b/staging",
                      uploader=file_uploader(tmp_path / "s3"), plan=plan)
    assert code == 0
    [night] = list((tmp_path / "s3/b/staging").iterdir())
    manifest = (night / "MANIFEST.sha256").read_text().splitlines()
    assert [l.split("  ")[1] for l in manifest] == ["files/a.txt", "databases/p.sql.gz"]
    assert manifest[0].split("  ")[0] == hashlib.sha256(b"a").hexdigest()
    doc = json.loads((tmp_path / "jobs/staging-backup.json").read_text())
    assert doc["job_id"] == "staging-backup" and doc["host"] == "dev" and doc["state"] == "ok"
    assert doc["results"]["kept"] == "2" and doc["results"]["failed"] == "0" and doc["last_success_at"]


def test_one_failed_piece_fails_the_night_and_names_it(tmp_path):
    plan = lambda with_images: [("files/a.txt", ["printf", "a"], False), ("volumes/v.tar.gz", ["sh", "-c", "exit 2"], False)]
    code = backup.run(label="daily", with_images=False, jobs_root=str(tmp_path / "jobs"), prefix="s3://b/staging",
                      uploader=file_uploader(tmp_path / "s3"), plan=plan)
    doc = json.loads((tmp_path / "jobs/staging-backup.json").read_text())
    assert code == 1 and doc["state"] == "failed" and "volumes:v.tar.gz" in doc["summary"]
    assert doc.get("last_success_at") is None                      # a failed night is never counted as a success


def test_a_file_that_changed_while_tar_read_it_does_not_fail_the_files_piece(tmp_path):
    for code, kept in ((0, True), (1, True), (2, False)):
        cmd = backup.changed_files_ok(["sh", "-c", f"printf files; exit {code}"])
        try:
            backup.stream(cmd, f"s3://b/x/{code}", uploader=file_uploader(tmp_path))
            assert kept and (tmp_path / f"b/x/{code}").read_bytes() == b"files"
        except RuntimeError:
            assert not kept


def test_the_files_piece_tolerates_only_changed_files(monkeypatch):
    monkeypatch.setattr(backup, "lines", lambda cmd: [])
    [(name, cmd, _)] = [p for p in backup.pieces(False) if p[0].startswith("files/")]
    assert cmd[:3] == ["sh", "-c", '"$@"; rc=$?; [ "$rc" -le 1 ]'] and "--warning=no-file-changed" in cmd


def test_images_are_kept_only_when_asked(monkeypatch):
    out = {"docker ps": "minimoi-portal minimoi-staging/portal:x\npostgres-ai-agents postgres:latest",
           "docker inspect": "sha256:" + "a"*64, "docker volume": "minimoi-mc-state"}
    monkeypatch.setattr(backup, "lines", lambda cmd: out[" ".join(cmd[:2])].splitlines())
    daily = [name for name, _, _ in backup.pieces(False)]
    assert daily == ["files/opt-minimoi-staging.tar.gz", "volumes/minimoi-mc-state.tar.gz",
                     "databases/postgres-ai-agents.pg_dumpall.sql.gz", "meta/running-containers.txt"]
    full = [name for name, _, _ in backup.pieces(True)]
    assert "images/minimoi-staging_portal_x.tar.gz" in full and "images/postgres_latest.tar.gz" in full


def test_lab_postgres_is_skipped_so_it_cannot_fail_the_night(monkeypatch):
    out = {"docker ps": ("minimoi-portal minimoi-staging/portal:x\n"
                         "postgres-ai-agents postgres:latest\n"
                         "ms1-postgres postgres:16-alpine\n"
                         "native43-staging-db postgres:16\n"
                         "prl-rvs-skeleton-db postgres:latest"),
           "docker volume": ""}
    monkeypatch.setattr(backup, "lines", lambda cmd: out[" ".join(cmd[:2])].splitlines())
    daily = [name for name, _, _ in backup.pieces(False)]
    assert "databases/postgres-ai-agents.pg_dumpall.sql.gz" in daily
    assert "databases/ms1-postgres.pg_dumpall.sql.gz" not in daily
    assert "databases/native43-staging-db.pg_dumpall.sql.gz" not in daily
    assert "databases/prl-rvs-skeleton-db.pg_dumpall.sql.gz" not in daily
    lab = [name for name, _, _ in backup.pieces(False, include_lab_databases=True)]
    assert "databases/ms1-postgres.pg_dumpall.sql.gz" in lab
    assert backup.required_postgres("postgres-ai-agents") is True
    assert backup.required_postgres("ms1-postgres") is False


def test_the_dev_installer_adds_the_nightly_backup_timer_and_copies_the_script(tmp_path):
    calls = tmp_path / "calls"
    fake = tmp_path / "systemctl"
    fake.write_text(f"#!/bin/sh\necho \"$@\" >> {calls}\n")
    fake.chmod(0o755)
    env = dict(os.environ, MINIMOI_ETC=str(tmp_path / "etc"), SYSTEMCTL=str(fake))
    script = (REPO / "scripts/jobs/install_host_watchdog.sh").read_text().replace(
        "tools=/opt/minimoi-staging/jobs-tools", f"tools={tmp_path / 'tools'}")
    copy = tmp_path / "install.sh"
    copy.write_text(script)
    done = subprocess.run(["/bin/sh", str(copy), "dev", "--from", str(REPO)], env=env, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    units = tmp_path / "etc/systemd/system"
    assert "OnCalendar=*-*-* 04:40:00 America/Chicago" in (units / "minimoi-staging-backup.timer").read_text()
    assert "scripts/staging/backup_staging.py" in (units / "minimoi-staging-backup.service").read_text()
    assert (tmp_path / "tools/scripts/staging/backup_staging.py").is_file()
    assert "minimoi-staging-backup.timer" in calls.read_text()


def test_the_job_is_on_the_master_list_for_dev():
    jobs = {j["id"]: j for j in json.loads((REPO / "config/scheduled_jobs.json").read_text())["jobs"]}
    job = jobs["staging-backup"]
    assert job["host"] == "dev" and job["status_file"] == "staging-backup.json" and job["schedule"]["at"] == "04:40"


def test_opaque_portal_image_cannot_skip_volumes(monkeypatch):
    """INIT-2026-0036. Include all volume names even when image labels contain no hint."""
    image = "sha256:" + "a"*64
    volumes = [f"fixture-{n}" for n in range(42)]
    rows = {"ps": ["minimoi-portal opaque:dev", "postgres-ai-agents postgres:16"],
            "volume": volumes, "inspect": [image]}
    monkeypatch.setattr(backup, "lines", lambda args: rows[args[1]])
    plan = {name: cmd for name, cmd, _ in backup.pieces(False)}
    assert "databases/postgres-ai-agents.pg_dumpall.sql.gz" in plan
    for name in volumes:
        cmd = plan[f"volumes/{name}.tar.gz"]
        assert image in cmd and "--pull=never" in cmd and f"{name}:/v:ro" in cmd
        assert cmd[cmd.index("--network")+1] == "none"


def test_missing_portal_cannot_report_green_with_missing_volumes(monkeypatch):
    """A different image with portal in its tag must never receive the mounts."""
    import pytest
    rows = {"ps": ["other portal:dev", "postgres-ai-agents postgres:16"], "volume": ["fixture"]}
    monkeypatch.setattr(backup, "lines", lambda args: rows[args[1]])
    with pytest.raises(RuntimeError, match="archiver unavailable"):
        backup.pieces(False)
    failed = []
    names = [name for name, *_ in backup.pieces(False, volume_failure=failed.append)]
    assert failed == ["volume-coverage"]
    assert "databases/postgres-ai-agents.pg_dumpall.sql.gz" in names
    assert "files/opt-minimoi-staging.tar.gz" in names


def test_only_clean_volume_retry_reaches_manifest(tmp_path):
    """A transient tar exit must not bless a partial object or retry any other producer. A volume gets a second turn."""
    for name, code, failures, total, success in (
        ("volumes/v", 1, 1, 2, True), ("volumes/v", 1, 2, 3, True),
        ("volumes/v", 1, 3, 4, True), ("volumes/v", 1, 6, 6, False),
        ("volumes/v", 2, 1, 2, True), ("volumes/v", 2, 2, 2, False),
        ("databases/sql", 1, 1, 1, False), ("files/data", 1, 1, 1, False),
    ):
        root = tmp_path / f"{name}-{code}-{failures}"
        root.mkdir(parents=True)
        counter = root / "attempts"
        command = ["sh", "-c", 'echo x >> "$1"; if [ "$(wc -l < "$1")" -le "$2" ]; then printf partial; exit "$3"; fi; printf complete',
                   "test", str(counter), str(failures), str(code)]
        result = backup.run(label="trial", with_images=False, jobs_root=str(root / "jobs"),
                            prefix="s3://b/test", uploader=file_uploader(root),
                            plan=lambda _: [(name, command, False)])
        assert (result == 0) == success and len(counter.read_text().splitlines()) == total
        manifests = list(root.rglob("MANIFEST.sha256"))
        assert len(manifests) == int(success)
        if success:
            assert manifests[0].read_text().strip() == hashlib.sha256(b"complete").hexdigest() + "  " + name
            assert (manifests[0].parent / name).read_bytes() == b"complete"


def test_a_failed_volume_has_its_second_turn_after_everything_else(tmp_path, capsys):
    """Staging, 1 January 2027: one busy moment of the runtime that writes a volume failed the whole night."""
    flag = tmp_path / "quiet"
    busy = ["sh", "-c", '[ -e "$1" ] || exit 2; printf state', "test", str(flag)]
    plan = [("volumes/state", busy, False), ("volumes/other", ["printf", "other"], False), ("meta/last", ["sh", "-c", f'touch "{flag}"; printf x'], False)]
    assert backup.run(label="t", with_images=False, jobs_root=str(tmp_path / "jobs"), prefix="s3://b/test",
                      uploader=file_uploader(tmp_path), plan=lambda _: plan) == 0
    said = [line.split()[:3] for line in capsys.readouterr().out.splitlines()]
    assert said.index(["later", "again", "volumes/state:"]) < [s[:2] for s in said].index(["kept", "meta/last"]) < [s[:2] for s in said].index(["kept", "volumes/state"])


def test_volume_capture_only_publishes_a_clean_retry(tmp_path, monkeypatch):
    """Use the same uncompressed capture and gzip stages as the staging recovery trial."""
    import pytest
    from types import SimpleNamespace
    monkeypatch.setattr(backup, "VOLUME_SCRATCH", tmp_path)
    monkeypatch.setattr(backup.shutil, "disk_usage", lambda _: SimpleNamespace(free=8 * 1024**3))
    dest = "s3://test/retry"
    target = tmp_path / "test/retry"
    for status, limit in ((1, 100), (2, 100), (0, 3)):
        cmd = ["sh", "-c", f"printf archive; exit {status}", "-czf"]
        with pytest.raises(RuntimeError):
            backup._capture_volume(cmd, dest, file_uploader(tmp_path), limit=limit)
        assert not target.exists()
    producer = ["sh", "-c", 'if [ "$0" = "-czf" ]; then printf changed; exit 1; fi; printf archive', "-czf"]
    assert backup.run(label="trial", with_images=False, jobs_root=str(tmp_path / "jobs"),
                      prefix="s3://test/retry", uploader=file_uploader(tmp_path),
                      plan=lambda _: [("volumes/db.tar.gz", producer, False)]) == 0
    saved, = target.rglob("db.tar.gz")
    assert gzip.decompress(saved.read_bytes()) == b"archive"
    manifest, = target.rglob("MANIFEST.sha256")
    assert manifest.read_text().strip() == hashlib.sha256(saved.read_bytes()).hexdigest() + "  volumes/db.tar.gz"
    monkeypatch.setattr(backup.shutil, "disk_usage", lambda _: SimpleNamespace(free=0))
    with pytest.raises(RuntimeError, match="insufficient"):
        backup._capture_volume(producer, "s3://test/missing", file_uploader(tmp_path))
    assert not (tmp_path / "test/missing").exists()


def test_only_a_live_database_volume_is_excused_and_only_by_its_own_kept_dump(tmp_path):
    """Staging, 31 December 2026: the night failed because the running database's own folder changed under all three tries."""
    always = ["sh", "-c", "printf x; exit 1"]
    dump = ("databases/postgres-ai-agents.pg_dumpall.sql.gz", ["printf", "dump"], True)
    covers = lambda: {"volumes/pgdata.tar.gz": dump[0]}                                             # noqa: E731
    for plan, covering, code in (([("volumes/pgdata.tar.gz", always, False), dump], covers, 0),
                                 ([("volumes/other.tar.gz", always, False), dump], covers, 1),          # any other volume still fails the night
                                 ([("volumes/pgdata.tar.gz", always, False), (dump[0], ["false"], True)], covers, 1),      # no dump, no excuse
                                 ([("volumes/pgdata.tar.gz", ["sh", "-c", "exit 2"], False), dump], covers, 1),            # broken is not changed
                                 ([("volumes/pgdata.tar.gz", always, False), dump], dict, 1)):          # the host cannot say
        jobs = tmp_path / str(len(list(tmp_path.iterdir())))
        (jobs / "up").mkdir(parents=True)
        got = backup.run(label="t", with_images=False, jobs_root=str(jobs / "jobs"), prefix="up", plan=lambda _i, p=plan: p, covers=covering,
                    uploader=lambda dest: ["sh", "-c", "cat >/dev/null"])
        assert got == code, plan
        said = json.loads(next((jobs / "jobs").rglob("staging-backup.json")).read_text())
        assert ("covered by its dump" in json.dumps(said)) == (code == 0)


def test_docker_keeps_no_copy_of_an_archive_in_its_log():
    """Staging, 1 January 2027: the log of an 869 MB volume took 2.5 GB of the disk and failed two nights."""
    source = Path(backup.__file__).read_text()
    assert source.count('["docker", "run"') == source.count('["docker", "run", "--rm", "--pull=never", "--log-driver=none"') == 1
