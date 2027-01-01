#!/usr/bin/env python3
"""Daily backup of the AWS staging host (Dev) to S3, job ``staging-backup`` (Robert, 13 Nov 2026: staging had no backups).

What it keeps, pieces normally streamed straight to S3 (a changed volume may retry via bounded private temporary storage) with its SHA-256 taken on the way:

* ``files/opt-minimoi-staging.tar.gz``: all of /opt/minimoi-staging (settings, operator records, Dev's own keys);
* ``volumes/<name>.tar.gz``: every Docker volume, read-only, through a container with no network. One exception: the data
  volume of a running required Postgres may change under every try. It then counts as covered, and is named in the status, only
  when that server's dump of the same night was kept: a raw copy of a running database restores to nothing certain, the dump does;
* ``databases/<container>.pg_dumpall.sql.gz``: a dump of each *required* Postgres container
  (``postgres-ai-agents``). Guild-lab and other disposable databases (``ms1-postgres``,
  ``*lab*``, ``*skeleton*``, ``native43*``) are skipped so a lab dump cannot fail the night
  (#967). Pass ``--include-lab-databases`` to dump them too;
* ``meta/running-containers.txt``: which container runs which image;
* ``images/<image>.tar.gz``: the images the running containers use, only with ``--with-images`` (before a risky change:
  a restore then needs no rebuild; daily they would cost several GB a day);
* ``MANIFEST.sha256``: one line per piece: checksum, name.

Destination ``s3://minimoi-backups/staging/<UTC stamp>-<label>/``. The host's role may only write under ``staging/``
(inline policy ``staging-backup-write``): it can neither read production's backups nor read its own back. Nothing is
deleted. The run writes its status document for the Dev watchdog (core.jobs.status), so a missed or failed night shows
in MC's job health. It never prints a secret, and it never logs file contents.

Run as root on the staging host, from the jobs tools: ``python3 /opt/minimoi-staging/jobs-tools/scripts/staging/backup_staging.py``.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import secrets
import shutil
import tempfile
import subprocess
import sys
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

TOOLS = Path(__file__).resolve().parents[2]
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))
from core.jobs import status  # noqa: E402

JOB = SimpleNamespace(id="staging-backup", status_file="staging-backup.json", host="dev")
ROOT = "/opt/minimoi-staging"
JOBS_ROOT = ROOT + "/data/jobs"
BUCKET_PREFIX = "s3://minimoi-backups/staging"
CHUNK = 1 << 20
VOLUME_SCRATCH = "/var/tmp"


def utc() -> datetime:
    return datetime.now(timezone.utc)


def upload_command(dest: str) -> list[str]:
    # --expected-size lets the CLI pick a part size for a stream it cannot measure (up to 20 GB).
    return ["aws", "s3", "cp", "-", dest, "--only-show-errors", "--expected-size", "20000000000"]


class ArchiveChanged(RuntimeError):
    """The producer returned 1. Only a volume tar is eligible for a bounded fresh attempt."""


def stream(producer: list[str], dest: str, *, compress: bool = False, uploader=upload_command, input_file=None, sizes=None) -> str:
    """Run ``producer``, gzip its output if asked, forward every byte to ``uploader(dest)``, and return the SHA-256 of
    what was uploaded; its length in bytes is added to ``sizes``. Raises RuntimeError when the producer or the upload fails; nothing is half-reported as kept."""
    up = subprocess.Popen(uploader(dest), stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    src = subprocess.Popen(producer, stdin=input_file, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    digest, size = hashlib.sha256(), 0
    packer = zlib.compressobj(6, zlib.DEFLATED, 31) if compress else None   # 31: a gzip stream
    try:
        for chunk in iter(lambda: src.stdout.read(CHUNK), b""):
            out = packer.compress(chunk) if packer else chunk
            if out:
                digest.update(out)
                size += len(out)
                up.stdin.write(out)
        if packer:
            tail = packer.flush()
            digest.update(tail)
            size += len(tail)
            up.stdin.write(tail)
    finally:
        src.stdout.close()
        up.stdin.close()
    produced, uploaded = src.wait(), up.wait()
    if produced == 1 and uploaded == 0:
        raise ArchiveChanged("producer exited 1")
    if produced != 0:
        raise RuntimeError(f"producer exited {produced}")
    if uploaded != 0:
        raise RuntimeError(f"upload exited {uploaded}: {(up.stderr.read() or b'').decode(errors='replace')[-200:]}")
    if sizes is not None:
        sizes.append(size)
    return digest.hexdigest()


def _capture_volume(producer, dest, uploader, *, limit=2 * 1024**3, reserve=2 * 1024**3):
    """Retry a changed live volume without compression or network backpressure during the read.

    The unlinked scratch file is local to this job. Never publish a failed capture.
    A clean tar alone does not establish PostgreSQL transaction consistency.
    """
    command = list(producer)
    command[command.index("-czf")] = "-cf"
    with tempfile.TemporaryFile(dir=VOLUME_SCRATCH) as scratch:
        if shutil.disk_usage(VOLUME_SCRATCH).free < limit + reserve:
            raise RuntimeError("insufficient staging scratch space")
        with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as src:
            try:
                for data in iter(lambda: src.stdout.read(CHUNK), b""):
                    if (scratch.tell() + len(data) > limit
                            or shutil.disk_usage(VOLUME_SCRATCH).free < reserve + len(data)):
                        raise RuntimeError("volume scratch space limit")
                    scratch.write(data)
            except BaseException:
                src.kill()
                raise
        if src.returncode == 1:
            raise ArchiveChanged("producer exited 1")
        if src.returncode or not scratch.tell():
            raise RuntimeError("volume capture failed")
        scratch.seek(0)
        return stream(["gzip", "-1", "-c"], dest, uploader=uploader, input_file=scratch)


def lines(cmd: list[str]) -> list[str]:
    return [l for l in subprocess.run(cmd, capture_output=True, text=True, check=True).stdout.splitlines() if l.strip()]


def changed_files_ok(cmd: list[str]) -> list[str]:
    """GNU tar exits 1 when a live file (a log) changed while it was read; the archive is still complete. Exit 2 and
    above stay failures. Seen on staging 14 Nov 2026: one changed file failed the whole files piece."""
    return ["sh", "-c", '"$@"; rc=$?; [ "$rc" -le 1 ]', "tar-tolerant", *cmd]


# Lab / disposable Postgres must not fail the nightly files backup (#967).
LAB_POSTGRES_MARKERS = ("lab", "skeleton", "native43", "ms1-")


def required_postgres(name: str) -> bool:
    """True for the host's own Postgres. Guild-lab and fixture databases return False."""
    n = name.lower()
    if "postgres" not in n:
        return False
    return not any(marker in n for marker in LAB_POSTGRES_MARKERS)


def database_volumes() -> dict[str, str]:
    """{volume piece: dump piece} for each running required Postgres. Empty when the host cannot say: then nothing is excused."""
    out = {}
    try:
        for name in lines(["docker", "ps", "--format", "{{.Names}}"]):
            if required_postgres(name):
                for volume in lines(["docker", "inspect", "--format", '{{range .Mounts}}{{if eq .Type "volume"}}{{println .Name}}{{end}}{{end}}', name]):
                    out[f"volumes/{volume.strip()}.tar.gz"] = f"databases/{name}.pg_dumpall.sql.gz"
    except (OSError, subprocess.CalledProcessError):
        return {}
    return out


def pieces(with_images: bool, root: str = ROOT, include_lab_databases: bool = False, *, volume_failure=None) -> list[tuple[str, list[str], bool]]:
    """Plan backup pieces. Raise on missing archive coverage unless the job records that failure."""
    out = [("files/opt-minimoi-staging.tar.gz",
            changed_files_ok(["tar", "--warning=no-file-changed", "-C", str(Path(root).parent), "-czf", "-", Path(root).name]), False)]
    running = lines(["docker", "ps", "--format", "{{.Names}} {{.Image}}"])
    # INIT-2026-0036 restore check. An image digest need not contain the service name.
    try:
        volumes = lines(["docker", "volume", "ls", "-q"])
        if volumes:
            if not any(row.split(" ", 1)[0] == "minimoi-portal" for row in running):
                raise RuntimeError("Staging volume archiver unavailable")
            # Pin the running image. A local tag can move independently of the running portal.
            [tool] = lines(["docker", "inspect", "--format", "{{.Image}}", "minimoi-portal"])
            if not re.fullmatch(r"sha256:[0-9a-f]{64}", tool):
                raise RuntimeError("Invalid staging archive image")
            # No container log: Docker would write the whole archive to the disk a second time, three times as large.
            for volume in volumes:
                out.append((f"volumes/{volume}.tar.gz", ["docker", "run", "--rm", "--pull=never", "--log-driver=none", "--network", "none",
                                                         "-v", f"{volume}:/v:ro", "--entrypoint", "tar", tool,
                                                         "-czf", "-", "-C", "/v", "."], False))
    except (RuntimeError, ValueError, OSError, subprocess.CalledProcessError):
        # Preserve independent file and database backups while failing the overall job.
        if volume_failure is None:
            raise
        volume_failure("volume-coverage")
    for name, _ in (r.split(" ", 1) for r in running):
        if "postgres" in name and (include_lab_databases or required_postgres(name)):
            out.append((f"databases/{name}.pg_dumpall.sql.gz", ["docker", "exec", name, "pg_dumpall", "-U", "postgres"], True))
    out.append(("meta/running-containers.txt", ["docker", "ps", "--format", "{{.Names}} {{.Image}}"], False))
    if with_images:
        for image in sorted({img for _, img in (r.split(" ", 1) for r in running)}):
            safe = image.replace("/", "_").replace(":", "_")
            out.append((f"images/{safe}.tar.gz", ["docker", "save", image], True))
    return out


def run(*, label: str, with_images: bool, jobs_root: str = JOBS_ROOT, prefix: str = BUCKET_PREFIX,
        uploader=upload_command, plan=None, include_lab_databases: bool = False, covers=database_volumes) -> int:
    started = utc()
    dest = f"{prefix}/{started.strftime('%Y-%m-%dT%H%MZ')}-{label}"
    running = status.start_run(jobs_root, JOB, secrets.token_hex(12), started)
    manifest, failed, database, changed, kept = [], [], {}, set(), set()
    print(f"staging backup to {dest}", flush=True)
    if plan is None:
        def plan(with_images, include_lab_databases=include_lab_databases):
            return pieces(with_images, include_lab_databases=include_lab_databases, volume_failure=failed.append)
    try:
        todo = plan(with_images)
    except Exception as exc:                           # the host could not even be read: say so, keep nothing half-done
        todo, failed = [], [f"plan: {type(exc).__name__}"]
    # A volume that failed gets one more turn when all else is kept: on 1 January 2027 the runtime that writes it was in full
    # use just then, and that one piece failed the night.
    again = set()
    for name, producer, compress in (work := list(todo)):
        try:
            # INIT-2026-0036 recovery. A live file may change mid-read.
            # An unsuccessful stream can leave an unlisted object. Only the clean digest counts. This does not prove database consistency.
            sizes, attempts = [], 3 if name.startswith("volumes/") else 1
            for attempt in range(1, attempts + 1):
                try:
                    if attempt > 1 and "-czf" in producer and not compress:
                        digest = _capture_volume(producer, f"{dest}/{name}", uploader)
                    else:
                        digest = stream(producer, f"{dest}/{name}", compress=compress, uploader=uploader, sizes=sizes)
                    break
                except ArchiveChanged:
                    if attempt == attempts:
                        raise
                    print(f"volume archive changed, retry {attempt}", flush=True)
            manifest.append(f"{digest}  {name}")
            kept.add(name)
            if name.startswith("databases/") and required_postgres(name.split("/", 1)[1]):
                # What a restore is checked against first: the status allows 40 characters, the manifest has the whole digest.
                database = {"database_sha256_32": digest[:32], "database_bytes": str(sizes[-1])}
            print(f"kept {name} {digest[:16]}", flush=True)
        except Exception as exc:
            if name.startswith("volumes/") and name not in again:
                again.add(name)
                work.append((name, producer, compress))
                print(f"later again {name}: {type(exc).__name__}: {exc}", flush=True)
                continue
            failed.append(name)
            if isinstance(exc, ArchiveChanged) and name.startswith("volumes/"):
                changed.add(name)
            print(f"FAILED {name}: {type(exc).__name__}: {exc}", flush=True)
    dumps = covers() if changed else {}
    covered = sorted(n for n in changed if dumps.get(n) in kept)
    for name in covered:
        failed.remove(name)
        print(f"covered {name}: it changed under every try, and {dumps[name]} of this night was kept", flush=True)
    if manifest:
        try:
            stream(["printf", "%s\n", *manifest], f"{dest}/MANIFEST.sha256", uploader=uploader)
        except Exception as exc:
            failed.append("MANIFEST.sha256")
            print(f"FAILED MANIFEST.sha256: {type(exc).__name__}", flush=True)
    state = "failed" if failed or not manifest else "ok"
    night = dest.rsplit("/", 1)[1].lower()
    # The status contract allows plain words only (core.jobs.status: no slashes, short codes): names say ':' for '/'.
    named = ", ".join(n.replace("/", ":") for n in failed)
    summary = (f"{len(manifest)} pieces kept, night {night}" + (f", {len(covered)} live database volume covered by its dump" if covered else "") if state == "ok"
               else f"{len(failed)} of {len(todo) + (1 if manifest else 0)} pieces failed: {named}")[:status.SUMMARY_MAX]
    status.finish_run(jobs_root, JOB, running, state=state, now=utc(), exit_code=0 if state == "ok" else 1,
                      summary=summary, results={"night": night[:40], "kept": str(len(manifest)),
                                                "failed": str(len(failed)), "images": "yes" if with_images else "no", **database},
                      next_due_by=started + timedelta(hours=26))
    print(summary, flush=True)
    return 0 if state == "ok" else 1


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--with-images", action="store_true", help="also save the running images (before a risky change)")
    p.add_argument("--include-lab-databases", action="store_true",
                   help="also dump guild-lab and fixture Postgres (ms1-postgres, native43, skeleton)")
    p.add_argument("--label", default="daily", help="the folder's suffix, e.g. pre-catchup")
    p.add_argument("--jobs-root", default=os.environ.get("MINIMOI_JOBS_ROOT", JOBS_ROOT))
    a = p.parse_args(argv)
    return run(label=a.label, with_images=a.with_images, jobs_root=a.jobs_root,
               include_lab_databases=a.include_lab_databases)


if __name__ == "__main__":
    sys.exit(main())
