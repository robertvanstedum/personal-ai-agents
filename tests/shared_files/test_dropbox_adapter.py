"""All events, accounts, permissions, bytes and clocks here are synthetic."""
from dataclasses import replace
import sqlite3

import pytest

from core.shared_files.broker import Broker, Context
from core.shared_files.dropbox_adapter import AppFolder, Folder, Gap


from core.shared_files.simulation import SimulatedAppFolder


@pytest.fixture
def setup(tmp_path):
    folder=Folder("account-A","Fixture","folder-A","MiniMoi/planning-studio","Planning")
    source=SimulatedAppFolder(folder)
    broker=Broker(seed=False, owner='fixture')
    worker=Context("sync-worker", owner='fixture',purpose="sync")
    broker.grant(worker.actor,folder.workspace,{"read"},purpose=worker.purpose)
    broker.grant("MC",folder.workspace,{"read"})
    db=sqlite3.connect(tmp_path/"synthetic.sqlite")
    adapter=AppFolder(folder,source,broker,worker,db,approved={"Planning":folder})
    yield adapter,source
    db.close()


mc=Context("MC", owner='fixture')


def rows(adapter):
    return adapter.db.execute("SELECT fid,rev,logical,ref,payload FROM versions ORDER BY seq").fetchall()


def seed(adapter,source):
    source.emit("a","Plan.md",b"one")
    assert adapter.poll()==60 and adapter.alert is None
    return adapter.references(mc)[0]


def test_rapid_create_edit_edit_delete_in_one_poll_and_restart(setup,tmp_path):
    adapter,source=setup
    for data in (b"one",b"two",b"three",None):
        source.emit("a","Plan.md",data)
    assert adapter.poll()==60
    saved=rows(adapter)
    assert [r[4] for r in saved]==[b"one",b"two",b"three",None]
    assert len({r[2] for r in saved})==1 and len({r[3] for r in saved})==4
    assert adapter.references(mc)==[]
    with pytest.raises(PermissionError):
        adapter.read(mc,saved[0][3])
    with sqlite3.connect(tmp_path/"synthetic.sqlite") as db:
        restarted=AppFolder(adapter.folder,source,adapter.broker,adapter.worker,db,approved=adapter.approved)
        assert restarted.cursor==adapter.cursor and rows(restarted)==saved
        assert restarted.poll()==60 and rows(restarted)==saved
        source.emit("b","Plan.md",b"replacement")
        assert restarted.poll()==60
        assert rows(restarted)[-1][2]!=saved[0][2]
        assert restarted.read(mc,restarted.references(mc)[0])==b"replacement"
        with pytest.raises(PermissionError):
            AppFolder(replace(adapter.folder,folder_id="different"),source,adapter.broker,adapter.worker,db,approved=adapter.approved)


def test_conflict_ancestry_rename_and_expired_cursor(setup):
    adapter,source=setup
    ref=seed(adapter,source)
    ancestor=source.events[0]
    source.emit("a","Moved.md",b"primary")
    source.emit("conflict","Plan (conflicted copy).md",b"other",("a",ancestor.rev))
    assert adapter.poll()==60
    current=adapter.references(mc)
    assert {adapter.read(mc,r) for r in current}=={b"primary",b"other"}
    assert adapter.read(mc,ref)==b"one"
    assert len({r.split(".")[0] for r in current})==2
    assert rows(adapter)[0][2]==rows(adapter)[1][2]
    source.expired.add(adapter.cursor)
    source.emit("a","Moved.md",b"next")
    assert adapter.poll()==60 and source.requests[-1] is None
    assert len(rows(adapter))==4 and adapter.read(mc,ref)==b"one"


@pytest.mark.parametrize("fault",["omitted","missing-bytes","outage","no-proof","partial","wrong-id",
                                  "wrong-rev","checksum","truncated","broken-parent","unknown-ancestor"])
def test_gap_never_advances_and_retry_is_exact(setup,fault):
    adapter,source=setup
    old=seed(adapter,source)
    baseline=(adapter.cursor,rows(adapter))
    v=source.emit("a","Plan.md",b"two")
    source.emit("a","Plan.md",b"three")
    source.emit("b","Notes.md",b"notes")
    if fault=="omitted":
        source.omit.add(v.rev)
    elif fault=="missing-bytes":
        del source.content["a",v.rev]
    elif fault=="outage":
        source.history_available=False
    elif fault=="no-proof":
        source.complete=False
    elif fault=="partial":
        source.drop_last=True
    elif fault=="broken-parent":
        source.events[1]=replace(v,parent=None)
    elif fault=="unknown-ancestor":
        source.events[-1]=replace(source.events[-1],conflict_of=("a","missing"))
    else:
        source.corrupt={"wrong-id":("b",v.rev,b"two"),"wrong-rev":("a","wrong",b"two"),
                        "checksum":("a",v.rev,b"bad"),"truncated":("a",v.rev,b"tw")}[fault]
    assert [adapter.poll() for _ in range(8)]==[1,2,4,8,16,32,60,60]
    assert adapter.alert==("refresh-failed" if fault=="outage" else "revision-gap")
    assert (adapter.cursor,rows(adapter))==baseline
    with pytest.raises(Gap):
        adapter.read(mc,old)
    source.omit.clear()
    source.history_available=source.complete=True
    source.drop_last=False
    source.corrupt=None
    source.content["a",v.rev]=b"two"
    source.events[1]=v
    source.events[-1]=replace(source.events[-1],conflict_of=None)
    assert adapter.poll()==60 and adapter.alert is None
    assert len(rows(adapter))==4 and adapter.read(mc,old)==b"one"


@pytest.mark.parametrize("deny",["actor","provider","sharing"])
def test_revoked_during_read_and_replay(setup,deny):
    adapter,source=setup
    ref=seed(adapter,source)
    def revoke(fid):
        if deny=="actor":
            adapter.broker.grant("MC","Planning",set())
        elif deny=="provider":
            source.denied.add(fid)
        else:
            source.scope=replace(source.scope,links_absent=False)
    source.on_download=revoke
    for attempt in range(2):
        with pytest.raises(PermissionError):
            adapter.read(mc,ref)
    with pytest.raises(PermissionError):
        adapter.references(mc)


def test_worker_revoked_on_second_download_rolls_back_first(setup):
    adapter,source=setup
    seed(adapter,source)
    before=adapter.cursor,rows(adapter)
    source.emit("a","Plan.md",b"new")
    source.emit("b","Notes.md",b"other")
    source.on_download=lambda fid: source.denied.add(fid) if fid=="b" else None
    assert adapter.poll()==1 and adapter.alert=="access-unverified"
    assert (adapter.cursor,rows(adapter))==before


@pytest.mark.parametrize("field,value",[("app_only",False),("parents_private",None),("links_absent",False),
                                        ("effective_access",None),("physical_app_path","Apps/Other")])
def test_scope_proof_required(setup,field,value):
    adapter,source=setup
    source.scope=replace(source.scope,**{field:value})
    assert adapter.poll()==1 and adapter.alert=="access-unverified" and not source.requests


@pytest.mark.parametrize("path",["../Other.md","nested/.git/config","a//b","folder\\file.md"])
def test_forbidden_paths(setup,path):
    adapter,source=setup
    source.emit("a",path,b"bad")
    assert adapter.poll()==1 and not rows(adapter)


def test_private_scope_and_freshness():
    folder=Folder("account-A","Fixture","folder-B","MiniMoi/minimoi-private/professional/Cases","Professional")
    source=SimulatedAppFolder(folder)
    broker=Broker(seed=False, owner='fixture')
    worker=Context("sync-worker", owner='fixture',purpose="sync")
    with sqlite3.connect(":memory:") as db:
        adapter=AppFolder(folder,source,broker,worker,db,approved={"Professional":folder},clock=lambda:1000)
        source.emit("case","Case.md",b"synthetic")
        assert adapter.poll()==1
        broker.grant(worker.actor,"Professional",{"read"},purpose="sync")
        assert adapter.poll()==60
        with pytest.raises(PermissionError):
            adapter.references(mc)
        for actor in ("MC","CoS"):
            broker.grant(actor,"Professional",{"read"})
            ref=adapter.references(Context(actor, owner='fixture'))[0]
            assert adapter.read(Context(actor, owner='fixture'),ref)==b"synthetic"
            with pytest.raises(PermissionError):
                adapter.read(Context(actor, owner='fixture',private=False),ref)
        adapter.clock=lambda:1300
        with pytest.raises(Gap):
            adapter.read(mc,ref)


def test_reject_private_root_under_planning_even_if_misconfigured(setup):
    adapter,source=setup
    mismatch=replace(adapter.folder,root="MiniMoi/minimoi-private/professional/Cases")
    with sqlite3.connect(":memory:") as db, pytest.raises(PermissionError):
        AppFolder(mismatch,source,adapter.broker,adapter.worker,db,approved={"Planning":mismatch})
    assert not source.requests


def test_enrollment_revocation_blocks_existing_references(setup):
    adapter,source=setup
    ref=seed(adapter,source)
    adapter.approved.clear()
    with pytest.raises(PermissionError):
        adapter.read(mc,ref)
    assert adapter.poll()==1 and adapter.alert=="access-unverified"


@pytest.mark.parametrize("fault",["extra","changed-metadata"])
def test_provider_disagrees_with_history_witness(setup,monkeypatch,fault):
    adapter,source=setup
    seed(adapter,source)
    baseline=adapter.cursor,rows(adapter)
    old=source.events[0]
    source.emit("a","Plan.md",b"new")
    real=source.list_revisions
    def disputed(*args):
        records=real(*args)
        if fault=="extra":
            records.append(replace(old,rev="missed",parent=old.rev))
        else:
            records[-1]=replace(old,size=999)
        return records
    monkeypatch.setattr(source,"list_revisions",disputed)
    assert adapter.poll()==1 and adapter.alert=="revision-gap"
    assert (adapter.cursor,rows(adapter))==baseline


def test_revoked_earlier_member_during_listing(setup,monkeypatch):
    adapter,source=setup
    seed(adapter,source)
    source.emit("b","Notes.md",b"two")
    assert adapter.poll()==60
    real=source.access
    seen=[]
    def changing(folder,fid):
        if fid:
            if seen and fid!=seen[0]:
                source.denied.add(seen[0])
            seen.append(fid)
        return real(folder,fid)
    monkeypatch.setattr(source,"access",changing)
    with pytest.raises(PermissionError):
        adapter.references(mc)
    assert len(seen)==2


def test_expired_cursor_without_old_tombstone_fails(setup):
    adapter,source=setup
    seed(adapter,source)
    source.emit("a","Plan.md",None)
    assert adapter.poll()==60
    before=adapter.cursor,rows(adapter)
    source.expired.add(adapter.cursor)
    source.events.clear()
    source.emit("b","Other.md",b"new")
    assert adapter.poll()==1 and adapter.alert=="revision-gap"
    assert (adapter.cursor,rows(adapter))==before


def test_uncommitted_revisions_cannot_be_listed(setup):
    adapter,source=setup
    seed(adapter,source)
    source.emit("b","Notes.md",b"new")
    source.emit("c","Other.md",b"third")
    def during(fid):
        if fid=="c":
            with pytest.raises(Gap):
                adapter.references(mc)
    source.on_download=during
    assert adapter.poll()==60 and len(adapter.references(mc))==3
