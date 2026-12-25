"""B13/T14 document create, revise, reopen. Synthetic MC/CoS only."""
from hashlib import sha256
from pathlib import Path
from zipfile import ZipFile
from io import BytesIO
import json
import os
import subprocess
import sys

import pytest
from cryptography.fernet import Fernet

from core.shared_files.artifacts import generate, inspect, reopen, scan
from core.shared_files.broker import Broker, Context, uid
from core.shared_files.providers import snapshot, restore, digest

HERE = Path(__file__).resolve().parent
# The committed files in samples/ are kept evidence; the tests write their own copies to a temporary folder.
mc, cos = Context("MC", owner="fixture"), Context("CoS", owner="fixture")
FORMATS = ("pptx", "docx", "xlsx", "pdf")


@pytest.fixture
def store():
    return Broker(owner="fixture")


def sources(store):
    return (store.draft.ref, store.private.ref)


def record(version, extension):
    return {
        "file": version.file,
        "revision": version.revision,
        "parent": version.parent,
        "author": version.author,
        "sources": list(version.sources),
        "size": len(version.data),
        "format": extension,
        "digest": sha256(version.data).hexdigest(),
        "kind": version.kind,
        "ref": version.ref,
    }


def test_mc_creates_cos_revises_and_reverse(store, tmp_path):
    refs = sources(store)
    text = "MiniMoi briefing"
    ledger = []
    for extension in FORMATS:
        first_author, second_author = (mc, cos) if extension != "pdf" else (cos, mc)
        v1 = store.save(first_author, uid(), generate(extension, text),
                        space="Professional", name=f"Brief.{extension}", sources=refs)
        preview = inspect(extension, v1.data)
        v2 = store.save(second_author, uid(), generate(extension, text + " revised"), base=v1.ref)
        assert v1.ref != v2.ref and store.read(mc, v1.ref).data == v1.data
        assert v2.parent == v1.ref and v2.sources == refs
        assert v2.file == v1.file
        assert v1.author == first_author.actor and v2.author == second_author.actor
        assert reopen(extension, v1.data) == text
        assert reopen(extension, v2.data) == text + " revised"
        if extension == "pptx":
            assert preview["slides"] >= 3
            assert preview["reader"] == "zip-xml"
        if extension == "docx":
            assert "Background" in preview["headings"] and "Decision" in preview["headings"]
        if extension == "xlsx":
            assert preview["cells"]["B1"] == ("n", 42)
            assert preview["cells"]["C1"] == ("n", 3.5)
            assert preview["cells"]["D1"] == ("s", "=B1+C1")
        if extension == "pdf":
            assert "Independent readable page" in preview["pages"][0]
            assert preview["reader"] == "pypdf"
        (tmp_path / f"{extension}-v1.{extension}").write_bytes(v1.data)
        (tmp_path / f"{extension}-v2.{extension}").write_bytes(v2.data)
        (tmp_path / f"{extension}-preview.json").write_text(json.dumps(
            {"v1": record(v1, extension), "v2": record(v2, extension),
             "preview_v1": {k: v for k, v in preview.items() if k != "cells"} |
             ({"cells": {c: list(val) for c, val in preview.get("cells", {}).items()}} if "cells" in preview else {})
             }, indent=2) + "\n")
        ledger.extend([record(v1, extension), record(v2, extension)])
    (tmp_path / "ledger.json").write_text(json.dumps(ledger, indent=2) + "\n")
    assert {row["author"] for row in ledger} == {"MC", "CoS"}


def test_reopen_after_fresh_process(store, tmp_path):
    refs = sources(store)
    created = []
    for extension in FORMATS:
        v1 = store.save(mc, uid(), generate(extension, "seed"),
                        space="Professional", name=f"Note.{extension}", sources=refs)
        v2 = store.save(cos, uid(), generate(extension, "seed revised"), base=v1.ref)
        created.append((v1.ref, v2.ref, extension, v1.data, v2.data))
    key = Fernet.generate_key()
    archive = tmp_path / "history"
    snapshot(store, key, archive)
    payload = archive.read_bytes()
    (tmp_path / "key").write_bytes(key)
    (tmp_path / "blob").write_bytes(payload)
    code = r"""
import sys
from pathlib import Path
from cryptography.fernet import Fernet
sys.path.insert(0, sys.argv[1])
from core.shared_files.artifacts import reopen, inspect
from core.shared_files.providers import restore
root = Path(sys.argv[2])
files = restore(root.joinpath('key').read_bytes(), root/'blob')
checks = []
for ref, extension, expected in eval(sys.argv[3]):
    got = reopen(extension, files[ref].data)
    structure = inspect(extension, files[ref].data)
    checks.append((got == expected, structure.get('slides') or structure.get('reader')))
print(repr(checks))
"""
    expected = [(v2, ext, "seed revised") for _, v2, ext, _, _ in created]
    expected += [(v1, ext, "seed") for v1, _, ext, _, _ in created]
    result = subprocess.run(
        [sys.executable, "-B", "-c", code, str(HERE), str(tmp_path), repr(expected)],
        capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    checks = eval(result.stdout.strip().splitlines()[-1])
    assert all(ok for ok, _ in checks)


@pytest.mark.parametrize("fault", [
    "unsupported", "malformed", "incomplete", "active-macro", "external-rel", "duplicate",
    "interrupted", "same-name", "concurrent",
])
def test_faults_preserve_last_good(store, monkeypatch, fault):
    refs = sources(store)
    good = store.save(mc, uid(), generate("docx", "keep"),
                      space="Professional", name="Keep.docx", sources=refs)
    before = dict(store.versions)
    if fault == "unsupported":
        with pytest.raises(ValueError):
            store.save(mc, uid(), b"MZ", space="Professional", name="Keep.exe", sources=refs)
    elif fault == "malformed":
        with pytest.raises(ValueError):
            store.save(mc, uid(), b"not-a-zip", space="Professional", name="Bad.pptx", sources=refs)
    elif fault == "incomplete":
        with pytest.raises(ValueError):
            generate("pdf", "")
    elif fault == "active-macro":
        data = generate("xlsx", "keep")
        buf = BytesIO()
        with ZipFile(BytesIO(data)) as src, ZipFile(buf, "w") as dst:
            for item in src.namelist():
                dst.writestr(item, src.read(item))
            dst.writestr("xl/vbaProject.bin", b"macro")
        with pytest.raises(ValueError, match="Active"):
            scan(buf.getvalue(), "xlsx")
        with pytest.raises(ValueError):
            store.save(mc, uid(), buf.getvalue(), space="Professional", name="Macro.xlsx", sources=refs)
    elif fault == "external-rel":
        data = generate("pptx", "keep")
        buf = BytesIO()
        with ZipFile(BytesIO(data)) as src, ZipFile(buf, "w") as dst:
            for item in src.namelist():
                body = src.read(item)
                if item.endswith(".rels"):
                    body = body.replace(
                        b"</Relationships>",
                        b'<Relationship Id="rId9" Type="http://example/hyperlink" '
                        b'Target="https://evil.example" TargetMode="External"/></Relationships>')
                dst.writestr(item, body)
        with pytest.raises(ValueError, match="External"):
            store.save(mc, uid(), buf.getvalue(), space="Professional", name="Link.pptx", sources=refs)
    elif fault == "duplicate":
        op = uid()
        payload = generate("pdf", "same")
        a = store.save(mc, op, payload, space="Professional", name="Copy.pdf", sources=refs)
        assert store.save(mc, op, payload, space="Professional", name="Copy.pdf", sources=refs) == a
        with pytest.raises(ValueError, match="mismatch"):
            store.save(mc, op, generate("pdf", "other"), space="Professional",
                       name="Copy.pdf", sources=refs)
    elif fault == "interrupted":
        original = store.add
        def boom(*args, **kwargs):
            raise OSError("interrupted save")
        monkeypatch.setattr(type(store), "add", boom)
        with pytest.raises(OSError):
            store.save(cos, uid(), generate("docx", "lost"), base=good.ref)
        monkeypatch.undo()
    elif fault == "same-name":
        with pytest.raises(ValueError, match="another"):
            store.save(cos, uid(), generate("docx", "other"),
                       space="Professional", name="Keep.docx", sources=refs)
        with pytest.raises(ValueError, match="another"):
            store.save(cos, uid(), generate("docx", "other"),
                       space="Professional", name="keep.docx", sources=refs)
    elif fault == "concurrent":
        a = store.save(mc, uid(), generate("docx", "mc-edit"), base=good.ref)
        b = store.save(cos, uid(), generate("docx", "cos-edit"), base=good.ref)
        assert a.kind != "Conflict" and b.kind == "Conflict"
        assert store.read(mc, good.ref).data == good.data
        assert store.read(mc, a.ref).data == a.data
        assert store.read(mc, b.ref).data == b.data
        assert b.parent == good.ref
        return
    assert store.versions[good.ref] == good
    if fault != "duplicate":
        assert store.read(mc, good.ref).data == good.data
    if fault == "interrupted":
        assert store.versions == before


def test_zip_preview_is_independent_of_office_sdks():
    data = generate("pptx", "Deck")
    names = ZipFile(BytesIO(data)).namelist()
    assert sum(1 for name in names if name.startswith("ppt/slides/slide") and name.endswith(".xml")
               and "/_rels/" not in name) == 3
    sheet = generate("xlsx", "Grid")
    xml = ZipFile(BytesIO(sheet)).read("xl/worksheets/sheet1.xml")
    assert b"<f>" not in xml
    assert b't="s"' in xml and b"42" in xml
