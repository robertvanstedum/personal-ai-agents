"""The most recent verified portal deployment, not a health probe."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import stat

OWNER = 0

RECORD = Path("/app/runtime/release/coordination-43.json")
BRANCH = "codex/staging-native43-20261214"


def read():
    source = os.getenv("MINIMOI_FLOW_SOURCE","")
    if (os.getenv("MINIMOI_ENV") != "staging" or os.getenv("MINIMOI_ROLE") != "standby"
            or os.getenv("BASE_URL") != "https://dev.minimoi.ai" or not re.fullmatch("[0-9a-f]{40}",source)):
        return None
    try:
        if RECORD.is_symlink() or not RECORD.is_file():
            return None
        with os.fdopen(os.open(RECORD, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            meta = os.fstat(stream.fileno())
            if meta.st_uid != OWNER or meta.st_mode & 0o022 or not stat.S_ISREG(meta.st_mode):
                return None
            doc = json.loads(stream.read(4097))
            if stream.tell()>4096:
                return None
        if (not isinstance(doc,dict) or doc.get("branch")!=BRANCH or doc.get("commit")!=source
                or doc.get("component")!="portal" or doc.get("state")!="verified"
                or doc.get("environment")!="staging" or not re.fullmatch("sha256:[a-f0-9]{64}",doc["image"])
                or not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", doc["at"])):
            return None
        at=datetime.fromisoformat(doc["at"].replace("Z","+00:00"))
        if at>datetime.now(timezone.utc):
            return None
        return {k:doc[k] for k in ("branch","commit","component","state","environment","image","at")}
    except (ValueError,KeyError,OSError,TypeError,RecursionError):
        return None


def guidance(words):
    """These files ship with the reviewed overlay. Never read a user-selected path."""
    if os.getenv("MINIMOI_CARD_READS") == "1":
        from . import card_reads
        if card_reads.enabled():
            from .technical_partner import guidance as technical
            return technical(words, read())
    if not read():
        return ""
    docs = []
    if re.search(r"\b(specs?|specifications?|package 43|communication framework|deployment)\b", words, re.I):
        docs.append("SPEC.md")
    if re.search(r"\b(listeners?|connectors?|pickup|handoffs?|resend)\b", words, re.I):
        docs.append("LISTENER.md")
    parts = []
    for doc in docs:
        try:
            data = (Path(__file__).parent / "flow43" / doc).read_text()
        except OSError:
            continue
        parts.append("Reviewed reference, not live status. coordination/integration/twins/" + doc + "\n" + data[:4800])
    return "\n".join(parts)
