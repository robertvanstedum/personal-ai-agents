"""Read-only gateway alias check. Prints alias, model, reason, and digest. No keys."""

from __future__ import annotations

import hashlib
import json
import re
import sys

PROVIDERS = ("anthropic", "openai", "ollama", "xai")
NAME = re.compile(r"^  - model_name:\s+(\S+)")
ANCHOR = re.compile(r"&([A-Za-z0-9-]+)")
MERGE = re.compile(r"<<:\s*\*([A-Za-z0-9-]+)")
MODEL = re.compile(r"(?<!base_)(?<!_)model:\s*([A-Za-z0-9_.:/-]+)")


def claimed(label):
    parts = set(re.split(r"[-_]", label.lower()))
    found = [provider for provider in PROVIDERS if provider in parts]
    return found[0] if len(found) == 1 else None


def parse_routes(text):
    anchors = {}
    routes = []
    current = None

    def finish():
        if current is None or not current["name"]:
            return
        model = current["model"] or anchors.get(current["merge"] or "")
        if current["anchor"] and model:
            anchors[current["anchor"]] = model
        routes.append({
            "alias": current["name"],
            "model": model,
            "missing_target": bool(current["merge"]) and model is None,
        })

    for raw in text.splitlines():
        line = raw.split("#", 1)[0].rstrip()
        named = NAME.match(line)
        if named:
            finish()
            current = {"name": named.group(1), "model": None, "anchor": None, "merge": None}
            continue
        if current is None or not line.strip():
            continue
        anchor = ANCHOR.search(line)
        if anchor and "<<" not in line:
            current["anchor"] = anchor.group(1)
        merge = MERGE.search(line)
        if merge:
            current["merge"] = merge.group(1)
        model = MODEL.search(line)
        if model and "model_name" not in line:
            current["model"] = model.group(1)
    finish()
    return routes


def source_digest(text):
    """Git blob id of the exact text, so a snapshot can be compared with origin/main."""
    data = text.encode()
    return hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()


def classify(text):
    digest = source_digest(text)
    rows = []
    for route in parse_routes(text):
        if route["missing_target"]:
            reason = "missing_target"
            model = "missing"
        else:
            model = route["model"] or "missing"
            provider = model.split("/", 1)[0]
            claim = claimed(route["alias"])
            if claim is None:
                reason = "neutral"
            elif claim != provider:
                reason = "mismatch"
            else:
                reason = "match"
        rows.append({
            "alias": route["alias"],
            "model": model,
            "reason": reason,
            "source_digest": digest,
        })
    return rows


def main(argv):
    source = argv[1] if len(argv) > 1 else "-"
    text = sys.stdin.read() if source == "-" else open(source).read()
    json.dump(classify(text), sys.stdout)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main(sys.argv)
