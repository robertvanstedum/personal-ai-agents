from dataclasses import replace
import json
import pytest
from cryptography.fernet import Fernet, InvalidToken
from core.shared_files.broker import Broker, Context, uid
from core.shared_files.providers import Bridge, Event, Journal, digest, snapshot, restore, reconcile_inventory
from core.shared_files.demo import application, PATHS


@pytest.fixture
def store():
    return Broker(owner='fixture')


mc, cos = Context("MC", owner='fixture'), Context("CoS", owner='fixture')


def test_f0_alignment(store, capsys):
    for actor in ("Codex","Claude Code","Grok"):
        store.grant(actor,"Planning",{"read"})
    participants = [mc,cos,Context("Codex", owner='fixture'),Context("Claude Code", owner='fixture'),Context("Grok", owner='fixture')]
    old = store.draft.ref
    for step in ("15","10"):
        if step == "10":
            store.grant("Owner","Planning",{"read","revise"})
            store.save(Context("Owner", owner='fixture'),uid(),b"Proposal section 2: 10 minute checks",old)
        for ctx in participants:
            answer, refs = store.discussion(ctx, old if step=="10" else "")
            assert len(refs)==3 and store.proof.ref in refs and store.filed.ref in refs
            assert all(word in answer for word in ("30 minute",step+" minute","phase one","unapproved","Recommendation"))
            assert ("Rechecked" in answer) == (step=="10")
            assert all(store.read(ctx,r).space=="Planning" for r in refs)
            with capsys.disabled():
                print(json.dumps(dict(role=ctx.actor,scope="Planning read",model="fixture parser",
                          sources=refs, evidence=answer, decision=30, unresolved=step,
                          refresh="rechecked" if step=="10" else "fresh",verdict="synthetic pass")))
    other = store.save(mc,uid(),b"Proposal section 2: 12 minute checks",old)
    assert "Resolve" in store.discussion(cos)[0] and other.ref in store.discussion(cos)[1]
    store.blocked.add(store.proof.file)
    assert "authorization unknown" in store.discussion(mc)[0]
    store.online=False
    assert store.discussion(mc)[1]==[]
    store.online=True
    store.grant("MC","Planning",set())
    assert store.discussion(mc)[1]==[]


def test_f1_f2_f3(store):
    for ctx in (mc,cos):
        assert len(store.search(ctx,"INIT-9001"))==3
        assert store.read(ctx,store.filed.ref).commit=="abc1234"
    op = uid()
    review = store.save(mc,op,b"Review",space="Planning",name="review.md")
    assert store.save(mc,op,b"Review",space="Planning",name="review.md")==review
    with pytest.raises(ValueError):
        store.save(mc,op,b"different",space="Planning",name="review.md")
    builder = Context("Builder", owner='fixture')
    store.grant("Builder","Planning",{"read","propose"})
    assert store.read(builder,review.ref)==review
    with pytest.raises(PermissionError):
        store.save(builder,uid(),b"change",store.draft.ref)
    assert store.save(builder,uid(),b"proposal",store.draft.ref,proposal=True).kind=="Proposal"
    assert store.heads[store.draft.file,False]==store.draft.ref
    with pytest.raises(ValueError):
        store.save(mc,uid(),b"edit",store.filed.ref)


def test_f4_f5(store):
    old = store.private
    for ctx in (mc,cos):
        assert all(word in store.read(ctx,old.ref).text() for word in ("analyst","designer","Provisional","invitation","Cedar"))
        new = store.save(ctx,uid(),old.data+b" updated",old.ref)
        assert store.read(ctx,old.ref)==old
        old = new
    for bad in (Context("", owner='fixture'),Context("MC",owner="other"),Context("MC", owner='fixture',private=False),Context("MC", owner='fixture',purpose="other"),Context("Builder", owner='fixture')):
        assert not store.search(bad,"Orchid") and not store.receipts(bad)
        with pytest.raises(PermissionError):
            store.read(bad,old.ref)
    store.spaces["Third"]=True
    doc=store.add("Third","Example.txt",b"restricted")
    store.grant("CoS","Third",{"read"})
    assert store.read(cos,doc.ref)==doc and not store.search(mc,"Example")
    queued=lambda:store.read(cos,doc.ref)
    store.grant("CoS","Third",set())
    with pytest.raises(PermissionError):
        queued()
    assert store.search(cos,"autonomous")


def test_f5_http(store):
    app=application(store,"local")
    root="http://127.0.0.1"
    url=root+PATHS["MC"]+"?download="+store.private.ref
    with app.test_client() as c:
        assert c.get(url).status_code==403
        assert c.post(root+"/",headers={"Origin":root},data={"code":"local"}).status_code==200
        assert c.get(url).data==store.private.data
        assert c.get(url+"&chat=shared").status_code==403
        store.grant("MC","Professional",set())
        assert c.get(url).status_code==403
        assert c.post(root+PATHS["MC"],json={"action":"search"}).status_code==403


def test_f6_f7():
    journal=Journal()
    events=[Event(n,"a",d,digest(d),len(d)) for n,d in enumerate((b"a",b"b",b"c"),1)]
    events.append(Event(4,"a",None,"",0))
    assert journal.poll([events[:1]],1)
    def lost():
        yield events
        raise ConnectionError
    for pages in (lost(),[events[:3]],[events[2:]],[ [replace(events[1],checksum="bad")] ]):
        assert not journal.poll(pages,4) and len(journal.events)==1 and journal.alert
    assert journal.poll([events,events],4,expired=True)
    assert len(journal.events)==4
    assert not journal.poll([[Event(5,"b",None,"",0,True)]],6)
    assert "b" in journal.denied and len(journal.events)==4


@pytest.mark.parametrize("space",["Planning","Professional"])
def test_f9(store,space):
    v=store.draft if space=="Planning" else store.private
    bridge=Bridge(v.ref,digest(v.data),"apple",v.path)
    def run(data,**kw):
        return bridge.reconcile(store,mc,data,"apple",v.path,**dict(dict(verified=True,free=10000,reserve=100),**kw))
    for options in (dict(verified=False),dict(verified=None),dict(awake=False),dict(free=2),dict(remote_verified=False)):
        assert run(b"apple",**options)[0]!="Verified"
    assert run(None)[0]=="Placeholder"
    assert run(b"apple")[0]=="Verified"
    n=len(store.versions)
    assert run(b"apple")[0]=="Verified" and len(store.versions)==n
    agent=store.save(cos,uid(),b"agent",bridge.base)
    assert run(b"apple")==("Verified",b"agent")
    store.save(mc,uid(),b"agent2",agent.ref)
    assert run(b"apple2")[0]=="Conflict"
    assert store.heads[v.file,False]!=agent.ref
    assert any(x.kind=="Conflict" and x.data==b"apple2" for x in store.versions.values())


def test_f7_f8s_f11(store,tmp_path):
    store.save(mc,uid(),b"changed",store.private.ref)
    store.blocked.add(store.draft.file)
    key=Fernet.generate_key()
    path=tmp_path/"archive"
    with pytest.raises(OSError):
        snapshot(store,key,tmp_path/"missing"/"archive")
    snapshot(store,key,path)
    assert b"Orchid" not in path.read_bytes()
    with pytest.raises(FileExistsError):
        snapshot(store,key,path)
    expected=store.versions.copy()
    store.versions.clear()
    restored=restore(key,path)
    assert restored==expected
    manifest={ref:(v.path,digest(v.data)) for ref,v in expected.items()}
    assert not reconcile_inventory(manifest,restored)
    manifest["missing"]=("unknown","x")
    assert reconcile_inventory(manifest,restored)==["missing"]
    with pytest.raises(InvalidToken):
        restore(Fernet.generate_key(),path)


def test_revision_receipt(store):
    first = store.save(mc,uid(),b"first",store.private.ref)
    store.save(mc,uid(),b"second",first.ref)
    assert store.search(cos,first.ref)[0]["current"] is False
    store.grant("CoS","Professional",set())
    assert store.search(cos,first.ref)==[]


def test_f11_reauthorization(store,tmp_path):
    from core.shared_files.providers import import_offline
    store.blocked.add(store.private.file)
    store.pending.add(store.draft.file)
    key=Fernet.generate_key()
    path=tmp_path/"copy"
    snapshot(store,key,path)
    target=import_offline(key,path)
    assert target.heads==store.heads and target.pending==store.pending
    assert not target.grants and not target.search(mc)
    target.grant("CoS","Planning",{"read"})
    target.grant("CoS","Professional",{"read"})
    assert target.read(cos,store.draft.ref)==store.draft
    with pytest.raises(PermissionError):
        target.read(cos,store.private.ref)


def test_f5_mid_read(store,monkeypatch):
    from core.shared_files.broker import Version
    original=Version.text
    def revoke(v):
        value=original(v)
        store.grant("CoS","Professional",set())
        return value
    monkeypatch.setattr(Version,"text",revoke)
    with pytest.raises(PermissionError):
        store.describe(cos,store.private.ref,True)


def test_f9_rename(store):
    v=store.draft
    bridge=Bridge(v.ref,digest(v.data),"id",v.path)
    status,data=bridge.reconcile(store,mc,b"apple","id","Renamed.md",
                                 verified=True,free=100000,reserve=100)
    assert status=="Reconcile identity" and data==b"apple"
    with pytest.raises(ValueError):
        store.save(mc,uid(),b"change",v.ref)


def test_restore_preserves_owner_and_reads_once(store,tmp_path,monkeypatch):
    from core.shared_files.providers import import_offline
    key = Fernet.generate_key()
    path = tmp_path / "snapshot"
    snapshot(store,key,path)
    reads = []
    read = type(path).read_bytes
    def once(p):
        reads.append(p)
        return read(p)
    monkeypatch.setattr(type(path),"read_bytes",once)
    recovered = import_offline(key,path)
    assert reads == [path]
    assert recovered.owner == store.owner and not recovered.grants
    recovered.grant("MC","Professional",{"read"})
    assert recovered.read(mc,store.private.ref) == store.private
    with pytest.raises(PermissionError):
        recovered.read(replace(mc,owner="other"),store.private.ref)


@pytest.mark.parametrize("space",["Planning","Professional"])
def test_conflict_survives_restart_without_echo(store,space,tmp_path):
    from core.shared_files.providers import import_offline
    v = store.draft if space=="Planning" else store.private
    bridge = Bridge(v.ref,digest(v.data),"apple",v.path)
    head = store.save(cos,uid(),b"agent revision",v.ref)
    def reconcile(b):
        return bridge.reconcile(b,mc,b"device revision","apple",v.path,
                                verified=True,free=100000,reserve=100)
    assert reconcile(store)[0] == "Conflict"
    key = Fernet.generate_key()
    path = tmp_path / "snapshot"
    snapshot(store,key,path)
    bridge = Bridge(v.ref,digest(v.data),"apple",v.path)
    restored = import_offline(key,path)
    restored.grant("MC",space,{"read","write"})
    assert reconcile(restored)[0] == "Owner reconciliation pending"
    assert restored.heads[v.file,False] == head.ref
    assert restored.versions == store.versions
    assert [x.data for x in restored.versions.values() if x.kind=="Conflict"] == [b"device revision"]
