import sqlite3
from minimoi_portal.guild_ui.stores import FloorStores, Author, CODEX

def test_reply_snapshot_from_separate_connection(tmp_path):
    def connect(path):
        db=sqlite3.connect(":memory:")
        db.execute("attach database ? as guild",(path,))
        return db
    path=str(tmp_path/'notes.db')
    db=connect(path)
    db.execute("""create table guild.floor_messages(id integer primary key, floor, request_id, author,
        author_kind, author_label, text, area, item_ref, page, record_mode, created_at, unique(floor,request_id))""")
    db.close()
    floor=FloorStores(lambda:path,connect=connect,paramstyle="qmark").for_floor("synthetic")
    owner=Author("tester","owner","Owner")
    floor.add_note("early","early",owner)
    key="reqnu-synthetic-event"
    first=floor.add_note(key,"Colour?",CODEX)
    assert first.outcome=="kept"
    floor.add_note("reply","teal",owner)
    retry=floor.add_note(key,"Colour?",CODEX)
    assert retry.outcome=="kept" and retry.value["id"]==first.value["id"]
    assert floor.add_note(key,"Other?",CODEX).outcome=="idempotency_mismatch"
    assert floor.notes_before_snapshot("early","tester",0)==[]
    assert [r["request_id"] for r in floor.notes_before_snapshot("reply","tester",0)]==["early",key]
