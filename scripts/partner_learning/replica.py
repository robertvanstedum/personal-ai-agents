"""Read-only, fixed-file inspection of installation assumptions. See specs/partner-effort-replication-p2.md."""
import json
from pathlib import Path
import re

from .history import digest
from .returns import _object

# This inventory deliberately excludes credentials, conversation folders and runtime files.
PINS = {
    "services/mc_operations/personas/mc-chat/pin.json": "0.1.39",
    "domains/cos/voice/pin.json": "0.1.8",
}
FILES = {
    "core/names.json": "installation and principal",
    "core/occurrences/told.py": "briefing identity",
    "scripts/partner_learning/corrections.py": "correction scope",
    "core/minimoi_actions/installation.py": "grant scope",
    "services/mc_operations/personas/mc-chat/releases/0.1.39/AGENTS.md": "MC policy",
    "services/mc_operations/personas/mc-chat/releases/0.1.39/SOUL.md": "MC role",
    "services/mc_operations/personas/mc-chat/releases/0.1.39/voice.json": "MC voice",
    "docker/cos-agent-a/COS_AGENTS.md": "CoS policy",
    "domains/guild/config/cos_soul.md": "CoS role",
    "domains/cos/voice/releases/0.1.8/voice.json": "CoS voice",
}


def inspect():
    """List review locations without copying source literals. No provision, permission or export."""
    root = Path(__file__).resolve().parents[2]
    contents = {}
    for name in (*PINS, *FILES):
        path = root / name
        if path.resolve() != path or not path.is_file() or path.stat().st_size > 2_000_000:
            raise ValueError("missing or unsafe source in replica inventory")
        contents[name] = path.read_bytes()
    for name, expected in PINS.items():
        if json.loads(contents[name], object_pairs_hook=_object)["release"] != expected:
            raise ValueError("update inventory for current release pins")
    catalogue = json.loads(contents["core/names.json"], object_pairs_hook=_object)
    principal = catalogue["principal"]
    if not isinstance(principal, str) or not principal.strip():
        raise ValueError("check configured principal")
    patterns = {"owner name": re.compile(r"(?<![a-z0-9])"+re.escape(principal)+r"(?![a-z0-9])", re.I),
                "local path": re.compile(r"/(?:Users|home)/|~/"),
                "address": re.compile(r"https?://|[a-z0-9._+-]+@[a-z0-9.-]+\.[a-z]{2,}", re.I)}
    rows = []
    lines = ["# Second installation review", "",
             "Paper inventory only. The second installation still needs its own configuration and live proof.", ""]
    for name, purpose in FILES.items():
        src = contents[name].decode().splitlines()
        matches = {label: [i for i, text in enumerate(src, 1) if rule.search(text)]
                   for label, rule in patterns.items()}
        rows.append(dict(path=name, sha256=digest(contents[name]), review=purpose, locations=matches))
        findings = ", ".join(f"{k} on lines " + ", ".join(map(str,v)) for k,v in matches.items() if v)
        lines.append(f"- {purpose} · {name} · " + (findings or "no literal match, review scope manually"))
    lines += ["", "Configure the local principal, seats, approval chain, paths and endpoints separately. "
              "Review each location in context. A literal match may be documentation or a necessary guard. "
              "Do not remove identity checks to make a second installation work.",
              "", "Start without prior history, credentials, grants, corrections or qualifications. Check jobs, backups "
              "and workstation dependencies independently. Test operation with the other installation offline and "
              "revocation of any mutually authorised exchange. No exchange was attempted."]
    return dict(files=rows, releases=PINS.copy(), installation_count=len(catalogue["installations"]), authority="none",
                live_verified=False), "\n".join(lines)+"\n"
