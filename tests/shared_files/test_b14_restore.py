"""B14/T15 independent restore rehearsal. Separate ephemeral key, no live S3."""
from base64 import b64decode
from pathlib import Path
import json
import os
import subprocess
import sys

import pytest
from cryptography.fernet import Fernet, InvalidToken

from core.shared_files.archive import archive, recover, materialize, compare, Generations
from core.shared_files.artifacts import generate, reopen
from core.shared_files.broker import Broker, Context, uid
from core.shared_files.dropbox_adapter import Gap
from core.shared_files.providers import snapshot, import_offline, digest
from test_file_archive import Vault, populate

pytest_plugins = ["test_file_receipts"]

HERE = Path(__file__).resolve().parent
mc, cos = Context("MC", owner="fixture"), Context("CoS", owner="fixture")
FORMATS = ("pptx", "docx", "xlsx", "pdf")


def test_dropbox_restore_empty_dir_fresh_process(case, tmp_path):
    adapter = populate(case)
    vault = Vault()
    key = Fernet.generate_key()
    receipt = archive(adapter, vault.create, vault.read, key)
    folder = adapter.folder
    expected = recover(vault.read, receipt, key, "fixture", folder)
    adapter.transport.content.clear()
    adapter.transport.events.clear()
    adapter.db.close()
    adapter.receipts.db.close()
    blob = tmp_path / "sealed"
    blob.write_bytes(vault.objects[receipt.key])
    (tmp_path / "receipt.json").write_text(json.dumps({
        "key": receipt.key, "version": receipt.version, "checksum": receipt.checksum,
        "folder": folder.__dict__,
    }))
    (tmp_path / "key").write_bytes(key)
    empty = tmp_path / "empty"
    code = r"""
import json, sys
from pathlib import Path
from dataclasses import dataclass
sys.path.insert(0, sys.argv[1])
from core.shared_files.archive import recover, materialize, Receipt
root = Path(sys.argv[2])
meta = json.loads((root/'receipt.json').read_text())
@dataclass(frozen=True)
class Folder:
    account: str; app: str; folder_id: str; root: str; workspace: str
def reader(name, version):
    assert name == meta['key'] and version == meta['version']
    return (root/'sealed').read_bytes()
doc = recover(reader, Receipt(meta['key'], meta['version'], meta['checksum']),
              (root/'key').read_bytes(), 'fixture', Folder(**meta['folder']))
report = materialize(doc, root/'empty')
print(json.dumps({'n': len(report), 'complete': (root/'empty'/'MANIFEST.json').is_file()}))
"""
    result = subprocess.run(
        [sys.executable, "-B", "-c", code, str(HERE), str(tmp_path)],
        capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout.strip().splitlines()[-1])
    assert out["complete"] is True and out["n"] == len(expected["rows"])
    restored = recover(lambda n, v: blob.read_bytes(), receipt, key, "fixture", folder)
    assert [r["ref"] for r in restored["rows"]] == [r["ref"] for r in expected["rows"]]
    for row in restored["rows"]:
        if row["bytes"] is None:
            assert row["metadata"]["deleted"] is True
        else:
            data = b64decode(row["bytes"])
            assert digest(data) == row["metadata"]["sha256"]
            (tmp_path / "reopen" / row["ref"]).parent.mkdir(parents=True, exist_ok=True)


def test_office_versions_conflict_pending_reauthorize(tmp_path):
    store = Broker(owner="fixture")
    refs = (store.draft.ref, store.private.ref)
    created = []
    for extension in FORMATS:
        v1 = store.save(mc, uid(), generate(extension, "one"), space="Professional",
                        name=f"Pack.{extension}", sources=refs)
        v2 = store.save(cos, uid(), generate(extension, "two"), base=v1.ref)
        created.append((extension, v1, v2))
    conflict = store.save(mc, uid(), generate("docx", "other"), base=created[1][1].ref)
    assert conflict.kind == "Conflict"
    store.pending.add(store.draft.file)
    key = Fernet.generate_key()
    archive_path = tmp_path / "broker"
    snapshot(store, key, archive_path)
    target = import_offline(key, archive_path)
    assert not target.grants
    assert target.search(mc) == []
    with pytest.raises(PermissionError):
        target.read(mc, created[0][2].ref)
    assert target.pending == store.pending
    assert target.checked  # restored clock is local; not a provider freshness proof
    target.online = True
    target.grant("MC", "Professional", {"read"})
    target.grant("MC", "Planning", {"read"})
    for extension, v1, v2 in created:
        assert reopen(extension, target.read(mc, v1.ref).data) == "one"
        assert reopen(extension, target.read(mc, v2.ref).data) == "two"
        assert target.versions[v1.ref].parent == v1.parent
        assert target.versions[v2.ref].sources == refs
        assert digest(target.read(mc, v2.ref).data) == digest(v2.data)
    assert target.read(mc, conflict.ref).kind == "Conflict"
    report = []
    for extension, v1, v2 in created:
        for version in (v1, v2):
            report.append({
                "ref": version.ref, "format": extension, "author": version.author,
                "digest": digest(version.data),
                "restored": digest(target.versions[version.ref].data),
                "match": version.data == target.versions[version.ref].data,
            })
    (tmp_path / "comparison.json").write_text(json.dumps(report, indent=2) + "\n")
    assert all(row["match"] for row in report)
    HERE.joinpath("samples").mkdir(exist_ok=True)
    HERE.joinpath("samples", "comparison.json").write_text(json.dumps(report, indent=2) + "\n")


@pytest.mark.parametrize("fault", [
    "missing-object", "damaged-bytes", "wrong-key", "truncated", "interrupted",
    "duplicate", "partial-rollback",
])
def test_failed_restore_keeps_previous_generation(case, tmp_path, fault):
    adapter = populate(case)
    vault = Vault()
    key = Fernet.generate_key()
    receipt = archive(adapter, vault.create, vault.read, key)
    folder = adapter.folder
    gens = Generations(tmp_path / "gens")
    document = recover(vault.read, receipt, key, "fixture", folder)
    dest, previous, report = gens.install(document)
    assert previous is None and gens.current() == dest
    first = compare(report, report)
    assert first["complete"] is True
    if fault == "missing-object":
        del vault.objects[receipt.key]
        with pytest.raises(Exception):
            recover(vault.read, receipt, key, "fixture", folder)
    elif fault == "damaged-bytes":
        vault.objects[receipt.key] += b"x"
        with pytest.raises(Gap):
            recover(vault.read, receipt, key, "fixture", folder)
    elif fault == "wrong-key":
        with pytest.raises(InvalidToken):
            recover(vault.read, receipt, Fernet.generate_key(), "fixture", folder)
    elif fault == "truncated":
        bad = dict(document)
        bad["rows"] = document["rows"][:1] + document["rows"][2:]
        with pytest.raises(Gap):
            gens.install(bad)
    elif fault == "interrupted":
        def boom(*args, **kwargs):
            raise OSError("write interrupted")
        original = Path.write_bytes
        Path.write_bytes = boom
        try:
            with pytest.raises(OSError):
                gens.install(document)
        finally:
            Path.write_bytes = original
        assert not (tmp_path / "gens" / "staging").exists()
    elif fault == "duplicate":
        dest2, prev2, report2 = gens.install(document)
        assert prev2 == dest and gens.current() == dest2
        assert dest.is_dir() and dest2.is_dir()
        assert compare(report, report2)["complete"] is True
        return
    elif fault == "partial-rollback":
        broken = dict(document)
        broken["rows"] = list(document["rows"]) + [{
            "logical": "x", "ref": "x.y",
            "metadata": {**document["rows"][-1]["metadata"], "file_id": "nope", "rev": "nope",
                         "parent": "missing", "deleted": False, "sha256": "0"*64, "size": 1},
            "bytes": "YQ==",
        }]
        with pytest.raises(Gap):
            gens.install(broken)
    assert gens.current() == dest
    assert dest.is_dir() and (dest / "MANIFEST.json").is_file()


def test_incomplete_cannot_become_active(tmp_path):
    gens = Generations(tmp_path / "gens")
    gens.pointer.write_text(str(tmp_path / "missing"))
    assert gens.current() is None


def test_office_restore_and_reopen_in_fresh_process(tmp_path):
    """One child process restores the snapshot and reopens every Office version."""
    store = Broker(owner="fixture")
    refs = (store.draft.ref, store.private.ref)
    expect = {"versions": [], "sources": list(refs)}
    for extension in FORMATS:
        v1 = store.save(mc, uid(), generate(extension, "one"), space="Professional",
                        name=f"Pack.{extension}", sources=refs)
        v2 = store.save(cos, uid(), generate(extension, "two"), base=v1.ref)
        for version, text in ((v1, "one"), (v2, "two")):
            expect["versions"].append({
                "ref": version.ref, "format": extension, "text": text,
                "digest": digest(version.data), "parent": version.parent,
                "sources": list(version.sources), "author": version.author,
            })
    conflict = store.save(mc, uid(), generate("docx", "other"), base=expect["versions"][2]["ref"])
    assert conflict.kind == "Conflict"
    store.pending.add(store.draft.file)
    expect["probe"] = expect["versions"][1]["ref"]
    expect["conflict"] = conflict.ref
    expect["pending"] = sorted(store.pending)
    key = Fernet.generate_key()
    snapshot(store, key, tmp_path / "snapshot")
    store.versions.clear()
    store.online = False
    (tmp_path / "key").write_bytes(key)
    (tmp_path / "expect.json").write_text(json.dumps(expect))
    env = os.environ.copy()
    root = str(HERE.parents[1])
    env["PYTHONPATH"] = root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    result = subprocess.run(
        [sys.executable, "-B", str(HERE / "rehearse_e2e.py"), str(tmp_path)],
        cwd=root, env=env, capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr
    out = json.loads(result.stdout.strip().splitlines()[-1])
    assert out["ok"] is True and out["denied_before_grant"] is True
    assert out["count"] == 8 and out["conflict"] == conflict.ref
    assert out["pending"] == expect["pending"]
    assert [row["digest"] for row in out["rows"]] == [v["digest"] for v in expect["versions"]]
    assert "key" not in result.stdout.lower()
    (tmp_path / "e2e-restore.json").write_text(json.dumps(out, indent=2) + "\n")
