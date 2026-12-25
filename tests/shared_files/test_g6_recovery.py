"""G6 treated a submission receipt as recovery. The adapter must not."""
from dataclasses import replace
from hashlib import sha256
import sqlite3
import pytest
from core.shared_files.broker import Broker, Context
from core.shared_files.dropbox_adapter import AppFolder, Folder, Gap
from core.shared_files.receipts import Receipts
from core.shared_files.simulation import SimulatedAppFolder


def g6_recoverable(submitted, feed):
    """Historical G6 rule. A deletion-only feed still counts every receipt."""
    have = {item["revision"] for item in submitted}
    if feed.get("deletion_only"):
        return have
    have.update(item["revision"] for item in feed.get("revisions", []))
    return have


def g6_advance(checkpoint, submitted, have):
    needed = [item["revision"] for item in submitted]
    if any(revision not in have for revision in needed):
        return {"checkpoint": checkpoint, "held": True}
    return {"checkpoint": needed[-1], "held": False}


@pytest.fixture(params=["Planning", "Professional"])
def case(tmp_path, request):
    space = request.param
    root = "MiniMoi/planning-studio" if space == "Planning" else "MiniMoi/minimoi-private/professional/Test"
    folder = Folder("fixture", "app", "dir", root, space)
    source = SimulatedAppFolder(folder)
    source.coverage = lambda *args: (_ for _ in ()).throw(AssertionError("receipts are not recovery"))
    broker = Broker(seed=False, owner="fixture")
    worker = Context("sync-worker", owner="fixture", purpose="sync")
    broker.grant(worker.actor, space, {"read"}, purpose="sync")
    opened = []

    def connect(name):
        db = sqlite3.connect(tmp_path / name)
        opened.append(db)
        return db

    def setup():
        r = Receipts(connect("independent"), broker.owner, folder)
        return AppFolder(folder, source, broker, worker, connect("replica"),
                         approved={space: folder}, receipts=r)

    try:
        yield source, setup
    finally:
        for db in opened:
            db.close()


def send(source, adapter, data):
    v = source.emit("a", "Plan.md", data)
    adapter.receipts.record(v, data)
    return v


def test_g6_would_advance_but_adapter_holds_unrecoverable_middle(case):
    source, setup = case
    a = setup()
    first = send(source, a, b"one")
    middle = send(source, a, b"two")
    third = send(source, a, b"three")
    a.receipts.seal("cursor-3", 3)
    submitted = [{"revision": first.rev}, {"revision": middle.rev}, {"revision": third.rev}]
    have = g6_recoverable(submitted, {"deletion_only": True, "revisions": []})
    assert have == {first.rev, middle.rev, third.rev}
    assert g6_advance("cursor-0", submitted, have)["held"] is False
    source.omit.add(middle.rev)
    del source.content["a", middle.rev]
    assert a.poll() == 1 and a.alert and a.cursor is None
    assert a.db.execute("select payload from versions").fetchall() == []
    source.omit.clear()
    source.content["a", middle.rev] = b"two"
    a = setup()
    a.receipts.seal("cursor-3", 3)
    assert a.poll() == 60 and not a.alert and a.cursor == "cursor-3"
    payloads = [row[0] for row in a.db.execute("select payload from versions order by seq")]
    assert payloads == [b"one", b"two", b"three"]
    a = setup()
    assert a.poll() == 60 and a.cursor == "cursor-3"
    assert [row[0] for row in a.db.execute("select payload from versions order by seq")] == payloads


@pytest.mark.parametrize("fault", ["missing", "corrupt", "duplicate-page", "crash", "concurrent"])
def test_hold_then_single_advance(case, monkeypatch, fault):
    source, setup = case
    a = setup()
    send(source, a, b"one")
    a.receipts.seal("cursor-1", 1)
    assert a.poll() == 60
    middle = send(source, a, b"two")
    send(source, a, b"three")
    a.receipts.seal("cursor-3", 3)
    if fault == "missing":
        source.omit.add(middle.rev)
    elif fault == "corrupt":
        source.corrupt = (middle.file_id, middle.rev, b"xx")
    elif fault == "duplicate-page":
        source.drop_last = False
    elif fault == "crash":
        real = AppFolder._stage

        def boom(self, changes, proof):
            real(self, changes, proof)
            raise OSError("crash before commit")

        monkeypatch.setattr(AppFolder, "_stage", boom)
    elif fault == "concurrent":
        def once(_):
            source.on_download = None
            send(source, a, b"late")
        source.on_download = once
    if fault == "duplicate-page":
        assert a.poll() == 60 and a.cursor == "cursor-3"
        assert [row[0] for row in a.db.execute("select payload from versions order by seq")] == [b"one", b"two", b"three"]
        return
    assert a.poll() == 1 and a.cursor == "cursor-1"
    assert a.db.execute("select payload from versions order by seq").fetchall() == [(b"one",)]
    monkeypatch.undo()
    source.omit.clear()
    source.corrupt = None
    source.on_download = None
    source.content["a", middle.rev] = b"two"
    a = setup()
    if fault == "concurrent":
        a.receipts.seal("cursor-4", 4)
        end = "cursor-4"
    else:
        a.receipts.seal("cursor-3", 3)
        end = "cursor-3"
    assert a.poll() == 60 and a.cursor == end
    payloads = [row[0] for row in a.db.execute("select payload from versions order by seq")]
    assert payloads[:3] == [b"one", b"two", b"three"]
    a = setup()
    assert a.poll() == 60 and a.cursor == end


def test_receipt_metadata_is_not_payload_proof(case):
    source, setup = case
    a = setup()
    v = send(source, a, b"one")
    a.receipts.seal("cursor-1", 1)
    a.receipts.check(v)
    source.content["a", v.rev] = b"tampered"
    source.events[0] = replace(v, sha256=sha256(b"one").hexdigest(), size=3)
    assert a.poll() == 1
    assert a.db.execute("select payload from versions").fetchall() == []
