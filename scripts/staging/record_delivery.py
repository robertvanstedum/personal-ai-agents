#!/usr/bin/env python3
"""Staging's delivery record for a promotion done by hand (issue 952): the last step of the promotion, run as root on the
staging host after its checks pass, and again after a rollback.

    python3 -I -B record_delivery.py --release NAME --commit FULL_SHA --branch BRANCH --by SEAT \\
        --container minimoi-portal [--container ...] [--status deployed|rolled_back]

``beta_dev_deploy.py`` writes this record for its own releases; overlays swapped in by hand left none, so MC could not
tell what was on staging. It guarantees two things apart: what the promoter **stated** (release, commit, branch, seat),
and what Docker **showed** at that moment (every running MiniMoi container: ids, start time and the commit its image
records). ``confirmed`` is true only when every promoted container's own image records the stated commit. A caller must
not read it as a health check, nor as true after a later swap that was not recorded.

It refuses, writing nothing: production's folder, a host whose portal is not staging's, and a named container that is
not running. Container settings are read for three fixed names and never printed or written.

Written, root-owned and readable by all (agents read, never write):
  <root>/docs/delivery/DEV.md, DEV.json, history.jsonl    MC's and CoS's delivery document (/minimoi/docs/delivery)
  <root>/release-status/staging-delivery.json             the portal's, for minimoi_live_status; the hourly watchdog also
                                                          carries it to production inside health-dev.json
Standard library only, and Python 3.9: it runs with the host's own python3.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

FORMAT = "minimoi.staging-delivery/1"                    # core/jobs/health.py reads this format
ROOT = "/opt/minimoi-staging"
PORTAL, STAGING_URL = "minimoi-portal", "https://dev.minimoi.ai"
MAX_CONTAINERS = 30
SHA = re.compile(r"[0-9a-f]{40}")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]{0,119}")
SEAT = re.compile(r"[a-z][a-z0-9-]{0,31}")


class Refused(RuntimeError):
    """Nothing written."""


def docker(*args) -> str:
    try:
        return subprocess.run(["docker", *args], check=True, capture_output=True, text=True, timeout=60).stdout
    except (OSError, subprocess.SubprocessError):
        raise Refused("docker could not be read") from None    # its own words could carry a container's settings


def settings(row: dict) -> dict:
    """The three settings this script may look at. Everything else in a container's environment stays unread."""
    wanted = ("MINIMOI_BUILD_COMMIT", "MINIMOI_ENV", "BASE_URL")
    pairs = (e.partition("=") for e in (row.get("Config") or {}).get("Env") or [])
    return {name: value for name, _, value in pairs if name in wanted}


def recorded_commit(row: dict):
    """The commit the image says it was built from, or None. An overlay built on another image without its own
    MINIMOI_BUILD_COMMIT inherits the older one, which is why it is compared and never assumed."""
    labels = (row.get("Config") or {}).get("Labels") or {}
    for value in (settings(row).get("MINIMOI_BUILD_COMMIT"), labels.get("org.opencontainers.image.revision"),
                  labels.get("minimoi.staging.release")):
        if SHA.fullmatch(str(value or "")):
            return value
    return None


def observe(read=docker) -> list:
    ids = read("ps", "-q", "--no-trunc").split()
    return json.loads(read("inspect", *ids)) if ids else []


def record(rows: list, *, release: str, commit: str, branch: str, by: str, promoted, status: str, at: float) -> dict:
    """The record, or Refused. ``rows`` is ``docker inspect``'s list of running containers."""
    if not (SHA.fullmatch(commit) and NAME.fullmatch(release) and NAME.fullmatch(branch) and SEAT.fullmatch(by)):
        raise Refused("release, branch and seat must be plain names, and the commit a full 40-character id")
    by_name = {str(r.get("Name", "")).lstrip("/"): r for r in rows}
    here = settings(by_name.get(PORTAL, {}))
    if here.get("BASE_URL", "").rstrip("/") != STAGING_URL or here.get("MINIMOI_ENV") != "staging":
        raise Refused("this host's running portal is not staging's")
    missing = sorted(set(promoted) - set(by_name))
    if missing or not promoted:
        raise Refused("not running: " + ", ".join(missing) if missing else "name at least one promoted container")
    names = sorted((n for n in by_name if n.startswith("minimoi-")), key=lambda n: (n not in promoted, n))
    if len(set(promoted) - set(names[:MAX_CONTAINERS])):
        raise Refused("a promoted container is not one of MiniMoi's")
    containers = [{"name": n, "container": str(by_name[n].get("Id", ""))[:12], "image": by_name[n].get("Image"),
                   "commit": recorded_commit(by_name[n]), "promoted": n in promoted,
                   "started_at": str((by_name[n].get("State") or {}).get("StartedAt", ""))[:19] + "Z"}
                  for n in names[:MAX_CONTAINERS]]
    own = [c["commit"] for c in containers if c["promoted"]]
    # After a rollback the proof is the opposite one: no promoted container still records the withdrawn commit.
    confirmed = all(c == commit for c in own) if status == "deployed" else all(c and c != commit for c in own)
    return {"format": FORMAT, "at": at, "recorded_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(at)),
            "status": status, "release": release, "commit": commit, "branches": [branch], "by": by,
            "confirmed": confirmed, "containers": containers}


def document(doc: dict) -> str:
    """DEV.md: the same record in words, for a partner that reads the file."""
    short, branch = doc["commit"][:8], doc["branches"][0]
    done = "promoted by hand" if doc["status"] == "deployed" else "rolled back"
    lines = ["# What is on Dev (dev.minimoi.ai)", "",
             f"Written at {doc['recorded_at']} by the last step of the promotion. A platform record: read it, never edit it.", "",
             f"- **State:** release `{doc['release']}` was {done} by {doc['by']}.",
             f"- **Commit:** `{doc['commit']}` on branch `{branch}`, as the promoter stated it."]
    if doc["confirmed"]:
        lines.append("- **Confirmed:** " + (f"every promoted container's own image records `{short}`."
                     if doc["status"] == "deployed" else f"no promoted container's image records `{short}` now."))
    else:
        lines.append("- **Not confirmed:** the promoted containers' images do not all bear this out (see below). "
                     "Say it is the promoter's statement.")
    lines += ["", "## Running when this was written", ""]
    lines += [f"- {c['name']}{' (promoted)' if c['promoted'] else ''}: "
              + (f"image records commit `{c['commit'][:8]}`" if c["commit"] else "image records no commit")
              + f"; container `{c['container']}`, image `{str(c['image'])[:19]}`, started {c['started_at']}"
              for c in doc["containers"]]
    lines += ["", "## Answering \"what was delivered?\"", "",
              "- **On staging:** the release above. This work can be on a branch that `main` does not hold.",
              "- **In production:** not in this record. Production deploys from `main`.",
              "- A later swap that nobody recorded is not here. `history.jsonl` keeps one line per record.", ""]
    return "\n".join(lines)


def _atomic(folder: Path, name: str, text: str) -> None:
    fd, tmp = tempfile.mkstemp(prefix="." + name + ".", dir=str(folder))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, folder / name)
    finally:
        if os.path.lexists(tmp):
            os.unlink(tmp)


def write(root: Path, doc: dict) -> None:
    where = os.path.realpath(str(root))
    if where == "/opt/minimoi" or where.startswith("/opt/minimoi/"):
        raise Refused("production path refused")
    status, folder = root / "release-status", root / "docs" / "delivery"
    if not status.is_dir():                              # the portal's mount; a new folder here would not be in it
        raise Refused("release-status is missing under the staging folder")
    folder.mkdir(parents=True, exist_ok=True)
    os.chmod(folder, 0o755)                              # promotions run with umask 077; the partners must still read it
    body = json.dumps(doc, indent=2, sort_keys=True) + "\n"
    _atomic(folder, "DEV.md", document(doc))
    _atomic(folder, "DEV.json", body)
    _atomic(status, "staging-delivery.json", body)
    line = {k: doc[k] for k in ("at", "status", "release", "commit", "by", "confirmed")}
    fd = os.open(str(folder / "history.jsonl"), os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o644)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        os.fchmod(fd, 0o644)
        f.write(json.dumps(dict(line, branch=doc["branches"][0]), sort_keys=True) + "\n")


def main(argv=None, read=docker) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--release", required=True)
    p.add_argument("--commit", required=True, help="the full commit that was promoted")
    p.add_argument("--branch", required=True)
    p.add_argument("--by", required=True, help="the seat that promoted it, such as claude-code; never a person's name")
    p.add_argument("--container", action="append", required=True, help="a container this promotion replaced; repeat it")
    p.add_argument("--status", choices=("deployed", "rolled_back"), default="deployed")
    p.add_argument("--root", type=Path, default=Path(ROOT))
    a = p.parse_args(argv)
    try:
        doc = record(observe(read), release=a.release, commit=a.commit, branch=a.branch, by=a.by,
                     promoted=a.container, status=a.status, at=time.time())
        write(a.root, doc)
    except Refused as exc:
        print(f"staging delivery record: {exc}; nothing written", file=sys.stderr)
        return 1
    print(f"staging delivery record: written, {'confirmed by' if doc['confirmed'] else 'NOT confirmed by'} the running images")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
