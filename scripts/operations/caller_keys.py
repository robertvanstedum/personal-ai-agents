#!/usr/bin/env python3
"""Give a writer its key, or check one (core/caller_identity; INIT-2026-0038, cube Phase 1 slice 1). Run on the workstation.

    caller_keys.py new   --file KEYS.json --caller codex --source note [--source exchange] [--installation home]
    caller_keys.py check --file KEYS.json --caller codex

``new`` makes a key pair, puts the private half in this Mac's Keychain (service minimoi-caller-key, account the caller's
name) and adds the public half to KEYS.json. A caller that already has a key gets a new one; the old one stays in the
file as retired, so what it signed stops checking on a host that has not taken the item in yet: let the sync catch up first.
``check`` signs and checks a sample with what is set up here. Neither prints a private key. KEYS.json holds no secret.
Then set MINIMOI_CALLER=<caller> and MINIMOI_CALLER_KEYS_FILE in that one tool's own configuration, never for the whole Mac.
A caller starts being REQUIRED to sign only when its "sealed_from" is added to KEYS.json by hand.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core.caller_identity import Registry, check, generate, items, keys, seals  # noqa: E402


def _keep(caller: str, value: str) -> bool:
    """Into the Keychain by ``security -i``, so the value is never on a command line. The names were checked already."""
    line = f'add-generic-password -U -s {keys.SERVICE} -a {caller} -w "{value}"\n'
    done = subprocess.run(["/usr/bin/security", "-i"], input=line, capture_output=True, text=True, timeout=30)
    return done.returncode == 0 and keys._keychain(caller) == value


def new(path: Path, caller: str, sources, installation: str, *, keep=_keep, now=None) -> str:
    doc = json.loads(path.read_text("utf-8")) if path.exists() else {
        "schema": seals.REGISTRY_SCHEMA, "installation": installation, "callers": {}}
    entry = doc["callers"].setdefault(caller, {"sources": [], "keys": []})
    entry["sources"] = sorted(set(entry["sources"]) | set(sources))
    kid = f"{caller}-{(now or datetime.now(timezone.utc)).strftime('%Y%m%dt%H%M%S')}"
    private, public = generate()
    for old in entry["keys"]:
        old["retired"] = True
    entry["keys"].insert(0, {"kid": kid, "public_key": public})
    Registry(doc)                                     # refuses a bad name or file before anything is stored
    if not keep(caller, f"{kid}:{private}"):
        raise SystemExit("The Keychain did not take the key. The file was not changed.")
    part = path.with_name(path.name + ".part")
    part.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", "utf-8")
    os.replace(part, path)
    return kid


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", choices=("new", "check"))
    p.add_argument("--file", required=True, type=Path)
    p.add_argument("--caller", required=True)
    p.add_argument("--source", action="append", default=[], choices=("note", "exchange", "session-note"))
    p.add_argument("--installation", default="home")
    a = p.parse_args(argv)
    if a.command == "new":
        print("added " + new(a.file, a.caller, a.source, a.installation))
        return 0
    env = {**os.environ, keys.FILE: str(a.file), "MINIMOI_CALLER": a.caller}
    sign, why = keys.signer(a.caller, env)
    if sign is None:
        print("cannot sign: " + (why or "this caller is not in the file"))
        return 1
    known = keys.registry(env)
    sample = {**items.note({"id": "sample", "by": a.caller, "text": "sample"}, known.installation), "happened_at": ""}
    said = check(known, sample, sign(sample))
    print(said.state + (": " + said.reason if said.reason else ""))
    return 0 if said.state == "verified" else 1


if __name__ == "__main__":
    sys.exit(main())
