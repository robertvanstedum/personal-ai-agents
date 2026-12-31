"""MC's chat list after Robert's production test, 12 Nov 2026: a date on every chat before today (in his zone, the same
rule on the server and in the browser), one "Show older chats" control instead of Newer · Older, and no empty
"New chat" rows (hidden at once, removed after a day, and never a chat with anything in it)."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from floor_helpers import write_headers
from floor_helpers import load_portal  # noqa: F401  (pytest fixture)
from floor_db_helpers import floor_db, floored, keyed  # noqa: F401  (pytest fixtures)

from minimoi_portal.guild_ui.adapters.contract import SourceResult
from minimoi_portal.guild_ui.conversations import LEGACY_ID, ConversationStore, is_empty_chat
from minimoi_portal.guild_ui.pages import _notes_probe, chat_when

API = "/guild-next/api/v1"
REPO = Path(__file__).resolve().parents[3]
NOW = datetime(2026, 11, 12, 20, 0, tzinfo=timezone.utc)          # Thu 12 Nov 2026, 2:00 PM in Chicago


# ── the date label: today's time, Yesterday, a short date, the year when it isn't this year ───────────────────────

@pytest.mark.parametrize("iso,label", [
    ("2026-11-12T21:24:00Z", "3:24 PM"),                 # today
    ("2026-11-12T06:01:00+00:00", "12:01 AM"),           # just after Chicago midnight: today
    ("2026-11-12T05:59:00Z", "Yesterday"),               # still the 11th in Chicago although the 12th in UTC
    ("2026-11-11T12:00:00Z", "Yesterday"),
    ("2026-11-10T12:00:00Z", "Tue 10 Nov"),
    ("2026-01-02T12:00:00Z", "Fri 2 Jan"),
    ("2025-12-30T12:00:00Z", "Tue 30 Dec 2025"),         # another year
    ("2026-11-12T12:00:00", "6:00 AM"),                  # no zone: read as UTC
])
def test_chat_list_label_follows_roberts_day(iso, label):
    assert chat_when(iso, NOW)["label"] == label


def test_late_evening_in_chicago_is_still_today_though_utc_has_moved_on():
    late = datetime(2026, 11, 13, 5, 30, tzinfo=timezone.utc)      # 11:30 PM on the 12th in Chicago
    assert chat_when("2026-11-12T06:30:00Z", late)["label"] == "12:30 AM"
    assert chat_when("2026-11-11T23:00:00Z", late)["label"] == "Yesterday"


def test_across_the_daylight_saving_change_yesterday_is_still_one_day():
    now = datetime(2026, 3, 9, 15, 0, tzinfo=timezone.utc)          # Mon 9 Mar, the day after clocks went forward
    assert chat_when("2026-03-08T05:30:00Z", now)["label"] == "Sat 7 Mar"           # 11:30 PM CST on the 7th
    assert chat_when("2026-03-08T18:00:00Z", now)["label"] == "Yesterday"
    assert chat_when("2026-03-07T18:00:00Z", now)["label"] == "Sat 7 Mar"


def test_full_moment_for_the_tooltip_and_unreadable_input():
    assert chat_when("2026-11-10T21:24:00Z", NOW)["full"] == "Tue 10 Nov 2026, 3:24 PM"
    assert chat_when("", NOW) == {"label": "", "full": ""}
    assert chat_when("not a date", NOW)["label"] == "not a date"


def test_the_browser_rule_matches_the_servers():
    """chat-sidebar.js's MiniMoiChatSidebar.when gives the same labels as pages.chat_when for the same moments."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    cases = ["2026-11-12T21:24:00Z", "2026-11-12T06:01:00Z", "2026-11-12T05:59:00Z", "2026-11-11T12:00:00Z",
             "2026-11-10T12:00:00Z", "2026-09-15T12:00:00Z", "2025-12-30T12:00:00Z", "2026-01-02T00:30:00Z"]
    script = (
        "global.window = {}; global.matchMedia = () => ({});"
        f"require({json.dumps(str(REPO / 'core/founders_ui/static/chat-sidebar.js'))});"
        f"const now = new Date({json.dumps(NOW.isoformat())});"
        f"console.log(JSON.stringify({json.dumps(cases)}.map(i => window.MiniMoiChatSidebar.when(i, now))));")
    done = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=20)
    assert done.returncode == 0, done.stderr
    browser = json.loads(done.stdout)
    for iso, got in zip(cases, browser):
        want = chat_when(iso, NOW)
        assert (got["label"], got["full"]) == (want["label"], want["full"]), iso


# ── what counts as an empty chat ───────────────────────────────────────────────────────────────────────────────

def _store(tmp_path):
    return ConversationStore(str(tmp_path), base_floor="shop")


def _age(store, cid, days):
    """Make a chat look created ``days`` ago (created and updated together, as a new chat is)."""
    path = os.path.join(store.dir, f"{cid}.json")
    with open(path) as f:
        conv = json.load(f)
    when = datetime.fromtimestamp(datetime.now(timezone.utc).timestamp() - days * 86400, timezone.utc).isoformat()
    conv["created_at"] = conv["updated_at"] = when
    with open(path, "w") as f:
        json.dump(conv, f)


def test_a_new_chat_is_empty_until_anything_is_kept_in_it(tmp_path):
    store = _store(tmp_path)
    fresh, _ = store.create("owner", key="k-fresh-0001")
    assert is_empty_chat(fresh)
    touched, _ = store.create("owner", key="k-touch-0001")
    assert not is_empty_chat(store.touch(touched["id"], "owner"))                       # a reply, even without a title
    titled, _ = store.create("owner", key="k-title-0001")
    assert not is_empty_chat(store.touch(titled["id"], "owner", first_text="Hello"))
    renamed, _ = store.create("owner", key="k-renam-0001")
    assert not is_empty_chat(store.rename(renamed["id"], "owner", "Named"))
    pinned, _ = store.create("owner", key="k-pinne-0001")
    assert not is_empty_chat(store.set_pinned(pinned["id"], "owner", True))
    turned, _ = store.create("owner", key="k-turne-0001")
    assert not is_empty_chat(store.record_route_turn(turned["id"], "owner", "mc", {"route_id": "x"}))
    assert not is_empty_chat({**fresh, "attachments": [{"asset_id": "a"}]})
    assert not is_empty_chat({**fresh, "documents": [{"id": "d"}]})
    assert not is_empty_chat({**fresh, "something_new": 1})                             # an unknown field is content
    assert not is_empty_chat(store.get(LEGACY_ID, "owner"))                             # the Shop floor thread, always


def test_lists_hide_empty_chats_but_keep_the_open_one(tmp_path):
    store = _store(tmp_path)
    empty, _ = store.create("owner", key="k-empty-0001")
    real, _ = store.create("owner", key="k-real--0001")
    store.touch(real["id"], "owner", first_text="Something")
    assert {c["id"] for c in store.list("owner")} == {empty["id"], real["id"], LEGACY_ID}       # the default is unchanged
    assert {c["id"] for c in store.list("owner", hide_empty=True)} == {real["id"], LEGACY_ID}
    assert empty["id"] in {c["id"] for c in store.list("owner", hide_empty=True, keep=empty["id"])}


# ── pruning: only empty, only old, only with the notes store's firm "nothing here" ─────────────────────────────

def test_prune_removes_old_empty_chats_and_nothing_else(tmp_path):
    store = _store(tmp_path)
    old_empty, _ = store.create("owner", key="k-oldem-0001")
    new_empty, _ = store.create("owner", key="k-newem-0001")
    old_real, _ = store.create("owner", key="k-oldre-0001")
    open_one, _ = store.create("owner", key="k-open--0001")
    others, _ = store.create("someone", key="k-other-0001")
    for cid in (old_empty["id"], old_real["id"], open_one["id"]):
        _age(store, cid, 3)
    _age(store, others["id"], 3)
    store.touch(old_real["id"], "owner")
    removed = store.prune_empty("owner", has_notes=lambda c: False, keep=open_one["id"])
    assert removed == [old_empty["id"]]
    left = {c["id"] for c in store.list("owner")}
    assert old_empty["id"] not in left and {new_empty["id"], old_real["id"], open_one["id"]} <= left
    assert store.get(others["id"], "someone")                                         # another account's chats are its own


@pytest.mark.parametrize("answer", [True, None, "yes", RuntimeError("database down")])
def test_any_doubt_about_notes_keeps_the_chat(tmp_path, answer):
    store = _store(tmp_path)
    conv, _ = store.create("owner", key="k-doubt-0001")
    _age(store, conv["id"], 3)

    def has_notes(_c):
        if isinstance(answer, Exception):
            raise answer
        return answer
    assert store.prune_empty("owner", has_notes=has_notes) == []
    assert store.get(conv["id"], "owner")


def test_the_notes_probe_says_false_only_on_a_clean_empty_read():
    class Floor:
        floor = "shop"

        def __init__(self, result):
            self.result, self.asked = result, []

        def for_floor(self, nf):
            self.asked.append(nf)
            return self

        def list_notes(self, limit):
            return self.result
    conv = {"notes_floor": "shop/c-0123456789ab"}
    empty = Floor(SourceResult("live", "ok", {"notes": [], "more": False}))
    assert _notes_probe(empty)(conv) is False and empty.asked == ["shop/c-0123456789ab"]
    assert _notes_probe(Floor(SourceResult("live", "ok", {"notes": [{"id": 1}]})))(conv) is True
    assert _notes_probe(Floor(SourceResult("live", "unknown", None)))(conv) is None
    assert _notes_probe(None)(conv) is None


# ── through the portal: the page, the API, a real note in the floor database ───────────────────────────────────

def _new(client, token):
    r = client.post(f"{API}/conversations", json=keyed(), headers=write_headers(token))
    assert r.status_code == 200, r.get_json()
    return r.get_json()["conversation"]


def _note(client, token, text, cid):
    r = client.post(f"{API}/notes", json=keyed(text=text, conversation_id=cid), headers=write_headers(token))
    assert r.status_code == 200, r.get_json()


def _folder(floored):
    return floored.app.extensions["guild_ui_next"]["services"].store.folder


def test_empty_new_chats_leave_the_list_but_starting_one_and_typing_still_works(floored):
    client = floored.owner()
    token = floored.csrf(client)
    empties = [_new(client, token)["id"] for _ in range(3)]
    started = _new(client, token)["id"]
    page = client.get(f"/guild-next/guild/build?c={started}").get_data(as_text=True)
    assert f'data-conv="{started}"' in page                                            # the open one is listed
    assert not any(f'data-conv="{cid}"' in page for cid in empties)                   # the untouched ones are not
    _note(client, token, "First words in the new chat", started)
    assert set(empties) <= {c["id"] for c in client.get(f"{API}/conversations").get_json()["conversations"]}  # the API's default is unchanged
    listed = client.get(f"{API}/conversations?hide_empty=1").get_json()["conversations"]
    assert started in [c["id"] for c in listed] and not set(empties) & {c["id"] for c in listed}
    assert next(c for c in listed if c["id"] == started)["title"] == "First words in the new chat"
    kept = client.get(f"{API}/conversations?hide_empty=1&keep={empties[0]}").get_json()["conversations"]
    assert empties[0] in [c["id"] for c in kept]


def test_a_chat_with_one_message_is_never_pruned_even_when_its_record_looks_untouched(floored):
    """A note kept while the conversation record could not be bumped (touch is best effort) still saves the chat:
    the notes store is asked before anything is removed."""
    client = floored.owner()
    token = floored.csrf(client)
    with_note = _new(client, token)["id"]
    empty = _new(client, token)["id"]
    _note(client, token, "one message", with_note)
    store = ConversationStore(_folder(floored), base_floor="shop")
    path = os.path.join(store.dir, f"{with_note}.json")
    with open(path) as f:
        conv = json.load(f)
    for k in ("kept_at",):                                                            # make the record look untouched
        conv.pop(k, None)
    conv["title"], conv["title_source"] = "New conversation", "default"
    with open(path, "w") as f:
        json.dump(conv, f)
    for cid in (with_note, empty):
        _age(store, cid, 3)
    client.get("/guild-next/guild/build")                                             # the page's housekeeping runs
    ids = {c.get("id") for c in store._all()}
    assert with_note in ids and empty not in ids
    assert "one message" in client.get(f"/guild-next/guild/build?c={with_note}").get_data(as_text=True)


def test_the_list_shows_dates_and_one_show_older_control(floored):
    client = floored.owner()
    token = floored.csrf(client)
    made = []
    for index in range(13):
        cid = _new(client, token)["id"]
        _note(client, token, f"Chat {index}", cid)
        made.append(cid)
    store = ConversationStore(_folder(floored), base_floor="shop")
    old_path = os.path.join(store.dir, f"{made[0]}.json")
    with open(old_path) as f:
        conv = json.load(f)
    conv["updated_at"] = "2025-06-03T15:00:00+00:00"
    with open(old_path, "w") as f:
        json.dump(conv, f)
    page = client.get(f"/guild-next/guild/build?c={made[-1]}").get_data(as_text=True)
    assert page.count("data-conv-link") == 10
    assert "data-conv-older" in page and ">Show older chats<" in page and "data-conv-top" in page
    assert ">Newer<" not in page and ">Older<" not in page and "history_page" not in page
    assert "Archived chats" in page                                                   # kept
    assert 'data-shown="10"' in page and "data-chat-when=" in page
    rows = client.get(f"{API}/conversations?offset=10&limit=10&hide_empty=1").get_json()
    assert rows["total"] == 14 and len(rows["conversations"]) == 4 and rows["more"] is False
    assert made[0] in [c["id"] for c in rows["conversations"]]
    first = client.get(f"{API}/conversations?offset=0&limit=10&hide_empty=1").get_json()
    assert len(first["conversations"]) == 10 and first["more"] is True
    page = client.get(f"/guild-next/guild/build?c={made[0]}").get_data(as_text=True)  # an older open chat stays on the page
    assert page.count("data-conv-link") == 14 and 'data-conv-older hidden' in page
    assert ">Tue 3 Jun 2025<" in page


@pytest.mark.parametrize("query", ["offset=-1", "limit=0", "limit=101"])
def test_bad_paging_is_refused(floored, query):
    client = floored.owner()
    assert client.get(f"{API}/conversations?{query}").status_code == 422


# ── opening the page with thousands of chats: unchanged files are not parsed again, housekeeping is hourly ─────

@pytest.fixture
def parsed(monkeypatch):
    """The chat files that were opened and parsed, by id, since the last clear()."""
    seen, real = [], ConversationStore._read

    def read(self, cid, principal=None, *, path=None):
        if path:                                              # a pass over the folder, not one chat asked for by id
            seen.append(cid)
        return real(self, cid, principal, path=path)
    monkeypatch.setattr(ConversationStore, "_read", read)
    return seen


def _titles(tmp_path):
    return {c["id"]: c["title"] for c in _store(tmp_path).list("owner")}       # a new store object, as every request makes


def test_only_new_and_changed_chats_are_parsed_and_every_change_is_seen_at_once(tmp_path, parsed):
    store = _store(tmp_path)
    a, b = (store.create("owner", key=f"k-kept-{n}-0001")[0]["id"] for n in "ab")
    first = _titles(tmp_path)
    parsed.clear()
    assert _titles(tmp_path) == first and store.current("owner") and len(store._all()) == 3 and parsed == []

    store.rename(a, "owner", "Renamed")
    assert _titles(tmp_path)[a] == "Renamed" and parsed == [a]                 # changed
    parsed.clear()
    c = store.create("owner", key="k-kept-c-0001")[0]["id"]
    assert c in _titles(tmp_path) and parsed == [c]                            # new
    parsed.clear()
    os.unlink(os.path.join(store.dir, f"{b}.json"))
    assert b not in _titles(tmp_path) and parsed == []                         # removed
    path = os.path.join(store.dir, f"{a}.json")
    with open(path) as f:
        whole = f.read()
    kept = os.stat(path)
    with open(path, "w") as f:                                                 # by another program, in place, same size and time
        f.write(whole.replace("Renamed", "Changed"))
    os.utime(path, ns=(kept.st_atime_ns, kept.st_mtime_ns))
    assert _titles(tmp_path)[a] == "Changed"


def test_a_damaged_chat_is_counted_tried_again_and_back_when_repaired(tmp_path, parsed):
    store = _store(tmp_path)
    cid = store.create("owner", key="k-damag-0001")[0]["id"]
    assert cid in {c["id"] for c in store.list("owner")} and store.unreadable == 0
    path = os.path.join(store.dir, f"{cid}.json")
    with open(path) as f:
        whole = f.read()
    with open(path, "w") as f:
        f.write("{")
    for _ in range(2):
        parsed.clear()
        assert cid not in {c["id"] for c in store.list("owner")}
        assert store.unreadable == 1 and store.damaged_at == os.stat(path).st_mtime and parsed == [cid]
    with open(path, "w") as f:
        f.write(whole)
    assert cid in {c["id"] for c in store.list("owner")} and (store.unreadable, store.damaged_at) == (0, 0.0)


def test_changing_a_returned_chat_never_changes_the_next_answer(tmp_path):
    store = _store(tmp_path)
    cid = store.create("owner", key="k-copy--0001", scope="board")[0]["id"]
    store.record_route_turn(cid, "owner", "mc", {"route_id": "x"})
    store.touch(cid, "owner")
    plain = store.create("owner", key="k-copy--0002")[0]["id"]
    before = json.dumps(store._all(), sort_keys=True)
    for got in (store.list("owner"), store._all(), [store.current("owner")], [store.current_for_scope("owner", "board")],
                [store.create("owner", key="k-copy--0001")[0]]):
        assert got[0]["id"] in (cid, plain, LEGACY_ID)
        for conv in got:
            for route in (conv.get("routes") or {}).values():
                route["turns"].append("spoiled")
            conv["title"] = "spoiled"
    assert json.dumps(store._all(), sort_keys=True) == before
    _age(store, plain, 3)
    seen = []
    store.prune_empty("owner", has_notes=lambda c: seen.append(c.update(title="spoiled")))
    assert seen and "spoiled" not in json.dumps(store._all())


def test_housekeeping_is_due_once_an_hour_for_each_owner(tmp_path):
    now = [5.0]                                                                # a clock that starts near zero, as after a reboot
    due = lambda who: _store(tmp_path).housekeeping_due(who, clock=lambda: now[0])
    assert [due("owner"), due("owner"), due("someone"), due("someone")] == [True, False, True, False]
    now[0] += 3599
    assert not due("owner")
    now[0] += 1
    assert due("owner") and not due("owner")


def test_opening_the_page_again_reads_no_old_empty_chat_and_shows_the_same(floored, monkeypatch, caplog):
    client = floored.owner()
    token = floored.csrf(client)
    chat = _new(client, token)["id"]
    _note(client, token, "Words only the owner may see", chat)
    monkeypatch.setattr("minimoi_portal.guild_ui.conversations._HOUSEKEPT", {})
    monkeypatch.setattr("minimoi_portal.guild_ui.conversations._KEPT", {})
    runs = []
    monkeypatch.setattr(ConversationStore, "prune_empty", lambda self, principal, **kw: runs.append(principal))
    with caplog.at_level("INFO", logger="guild_ui.mc"):
        shown = [client.get(f"/guild-next/guild/build?c={chat}").get_data(as_text=True) for _ in range(2)]
    assert len(runs) == 1
    # The second opening used the kept records; only the moment of reading may differ.
    plain = [re.sub(r"\d{4}-\d\d-\d\dT[\d:.]+(\+00:00|Z)|\d\d:\d\d UTC", "T", page) for page in shown]
    assert plain[0] == plain[1]
    assert all(f'data-conv="{chat}"' in page and "Words only the owner may see" in page for page in shown)
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("mc page opened in ")]
    assert len(lines) == 2 and not any("Words only" in line or chat in line for line in lines)


def test_the_page_line_names_the_slowest_steps_only():
    import logging
    from minimoi_portal.guild_ui import api
    now, said = [0.0], []
    laps = api._PageLaps(clock=lambda: now[0])
    for name, took in (("current conversation", 1.6), ("chat list", 0.01), ("housekeeping", 2.4)):
        now[0] += took
        laps.mark(name)
    handler = logging.Handler()
    handler.emit = lambda r: said.append(r.getMessage())
    log = api._mc_log()
    level = log.level
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    try:
        laps.say()
    finally:
        log.removeHandler(handler)
        log.setLevel(level)
    assert said == ["mc page opened in 4.0 s: housekeeping 2.4, current conversation 1.6"]
