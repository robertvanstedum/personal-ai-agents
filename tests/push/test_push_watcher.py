"""Master Craftsman's watcher (#787): only his own floor rows push, it starts at the newest row, it only reads the
floor, and it finds each message's conversation. Runs the floor store's own SQL on SQLite (floor_db_helpers)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "guild" / "shop_floor"))

from floor_db_helpers import DownFloor, SqliteFloor  # noqa: E402
from minimoi_portal import push as push_mod  # noqa: E402
from minimoi_portal.guild_ui.stores import (CHIEF_OF_STAFF, CODEX, GUILD_PLATFORM, MASTER_CRAFTSMAN,  # noqa: E402
                                            Author)
from minimoi_portal.guild_ui.mc.backend import MASTER_CRAFTSMAN_STUB  # noqa: E402
from minimoi_portal.push.watcher import CURSOR, MasterCraftsmanWatcher, conversation_of  # noqa: E402
from push_fakes import BASE, clock, fake, keyed, service, subscription  # noqa: E402

PYTEST_FIXTURES = (clock, fake, keyed, service)
OWNER = Author("robert", "owner", "Robert")


def _note(store, n, author, floor=None):
    target = store if floor is None else store.for_floor(floor)
    assert target.add_note(f"req-{n}", f"secret words {n}", author).outcome == "kept"


def _world(tmp_path, service, clock):
    floor_db = SqliteFloor(tmp_path / "floor")
    store = floor_db.store()
    service._navigate = push_mod.navigate_for(BASE)
    service.store.upsert("robert", subscription(1), 1.0)
    return floor_db, store, MasterCraftsmanWatcher(service, lambda: store)


def test_first_start_takes_the_newest_row_so_nothing_old_is_pushed(tmp_path, service, fake, clock):
    floor_db, store, watcher = _world(tmp_path, service, clock)
    for n in range(3):
        _note(store, n, MASTER_CRAFTSMAN)
    assert watcher.poll() == []                                           # cursor set to the newest row, no push
    assert fake.posted == []
    assert watcher.poll() == []
    _note(store, 3, MASTER_CRAFTSMAN)
    assert watcher.poll() == [("floor-4", "sent")]
    assert len(fake.posted) == 1
    assert (tmp_path / "push" / CURSOR).exists()


def test_only_master_craftsmans_own_rows_push(tmp_path, service, fake, clock):
    floor_db, store, watcher = _world(tmp_path, service, clock)
    watcher.poll()
    for n, author in enumerate((OWNER, GUILD_PLATFORM, MASTER_CRAFTSMAN_STUB, CHIEF_OF_STAFF, CODEX)):
        _note(store, n, author)
    assert watcher.poll() == []
    _note(store, 10, MASTER_CRAFTSMAN)
    _note(store, 11, OWNER)
    assert [m for m, _ in watcher.poll()] == ["floor-6"]
    assert watcher.poll() == []                                           # the cursor moved past it
    before = {t: floor_db.rows(t) for t in ("floor_messages", "floor_postits", "floor_continue", "floor_requests")}
    watcher.poll()
    assert before == {t: floor_db.rows(t) for t in before}                # the floor is only read
    payload = str(fake.payloads)
    assert "secret words" not in payload


def test_each_message_opens_its_own_conversation(tmp_path, service, fake, clock):
    floor_db, store, watcher = _world(tmp_path, service, clock)
    watcher.poll()
    _note(store, 1, MASTER_CRAFTSMAN, floor="guild/c-0123456789ab")
    assert watcher.poll() == [("floor-1", "sent")]
    assert fake.payloads[-1]["notification"]["navigate"] == f"{BASE}/guild-next/guild/build?c=c-0123456789ab"
    clock.advance(30)
    _note(store, 2, MASTER_CRAFTSMAN)                                     # the Shop floor thread (the floor's own key)
    watcher.poll()
    assert fake.payloads[-1]["notification"]["navigate"] == f"{BASE}/guild-next/guild/build?c=shop-floor-thread"
    clock.advance(30)
    _note(store, 3, MASTER_CRAFTSMAN, floor="cos-board")                  # no conversation of its own
    watcher.poll()
    assert fake.payloads[-1]["notification"]["navigate"] == f"{BASE}/guild-next/guild/build"


def test_conversation_mapping():
    assert conversation_of("guild", "guild") == "shop-floor-thread"
    assert conversation_of("guild/c-0123456789ab", "guild") == "c-0123456789ab"
    assert conversation_of("guild/shop-floor-thread", "guild") == "guild/shop-floor-thread"
    assert conversation_of("other/c-0123456789ab", "guild") == "other/c-0123456789ab"


def test_a_visible_chat_and_a_burst_follow_the_caps(tmp_path, service, fake, clock):
    floor_db, store, watcher = _world(tmp_path, service, clock)
    watcher.poll()
    service.seen("master_craftsman", "c-0123456789ab")
    _note(store, 1, MASTER_CRAFTSMAN, floor="guild/c-0123456789ab")
    _note(store, 2, MASTER_CRAFTSMAN, floor="guild/c-bbbbbbbbbbbb")
    _note(store, 3, MASTER_CRAFTSMAN, floor="guild/c-bbbbbbbbbbbb")
    assert watcher.poll() == [("floor-1", "visible"), ("floor-2", "sent"), ("floor-3", "joined")]
    clock.advance(21)
    push_mod_service = push_mod._SERVICE
    try:
        push_mod._SERVICE, push_mod._WATCHER = service, watcher
        push_mod.tick()                                                   # the push thread's pass sends the joined one
    finally:
        push_mod._SERVICE, push_mod._WATCHER = push_mod_service, None
    assert len(fake.posted) == 2


def test_an_unreadable_floor_is_skipped_and_tried_again(tmp_path, service, fake, caplog):
    down = DownFloor()
    watcher = MasterCraftsmanWatcher(service, lambda: down)
    assert watcher.poll() == [] and watcher.poll() == []
    assert caplog.text.count("Master Craftsman watcher") == 1             # logged once, not once per tick
    assert MasterCraftsmanWatcher(service, lambda: None).poll() == []
    assert not (tmp_path / "push" / CURSOR).exists()
