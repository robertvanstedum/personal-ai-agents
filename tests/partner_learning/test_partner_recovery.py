"""Mechanical shelf, byte and keyword checks only. See specs/partner-recovery-p2.md."""
import hashlib
import json
import sqlite3
import sys

import pytest

from scripts.partner_learning import __main__ as app, recovery


@pytest.fixture
def inputs(tmp_path):
    shelf = tmp_path / "shelf"
    (shelf / "_ledger").mkdir(parents=True)
    row = dict(id="private-id", provider="minimoi-mc", kind="session", dir="private-folder")
    (shelf / "_ledger/source_index.json").write_text(json.dumps({"key": row}))
    rel = "sessions-raw/private-folder/private-folder.md"
    current = shelf / rel
    current.parent.mkdir(parents=True)
    current.write_bytes(b"private-bytes")
    index = tmp_path / "index"
    db = sqlite3.connect(index)
    db.executescript("""
        CREATE TABLE records(record_id PRIMARY KEY, provider, rel, edition_hash, file_sha256, state, chunks, kind, canary);
        CREATE TABLE chunks(id INTEGER PRIMARY KEY, record_id, rel, edition_hash, canary);
        CREATE VIRTUAL TABLE fts USING fts5(body,content='');
        INSERT INTO fts(rowid,body) VALUES(1,'token');
    """)
    db.execute("INSERT INTO records VALUES('private-id','minimoi-mc',?,'edition',?,'indexed',1,'session',0)",
               (rel, hashlib.sha256(current.read_bytes()).hexdigest()))
    db.execute("INSERT INTO chunks VALUES(1,'private-id',?,'edition',0)", (rel,))
    db.commit()
    db.close()
    return shelf, index, current


def test_read_only_command(inputs, monkeypatch, capsys):
    shelf, index, _ = inputs
    before = index.read_bytes()
    monkeypatch.setattr(sys, "argv", ["app", str(shelf), "recovery-check", str(index)])
    app.main()
    output = capsys.readouterr().out
    assert "private" not in output
    data = json.loads(output)["partners"]
    assert data["minimoi-mc"]["search"] == {"aligned": 1}
    assert data["minimoi-mc"]["copy"] == {"unchecked": 1}
    assert data["minimoi-cos"]["catalogued"] == 0
    assert before == index.read_bytes() and not (shelf / ".lock").exists()


@pytest.mark.parametrize("sql,status", [
    ("DELETE FROM records", "absent"),
    ("UPDATE records SET file_sha256='other'", "different_bytes"),
    ("UPDATE records SET state='held'", "not_indexed"),
    ("UPDATE records SET canary=1", "identity_mismatch"),
    ("UPDATE chunks SET edition_hash='old'", "passage_gap"),
    ("UPDATE chunks SET id=2", "passage_gap"),
    ("UPDATE records SET chunks=2", "passage_gap"),
    ("DELETE FROM chunks", "passage_gap"),
])
def test_search_gaps(inputs, sql, status):
    shelf, index, _ = inputs
    with sqlite3.connect(index) as db:
        db.execute(sql)
    assert recovery.check(shelf, index)["partners"]["minimoi-mc"]["search"] == {status: 1}


def test_copy_is_separate(inputs, tmp_path):
    shelf, index, current = inputs
    other = tmp_path / "other"
    file = other / current.relative_to(shelf)
    file.parent.mkdir(parents=True)
    for data, expected in [(None, "missing"), (b"old", "different_bytes"), (current.read_bytes(), "same_bytes")]:
        if data:
            file.write_bytes(data)
        assert recovery.check(shelf, index, other)["partners"]["minimoi-mc"]["copy"] == {expected: 1}
    file.unlink()
    file.hardlink_to(current)
    for path in (other, shelf):
        with pytest.raises(ValueError):
            recovery.check(shelf, index, path)


def test_missing_and_links(inputs):
    shelf, index, current = inputs
    current.unlink()
    assert recovery.check(shelf, index)["partners"]["minimoi-mc"]["search"] == {"missing_file": 1}
    current.symlink_to(index)
    with pytest.raises(ValueError):
        recovery.check(shelf, index)


def test_catalogue_integrity(inputs):
    shelf, index, _ = inputs
    path = shelf / "_ledger/source_index.json"
    entry = json.loads(path.read_bytes())["key"]
    for obj in ({"a": entry, "b": entry}, {"a": dict(entry, dir="..")}):
        path.write_text(json.dumps(obj))
        with pytest.raises(ValueError):
            recovery.check(shelf, index)


def test_change_during_check(inputs, monkeypatch):
    shelf, index, current = inputs
    check = recovery._coverage

    def mutate(*args):
        current.write_bytes(b"longer changed file")
        return check(*args)

    monkeypatch.setattr(recovery, "_coverage", mutate)
    with pytest.raises(ValueError, match="input changed"):
        recovery.check(shelf, index)


@pytest.mark.parametrize("file", ["_ledger/index.dirty", "../index-journal", "../index-wal"])
def test_busy_shelf_or_index(inputs, file):
    shelf, index, _ = inputs
    (shelf / file).touch()
    with pytest.raises(ValueError):
        recovery.check(shelf, index)
