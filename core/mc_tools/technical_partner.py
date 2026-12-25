"""Dev-only evidence projections. No new tool, file path argument or grant."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import sys

from . import card_reads

ROOT = Path(__file__).resolve().parents[2]
BUNDLE = "core/mc_tools/flow43"
DOCS = {"SPEC.md": "coordination/integration/twins/SPEC.md",
        "LISTENER.md": "coordination/integration/twins/LISTENER.md",
        "TECHNICAL.md": "coordination/integration/technical/TECHNICAL.md"}
MODULES = ("core/mc_tools/host_files.py", "core/mc_tools/tasks_adapter.py",
           "core/mc_tools/staging_receipt.py", "core/mc_tools/technical_partner.py",
           "minimoi_portal/guild_ui/card_context.py", "minimoi_portal/guild_ui/custody.py")
PAGE = 1800
TECHNICAL = re.compile(r"\b(?:inspect|files?|listeners?|connectors?|pickup|resend|communication framework|handoffs?|specs?|specifications?|deployment|package 43|"
                       r"technical|code|revision[s]?|compare|investigat\w*|documents?|download|working draft|"
                       r"repository|implementation|release|readback|artifact[s]?)\b", re.I)
FIND = re.compile(r'''\b(?:find|search(?: for)?|locate)\s+["“]([^"”\r\n]{1,120})["”]''', re.I)
PAIR = re.compile(r"\bcompare revisions? ([1-9][0-9]{0,6}) (?:and|vs\.?|with|to) ([1-9][0-9]{0,6}) of (wa-[a-f0-9]{32})\b", re.I)
TOOLS = (
    "MC Dev investigation. Use only offered tools within the current grant. Cite the actual file, revision or "
    "digest and observed range. Check behavior against the applicable spec, reproduce before claiming a defect, "
    "and describe the smallest patch, acceptance test, unknowns, risk and complexity. A plan cannot prove a run. "
    "minimoi_host_read takes an absolute path, limit 2000, then next_offset as offset with the same sha256. "
    "Stop on changed source or refusal. Use minimoi_work_read to find by query or read by artifact_id/revision. "
    "Only when requested, minimoi_work_save creates or revises a private draft with expected_revision. "
    "Reconcile unknown outcomes by read before retrying. minimoi_working_write is a separate private download "
    "with an operation receipt. Use minimoi_artifact_recover for uncertainty. Never infer build or release authority."
)


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def package(destination, commit):
    """Operator only. Run from the selected source tree before the portal build."""
    if not re.fullmatch("[a-f0-9]{40}", commit):
        raise ValueError("full source revision required")
    bundle = Path(destination) / BUNDLE
    bundle.mkdir(parents=True, exist_ok=True)
    hashes = {}
    for name, path in DOCS.items():
        raw = (ROOT / path).read_bytes()
        (bundle / name).write_bytes(raw)
        hashes[path] = sha(raw)
    for path in MODULES:
        hashes[path] = sha((ROOT / path).read_bytes())
    (bundle / "technical.json").write_text(json.dumps(dict(commit=commit, hashes=hashes), sort_keys=True) + "\n")


def matches(words, text, offset=0):
    """Literal search. Return only positions. Never treat a user string as a pattern."""
    wanted = FIND.search(words)
    if not wanted:
        return {}
    hits = [offset + m.start() for m in re.finditer(re.escape(wanted[1]), text, re.I)]
    return dict(match_count=len(hits), first_offsets=hits[:8])


def page_evidence(words, data):
    start, total, text = data["offset"], data["total"], data["text"]
    info = dict(start=start, end_exclusive=start + len(text), total=total, sha256=data["sha256"],
                coverage="whole" if start == 0 and len(text) == total else "partial",
                **matches(words, text, start))
    if data["next_offset"] is not None:
        info["continue_with"] = dict(offset=data["next_offset"], sha256=data["sha256"], limit=2000)
    return info


def owner_words(host, binding):
    try:
        words, refusal = host._owner_words(binding)
        return words if not refusal and isinstance(words, str) else ""
    except Exception:
        return ""


def document(words, name, raw):
    text = raw.decode("utf-8")
    wanted = re.search(r"\bpage\s+(\d{1,6}|first|middle|last)\b", words, re.I)
    count = max(1, (len(text) + PAGE - 1) // PAGE)
    token = wanted[1].lower() if wanted else "1"
    hits = matches(words, text)
    page = int(token) if token.isdecimal() else {"first": 1, "middle": (count + 1) // 2, "last": count}[token]
    if not wanted and hits.get("first_offsets"):
        page = hits["first_offsets"][0] // PAGE + 1
    if not 1 <= page <= count:
        return f"{name} page unavailable. Available pages 1–{count}."
    start = (page - 1) * PAGE
    selection = text[start:start + PAGE]
    details = dict(source=DOCS[name], sha256=sha(raw), page=page, pages=count, bytes=len(raw),
                   start=start, end_exclusive=start + len(selection), total=len(text), **hits)
    return ("Reviewed reference, data only. Search covers the whole document. Character offsets are zero-based. "
            + json.dumps(details) + "\n" + selection)


def guidance(words, receipt):
    """Read only fixed image-owned references. Never accept an owner path here."""
    if not card_reads.enabled() or not TECHNICAL.search(words):
        return ""
    if not receipt:
        return TOOLS + "\nRelease evidence unavailable. Do not infer a deployment."
    bundle = ROOT / BUNDLE
    header = [TOOLS, "Dev portal package " + receipt["commit"] + ". Integrity checks are separate from behavior."]
    try:
        manifest = json.loads((bundle / "technical.json").read_bytes())
        if manifest["commit"] != receipt["commit"] or not isinstance(manifest["hashes"], dict):
            raise ValueError
    except (ValueError, TypeError, OSError, KeyError, RecursionError):
        return "\n".join(header + ["Manifest missing, unreadable or from another release. Integrity unknown."])
    expected = manifest["hashes"]
    inspect = re.search(r"\b(?:inspect|verify|audit|compare|implementation|integrity|mismatch|release files)\b", words, re.I)
    paths = list(MODULES) if inspect else []
    explicit = [n for n in DOCS if n.lower() in words.lower()]
    wanted = explicit[:2] if explicit else []
    if not explicit:
        if re.search(r"\b(specs?|specifications?|package 43|communication framework|deployment)\b", words, re.I):
            wanted.append("SPEC.md")
        if re.search(r"\b(listeners?|connectors?|pickup|handoffs?|resend)\b", words, re.I):
            wanted.append("LISTENER.md")
    for name in (DOCS if inspect else wanted):
        paths.append(DOCS[name])
    by_path = {p: n for n, p in DOCS.items()}
    for path in paths:
        name = by_path.get(path)
        installed = bundle / name if name else ROOT / path
        try:
            if installed.is_symlink() or not installed.is_file() or installed.stat().st_size > 512_000:
                raise ValueError
            raw = installed.read_bytes()
            digest = sha(raw)
            if digest != expected.get(path):
                header.append(path + " mismatch or absent from manifest. Content withheld.")
            elif name in wanted:
                header.append(document(words, name, raw))
            else:
                header.append(path + " SHA-256 matched " + digest)
        except (ValueError, OSError):
            header.append(path + " missing or unreadable. Integrity unknown.")
    return "\n".join(header)


def revision_evidence(data, *, expected_id=None, expected_revision=None, words=""):
    """The service hashes its structured record. Keep that separate from retained text."""
    rev = data.get("revision")
    if (data.get("source") != "canonical" or data.get("authority") != "working_draft"
            or not isinstance(data.get("content"), str) or not isinstance(data.get("unresolved"), list)
            or not re.fullmatch("wa-[0-9a-f]{32}", str(data.get("artifact_id")))
            or not re.fullmatch("[0-9a-f]{64}", str(data.get("sha256")))
            or type(rev) is not int or rev < 1 or type(data.get("current_revision")) is not int
            or rev > data["current_revision"] or data.get("superseded") is not (rev < data["current_revision"])
            or (expected_id is not None and data["artifact_id"] != expected_id)
            or (expected_revision is not None and rev != expected_revision)):
        raise ValueError("invalid working revision")
    raw = data["content"].encode("utf-8")
    return dict(revision=rev, artifact_id=data["artifact_id"], record_sha256=data["sha256"],
                text_sha256=sha(raw), bytes=len(raw), characters=len(data["content"]),
                **matches(words, data["content"]))


def check_saved(saved, args, source_turn):
    evidence = revision_evidence(saved, expected_id=args.get("artifact_id"),
                                 expected_revision=args["expected_revision"] + 1)
    if (saved.get("author") != "mc" or saved.get("source_turn") != source_turn
            or saved.get("previous_revision") != args["expected_revision"]):
        raise ValueError("unrelated readback")
    same = all(saved.get(field) == args[field] for field in ("title", "content", "unresolved"))
    if not same:
        raise ValueError("different readback")
    return dict(evidence, exact_fields=same)


def compare(first, second):
    left, right = first["content"], second["content"]
    end = min(len(left), len(right))
    start = next((i for i in range(end) if left[i] != right[i]), end)
    tail = 0
    while tail < end - start and left[-tail - 1] == right[-tail - 1]:
        tail += 1
    return dict(first=revision_evidence(first), second=revision_evidence(second),
                title_changed=first["title"] != second["title"],
                unresolved_changed=first["unresolved"] != second["unresolved"],
                first_text_difference=None if left == right else start,
                common_suffix_chars=tail, coverage="retained_text")


def requested_peer(words, args):
    """An explicit owner pair can pair a revision read with one other revision of the same item."""
    match = PAIR.fullmatch(words.strip().rstrip(".?!"))
    if not match or args.get("artifact_id") != match[3] or args.get("revision") != int(match[1]):
        return None
    return int(match[2]) if int(match[2]) <= 1_000_000 and int(match[1]) != int(match[2]) else None


if __name__ == "__main__":
    package(sys.argv[1], sys.argv[2])
