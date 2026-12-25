"""Fresh-process restore + Office reopen. Invoked only by test_b14_restore. No keys on stdout."""
import json
import sys
from hashlib import sha256
from pathlib import Path

from core.shared_files.artifacts import inspect, reopen, scan
from core.shared_files.broker import Context
from core.shared_files.providers import import_offline


def main(root):
    root = Path(root)
    expect = json.loads((root / "expect.json").read_text())
    target = import_offline((root / "key").read_bytes(), root / "snapshot")
    mc = Context("MC", owner="fixture")
    if target.grants:
        raise SystemExit("grants leaked into restore")
    denied = False
    try:
        target.read(mc, expect["probe"])
    except PermissionError:
        denied = True
    if not denied:
        raise SystemExit("restored bytes were readable before reauthorize")
    target.grant("MC", "Professional", {"read"})
    target.grant("MC", "Planning", {"read"})
    rows = []
    for item in expect["versions"]:
        version = target.versions[item["ref"]]
        scan(version.data, item["format"])
        text = reopen(item["format"], version.data)
        structure = inspect(item["format"], version.data)
        digest = sha256(version.data).hexdigest()
        if digest != item["digest"] or text != item["text"]:
            raise SystemExit(f"integrity {item['ref']}")
        if item["format"] == "pptx" and structure.get("slides", 0) < 3:
            raise SystemExit("pptx slides")
        if item["format"] == "xlsx":
            cells = structure["cells"]
            if cells["B1"] != ["n", 42] and cells["B1"] != ("n", 42):
                if list(cells["B1"]) != ["n", 42]:
                    raise SystemExit("xlsx types")
        if item["format"] == "docx" and "Background" not in structure.get("headings", []):
            raise SystemExit("docx headings")
        if item["format"] == "pdf" and "Independent readable page" not in structure["pages"][0]:
            raise SystemExit("pdf text")
        if version.parent != item["parent"] or list(version.sources) != item["sources"]:
            raise SystemExit("ancestry")
        rows.append({"ref": item["ref"], "format": item["format"], "digest": digest, "text": text})
    conflict = target.versions[expect["conflict"]]
    if conflict.kind != "Conflict":
        raise SystemExit("conflict")
    print(json.dumps({
        "ok": True,
        "count": len(rows),
        "denied_before_grant": True,
        "conflict": conflict.ref,
        "pending": sorted(target.pending),
        "rows": rows,
    }))


if __name__ == "__main__":
    main(sys.argv[1])
