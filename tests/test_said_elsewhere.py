"""Slice 10 (replay on staging, 8 December): what was said elsewhere comes with the owner's next message, for both partners.

A minute after the meeting, MC had "no record of a Vault problem today" in a new chat."""
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

sys.path.insert(0, str(Path(__file__).parent / "guild" / "shop_floor"))
from core import recent_talk as T
from minimoi_portal.guild_ui import said_elsewhere as S
from minimoi_portal.guild_ui.conversations import ConversationStore
from minimoi_portal.guild_ui.stores import Author, MASTER_CRAFTSMAN

NOW = datetime(2026, 12, 8, 21, 2, tzinfo=timezone.utc)
OWNER = Author("robert", "owner", "Robert")


def ago(minutes):
    return (NOW - timedelta(minutes=minutes)).isoformat(timespec="milliseconds")


def said(text):
    return [json.loads(line) for line in text.splitlines() if line.startswith("{")]


def line(speaker, text, minutes=5):
    return {"speaker_id": speaker, "speaker": "any label", "kind": "message", "text": text, "created": ago(minutes)}


def keep(folder, room="r1", title="Vault issue", transcript=(), words="What now?", reply="A separate issue.", now=NOW, **kw):
    rows = [*transcript, {"speaker_id": "robert", "text": words, "created": (now - timedelta(minutes=1)).isoformat()},
            {"speaker_id": kw.get("speaker", "mc"), "text": reply, "created": now.isoformat()}]
    body = T.told({"room": room, "turn_id": "t1", "claim_id": "c1", "title": title, "rows": rows,
                   "members": kw.get("members", [{"id": x} for x in ("robert", "mc", "cos")])})
    return T.MeetingTalk(folder).keep(body, now=now)


def test_a_meeting_is_kept_with_who_said_what_and_only_the_three_of_them(tmp_path):
    keep(tmp_path, transcript=[line("cos", "It timed out at 14:45."), line("guest", "guest words")])
    rows = T.MeetingTalk(tmp_path).rows()
    assert [(r[1], r[2], r[3]) for r in rows] == [("Vault issue", "CoS", "It timed out at 14:45."), ("Vault issue", "Robert", "What now?"),
                                                  ("Vault issue", "MC", "A separate issue.")]
    out = T.quoted([], meetings=rows, preface=T.ELSEWHERE, now=NOW)
    assert out.startswith(T.ELSEWHERE) and said(out)[0] == {"at": "2026-12-08 14:57", "meeting": "Vault issue", "speaker": "CoS",
                                                            "text": "It timed out at 14:45."}


def test_a_room_is_replaced_old_rooms_go_and_a_test_meeting_is_never_kept(tmp_path):
    keep(tmp_path, room="old", title="Old", now=NOW - timedelta(hours=7))
    for n in range(5):
        keep(tmp_path, room=f"r{n}", title=f"Meeting {n}", now=NOW - timedelta(minutes=9 - n))
    keep(tmp_path, room="r4", title="Meeting 4", reply="newer")
    keep(tmp_path, room="t", title="uat-20261208T203613Z-txt")
    rows = T.MeetingTalk(tmp_path).rows()
    assert {r[1] for r in rows} == {"Meeting 4", "Meeting 3", "Meeting 2"}
    assert [r[3] for r in rows if r[1] == "Meeting 4"] == ["What now?", "newer"]


def test_a_busy_chat_never_pushes_the_meeting_out():
    """Grok's review: one shared "newest ten" would drop the meeting again."""
    chat = [(ago(1), "Robert", "漢" * 3000) for _ in range(40)]
    met = [(ago(30), "Vault issue", "CoS", "It timed out."), (ago(29), "Vault issue", "MC", "m" * 9000)]
    out = T.quoted(chat, meetings=met, now=NOW)
    assert [r["text"][:13] for r in said(out) if "meeting" in r] == ["It timed out.", "m" * 13]
    assert any("meeting" not in r for r in said(out)) and len(out.encode()) < T.TOTAL_MAX + 1000
    long = T.quoted([(ago(2), "Robert", "short")], meetings=[(ago(9), "M", "MC", "漢" * 3000) for _ in range(10)], now=NOW)
    assert "short" in [r["text"] for r in said(long)]


def test_only_what_is_newer_than_this_chats_last_answered_message():
    rows = [(ago(50), "Robert", "before"), (ago(10), "Robert", "after")]
    assert [r["text"] for r in said(T.quoted(rows, since=ago(20), now=NOW))] == ["after"]
    assert T.quoted(rows, since=ago(5), now=NOW) == ""
    assert len(said(T.quoted(rows, since=ago(60 * 24), now=NOW))) == 2


def test_what_cannot_be_read_is_named_for_what_it_is():
    assert T.quoted([], meetings_unread=True, now=NOW) == T.MEETINGS_UNREAD
    assert T.quoted([], unread=True, meetings_unread=True, now=NOW) == T.UNREAD + "\n" + T.MEETINGS_UNREAD
    out = T.quoted([(ago(1), "Robert", "x")], meetings_unread=True, now=NOW)
    assert T.MEETINGS_UNREAD in out and T.PART_UNREAD not in out


# ---- Master Craftsman's chats ------------------------------------------------------------------------------------------

@pytest.fixture
def mc(tmp_path):
    from floor_db_helpers import SqliteFloor
    floor = SqliteFloor(tmp_path / "floor").store()
    services = NS(store=NS(folder=str(tmp_path / "chats"), path=str(tmp_path / "chats" / "x")), floor=floor)
    store = ConversationStore(str(tmp_path / "chats"), base_floor=floor.floor)
    count = iter(range(1000))

    def chat(title, *lines, **kw):
        conv, _ = store.create("robert", key="key-" + title.replace(" ", "-"), **kw)
        store.rename(conv["id"], "robert", title)
        return add(conv, *lines)

    def add(conv, *lines):
        for text, author in lines:
            assert floor.for_floor(conv["notes_floor"]).add_note(f"n-{next(count)}", text, author).outcome == "kept"
        if lines:
            store.touch(conv["id"], "robert")
        return store.get(conv["id"], "robert")

    def block(conv):
        return S.block(services, conv, "robert", floor.for_floor(conv["notes_floor"]), environ={"MINIMOI_MC_ROOMS_STATE_DIR": str(tmp_path)})
    return NS(chat=chat, add=add, block=block, folder=tmp_path, floor=floor, store=store, services=services)


def test_a_new_chat_knows_the_meeting_and_the_other_chats_but_not_itself_or_a_test(mc):
    now = datetime.now(timezone.utc)
    keep(mc.folder, transcript=[], reply="No ticket covers the timeout.", now=now)
    mc.chat("Through CoS", ("The search timed out", OWNER), ("Registered as item 175.", MASTER_CRAFTSMAN))
    mc.chat("A test", ("uat words", OWNER), uat=True)
    out = mc.block(mc.chat("New", ("What happened with the Vault today?", OWNER)))
    assert {r["text"] for r in said(out)} == {"What now?", "No ticket covers the timeout.", "The search timed out", "Registered as item 175."}
    assert "never to this chat" in out
    assert next(r for r in said(out) if r["text"] == "The search timed out")["origin"] == "another chat"
    assert all("origin" not in r for r in said(out) if "meeting" in r)
    assert out.startswith(T.ELSEWHERE)


def test_each_thing_comes_once_per_chat_and_again_only_when_the_message_failed(mc):
    here = mc.chat("Here", ("first", OWNER))
    other = mc.chat("Other", ("elsewhere one", OWNER), ("reply one", MASTER_CRAFTSMAN))
    assert "elsewhere one" in mc.block(here)
    mc.add(here, ("again after a failure", OWNER))
    assert "elsewhere one" in mc.block(here)                        # nothing of MC's was kept here: it comes again
    mc.add(here, ("the answer", MASTER_CRAFTSMAN), ("next", OWNER))
    assert mc.block(here) == ""
    mc.add(other, ("elsewhere two", OWNER))
    assert [r["text"] for r in said(mc.block(here))] == ["elsewhere two"]   # a chat already in use hears what came since


def test_a_test_chat_gets_nothing_and_damage_is_said_without_failing(mc):
    mc.chat("Other", ("elsewhere", OWNER))
    assert mc.block(mc.chat("uat", ("hello", OWNER), uat=True)) == ""
    here = mc.chat("Here", ("hello", OWNER))
    (mc.folder / "recent_meetings.json").write_text("[]")
    out = mc.block(here)
    assert T.MEETINGS_UNREAD in out and "elsewhere" in out
    keep(mc.folder, now=datetime.now(timezone.utc))                 # the next meeting answer repairs the file
    assert T.MEETINGS_UNREAD not in mc.block(here)


def test_an_old_damaged_chat_is_not_reported_with_every_message(mc):
    import os
    here = mc.chat("Here", ("hello", OWNER))
    bad = mc.folder / "chats" / "conversations" / "c-00000000dead.json"
    bad.write_text("{")
    assert T.UNREAD in mc.block(here)
    os.utime(bad, (1, 1))
    assert mc.block(here) == ""


def test_the_notes_store_failing_never_fails_the_message(mc):
    from floor_db_helpers import DownFloor
    here = mc.chat("Here", ("hello", OWNER))
    assert S.block(mc.services, here, "robert", DownFloor(), environ={}) == T.UNREAD


def test_many_notes_after_the_last_answer_do_not_bring_the_same_block_again(mc):
    """Grok's review of the build: a voice call leaves many platform notes, and the last answer was looked for among the newest 50."""
    from minimoi_portal.guild_ui.stores import GUILD_PLATFORM
    here = mc.chat("Here", ("first", OWNER))
    mc.chat("Other", ("elsewhere", OWNER))
    mc.add(here, ("the answer", MASTER_CRAFTSMAN), *[(f"spoken {n}", GUILD_PLATFORM) for n in range(230)], ("next", OWNER))
    notes = mc.floor.for_floor(here["notes_floor"])
    began = S.last_answered(notes)
    assert began is not None and began == notes.list_notes(limit=200, before=3).data["notes"][0]["created_at"]


def test_the_question_counts_even_when_it_stands_on_the_page_before_its_answer(mc):
    here = mc.chat("Here", ("first", OWNER), ("the answer", MASTER_CRAFTSMAN))
    notes, real = mc.floor.for_floor(here["notes_floor"]), None
    real = notes.list_notes
    paged = NS(list_notes=lambda before=None, limit=200: real(before=before, limit=1))
    assert S.last_answered(paged) == real(limit=200).data["notes"][0]["created_at"]


def test_meetings_answered_at_the_same_moment_are_all_kept(tmp_path, monkeypatch):
    import threading
    import time
    real = T.MeetingTalk._rooms
    monkeypatch.setattr(T.MeetingTalk, "_rooms", lambda self: (real(self), time.sleep(0.05))[0])
    threads = [threading.Thread(target=keep, args=(tmp_path,), kwargs={"room": f"r{n}", "title": f"M{n}"}) for n in range(3)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert {r[1] for r in T.MeetingTalk(tmp_path).rows()} == {"M0", "M1", "M2"}


@pytest.mark.parametrize("entry", ['{"title": "x"}', '{"title": "x", "at": "soon", "rows": []}', '[]', '{"title": "x", "at": "2026-12-08T21:00:00+00:00", "rows": [1]}'])
def test_a_file_with_a_broken_entry_is_unread_until_the_next_answer_repairs_it(tmp_path, entry):
    """Grok's last look: the good meeting beside it was read, and then dropped without a word."""
    keep(tmp_path, room="good", title="Good")
    whole = (tmp_path / "recent_meetings.json").read_text().rstrip()
    (tmp_path / "recent_meetings.json").write_text(whole[:-1] + ', "r": ' + entry + "}")
    with pytest.raises(ValueError):
        T.MeetingTalk(tmp_path).rows()
    keep(tmp_path)
    assert {r[1] for r in T.MeetingTalk(tmp_path).rows()} == {"Vault issue"}


def test_production_passes_the_meeting_folder_on_to_the_chats():
    """Open question in Grok's review: without it MC would quote no meetings there, and say nothing about it."""
    from minimoi_portal.guild_mounts import production_environ
    assert production_environ({"MINIMOI_MC_ROOMS_STATE_DIR": "/x", "MINIMOI_GUILD_CHAT": "mc"})["MINIMOI_MC_ROOMS_STATE_DIR"] == "/x"


def test_only_his_own_meeting_is_kept_and_a_delayed_message_never_replaces_a_newer_one(tmp_path):
    assert keep(tmp_path, members=[{"id": "robert"}, {"id": "mc"}, {"id": "guest"}]) is False and T.MeetingTalk(tmp_path).rows() == []
    assert keep(tmp_path, members=[]) is False
    assert keep(tmp_path, reply="newer") and keep(tmp_path, reply="older", now=NOW - timedelta(minutes=3))
    assert [r[3] for r in T.MeetingTalk(tmp_path).rows()] == ["What now?", "newer"]


def test_a_meeting_heard_of_late_still_comes_once_into_a_chat_answered_in_between(tmp_path):
    """Grok's build review: the host hears of a reply a little later, and the chat may have been answered by then."""
    def told(reply, posted, heard):
        rows = [{"speaker_id": "robert", "text": "What now?", "created": ago(9)}, {"speaker_id": "mc", "text": "First.", "created": ago(8)},
                *([{"speaker_id": "mc", "text": reply, "created": posted}] if reply else [])]
        T.MeetingTalk(tmp_path).keep({"room": "r1", "title": "M", "members": [{"id": "robert"}, {"id": "mc"}], "rows": rows}, now=heard)
    texts = lambda since: [r["text"] for r in said(T.quoted([], meetings=T.MeetingTalk(tmp_path).rows(), since=since, now=NOW))]      # noqa: E731
    told(None, None, NOW - timedelta(minutes=4))
    assert texts(ago(6)) == ["What now?", "First."]                  # this chat was answered after the reply, before the news
    assert texts(ago(3)) == []                                       # and once it had them, they do not come again
    told("Second.", ago(2), NOW - timedelta(minutes=1))
    assert texts(ago(3)) == ["Second."]
    path = tmp_path / "recent_meetings.json"                         # as slice 10 wrote it: without the time it was heard
    doc = json.loads(path.read_text())
    doc["r1"]["rows"] = [r[:3] for r in doc["r1"]["rows"]]
    path.write_text(json.dumps(doc))
    assert texts(ago(3)) == ["Second."]


@pytest.mark.parametrize("change", [{"room": "../x"}, {"turn_id": "a/b"}, {"claim_id": None}, {"title": 3}, {"members": None}, {"rows": []}, {"extra": 1},
                                    {"rows": [{"created": ago(1), "speaker_id": "mc"}]}, {"rows": [{"created": "soon", "speaker_id": "mc", "text": "x"}]},
                                    {"rows": [{"created": ago(1), "speaker_id": "mc", "text": "x"}] * 11}])
def test_anything_else_than_a_meetings_latest_messages_is_refused(change):
    good = {"room": "r", "turn_id": "t", "claim_id": "c", "title": "M", "members": [], "rows": [{"created": ago(1), "speaker_id": "mc", "text": "x"}]}
    assert T.told(good) == good
    with pytest.raises(ValueError):
        T.told({**good, **change})
