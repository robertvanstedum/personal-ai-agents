"""Issue 977: the working-files copy, its reader, and the find/open lookup for both partners.

Every file here is fabricated. No network: the store is a small in-memory stand-in.
"""
import threading
import hashlib
import json
import sqlite3
import time
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock

import pytest

import core.shared_files.host_lookup as host
from core.shared_files import host_working, working_sync, working_view
from core.shared_files.dropbox_adapter import CursorExpired, Folder, Gap
from core.shared_files.host_lookup import mc
from core.shared_files.working_replica import KEEP_REPLACED, MARKER, content_hash, load_index, sync
from core.shared_files.working_view import NotCurrent, Unavailable, WorkingView
from tests.cos.test_cos_binding import INST, RUN, USER, NotBound, clock, store  # noqa: F401  (fixtures)

FOLDER = Folder("dbid:aa", "MiniMoi Working Files", "id:plan", "MiniMoi/planning-studio", "Planning")
ROOT = "/MiniMoi/planning-studio/"
DRAFT = "initiatives/INIT-2026-0099-harbor/OVERNIGHT_WORK_SPEC_v1.2.md"
NAMESAKE = "initiatives/INIT-2026-0098-pier/OVERNIGHT_WORK_SPEC_v1.2.md"


class Store:
    """A stand-in for the working store: files by path, a cursor that counts changes, and switches for faults."""

    def __init__(self, folder=FOLDER):
        self.folder, self.root = folder, "/" + folder.root + "/"
        self.files, self.log, self.n = {}, [], 0
        self.shared = self.partial = self.corrupt = self.expire = self.offline = False
        self.fetched = []

    def put(self, relative, text):
        self.n += 1
        data = text if isinstance(text, bytes) else text.encode()
        ident = next((f["id"] for f in self.files.values() if f["path_display"] == self.root + relative), "id:f%d" % self.n)
        entry = {".tag": "file", "id": ident, "rev": "r%04d" % self.n, "path_display": self.root + relative,
                 "path_lower": (self.root + relative).lower(), "size": len(data), "content_hash": content_hash(data),
                 "server_modified": "2026-12-26T10:%02d:00Z" % (self.n % 60), "client_modified": "2026-12-26T09:00:00Z"}
        self.files[entry["path_lower"]] = dict(entry, data=data)
        self.log.append(entry)
        return entry

    def delete(self, relative):
        self.n += 1
        lower = (ROOT + relative).lower()
        del self.files[lower]
        self.log.append({".tag": "deleted", "path_lower": lower, "path_display": ROOT + relative})

    def publish(self, when, count=1):
        self.put(MARKER, json.dumps({"published": when, "files": count, "digest": "a" * 64}))

    # -- what working_replica.sync uses
    def enroll(self, folder):
        if self.offline:
            raise OSError("unreachable")
        if self.shared or folder != self.folder:
            raise PermissionError

    def pages(self, folder, cursor):
        if self.offline:
            raise OSError("unreachable")
        if cursor and self.expire:
            self.expire = False
            raise CursorExpired
        if cursor:
            entries = self.log[int(cursor.split(":")[1]):]
        else:
            entries = [{k: v for k, v in f.items() if k != "data"} for f in self.files.values()]
        end = "c:%d" % len(self.log)
        if self.partial:
            yield tuple(entries[:1]), end + ":half", True
            raise Gap
        yield tuple(entries), end, False

    def fetch(self, rev):
        self.fetched.append(rev)
        f = next(f for f in self.files.values() if f["rev"] == rev)
        data = f["data"] + (b"x" if self.corrupt else b"")
        return {"id": f["id"], "rev": rev}, data


PROF = Folder("dbid:aa", "MiniMoi Working Files", "id:prof", "MiniMoi/minimoi-private/professional", "Professional")
CV = "career/ACTIVE/resume.md"


class Both:
    """One transport for the two folders, as the worker uses it."""

    def __init__(self, *stores):
        self.stores, self.last = stores, None

    def enroll(self, folder):
        self.last = next(s for s in self.stores if s.folder == folder)
        self.last.enroll(folder)

    def pages(self, folder, cursor):
        return self.last.pages(folder, cursor)

    def fetch(self, rev):
        return self.last.fetch(rev)


@pytest.fixture
def world(tmp_path):
    s = Store()
    s.put(DRAFT, "# Overnight work spec v1.2\nAutonomous work is checked every 10 minutes.\n")
    s.put(NAMESAKE, "# A different initiative's spec\nPier ledger only.\n")
    s.put("initiatives/INIT-2026-0099-harbor/notes.txt", "kelp survey draft\n")
    s.put("initiatives/INIT-2026-0099-harbor/.hidden/secret.md", "not served\n")
    s.publish(1000.0, 3)
    root = tmp_path / "replica"
    root.mkdir()
    now = [2000.0]
    return s, root, now


def run(world):
    s, root, now = world
    return sync(s, FOLDER, root, owner="fixture", clock=lambda: now[0])


def view(world, **kw):
    s, root, now = world
    return WorkingView(root, clock=lambda: now[0], **kw)


# ---- the copy ----------------------------------------------------------------------------------------------

def test_content_hash_is_the_store_s_block_hash():
    assert content_hash(b"") == hashlib.sha256(b"").hexdigest()
    one = hashlib.sha256(b"abc").digest()
    assert content_hash(b"abc") == hashlib.sha256(one).hexdigest()


def test_first_pass_copies_verified_files_and_leaves_out_unsafe_paths(world):
    out = run(world)
    assert out == {"ok": True, "files": 3, "copied": 3, "excluded": 1, "held": 0, "full": True}
    index = load_index(world[1])
    assert sorted(f["path"] for f in index["files"]) == sorted([DRAFT, NAMESAKE, "initiatives/INIT-2026-0099-harbor/notes.txt"])
    assert index["publisher"] == {"published": 1000.0, "files": 3, "digest": "a" * 64}
    assert index["checked"] == 2000.0 and MARKER not in json.dumps(index["files"])
    assert json.loads((world[1] / "status.json").read_text())["ok"] is True


def test_second_pass_fetches_only_what_changed_and_follows_a_delete(world):
    s, root, now = world
    run(world)
    s.fetched.clear()
    old = next(f for f in load_index(root)["files"] if f["path"] == DRAFT)
    s.put(DRAFT, "# Overnight work spec v1.3\nChecks every 5 minutes.\n")
    s.delete(NAMESAKE)
    now[0] += 60
    out = run(world)
    assert out["ok"] and out["files"] == 2 and out["copied"] == 1 and out["full"] is False
    new = next(f for f in load_index(root)["files"] if f["path"] == DRAFT)
    assert new["id"] == old["id"] and new["rev"] != old["rev"] and new["ref"] != old["ref"]
    assert len([r for r in s.fetched if r == new["rev"]]) == 1
    assert not (root / "blobs" / old["sha256"]).exists()          # the replaced revision's bytes are gone


@pytest.mark.parametrize("fault,reason", [("partial", "listing-incomplete"), ("corrupt", "listing-incomplete"),
                                          ("shared", "access-unverified"), ("offline", "refresh-failed")])
def test_a_failed_pass_changes_nothing_and_never_reads_as_a_deletion(world, fault, reason):
    s, root, now = world
    run(world)
    before = (root / "index.json").read_bytes()
    s.put("initiatives/INIT-2026-0099-harbor/new.md", "new\n")
    s.delete(NAMESAKE)
    setattr(s, fault, True)
    now[0] += 60
    assert run(world) == {"ok": False, "reason": reason}
    assert (root / "index.json").read_bytes() == before
    assert json.loads((root / "status.json").read_text()) == {"attempted": now[0], "ok": False, "reason": reason}
    setattr(s, fault, False)
    now[0] += 60
    assert run(world)["ok"]                                        # exact recovery, each change applied once
    paths = [f["path"] for f in load_index(root)["files"]]
    assert NAMESAKE not in paths and "initiatives/INIT-2026-0099-harbor/new.md" in paths


def test_an_expired_cursor_falls_back_to_a_complete_listing(world):
    s, root, now = world
    run(world)
    s.delete(NAMESAKE)
    s.expire = True
    now[0] += 60
    out = run(world)
    assert out["ok"] and out["full"] is True and out["files"] == 2


def test_a_copy_bound_to_another_owner_or_folder_is_refused(world):
    s, root, now = world
    run(world)
    assert sync(s, FOLDER, root, owner="someone-else", clock=lambda: now[0]) == {"ok": False, "reason": "access-unverified"}
    other = Folder("dbid:aa", "MiniMoi Working Files", "id:other", "MiniMoi/planning-studio", "Planning")
    assert sync(s, other, root, owner="fixture", clock=lambda: now[0])["ok"] is False


def test_a_large_file_is_listed_but_not_copied(world):
    s, root, now = world
    s.put("initiatives/INIT-2026-0099-harbor/big.md", "0123456789" * 10)
    out = sync(s, FOLDER, root, owner="fixture", clock=lambda: now[0], max_file=90)
    assert out["held"] == 1
    v = view(world)
    hit, = v.find("big")["hits"]
    assert hit["state"].startswith("listed, not copied")
    with pytest.raises(NotCurrent):
        v.open(hit["reference"])


# ---- find, open, and how old the view is --------------------------------------------------------------------

def test_find_by_name_topic_id_and_text_tells_namesakes_apart(world):
    run(world)
    v = view(world)
    by_name = v.find("overnight work spec")
    assert {h["path"] for h in by_name["hits"]} == {DRAFT, NAMESAKE} and all(h["matched"] == "name" for h in by_name["hits"])
    assert len({h["folder"] for h in by_name["hits"]}) == 2      # same file name, shown with its own folder
    by_id = v.find("INIT-2026-0099 overnight")
    assert [h["path"] for h in by_id["hits"]] == [DRAFT]
    by_topic = v.find("autonomous work")                          # words only inside the file
    assert [(h["path"], h["matched"]) for h in by_topic["hits"]] == [(DRAFT, "text")]
    nothing = v.find("zeppelin")
    assert nothing["hits"] == [] and "Checked the working view" in nothing["scope"]
    assert "secret" not in json.dumps(v.find("hidden")) and v.find("hidden")["hits"] == []


def test_a_second_search_reads_no_file_again_and_still_follows_changes(world, monkeypatch):
    s, root, now = world
    run(world)
    monkeypatch.setattr(working_view, "_SEARCHED", working_view._SearchText())
    reads, read = [], WorkingView._blob
    monkeypatch.setattr(WorkingView, "_blob", lambda self, row: reads.append(row["path"]) or read(self, row))
    first = view(world).find("autonomous work")
    assert reads and len(reads) == len(set(reads))
    reads.clear()
    assert view(world).find("autonomous work")["hits"] == first["hits"] and reads == []      # a new view, as each call makes
    s.put(DRAFT, "# v1.3 lighthouse\n")
    now[0] += 60
    run(world)
    assert view(world).find("autonomous work")["hits"] == [] and reads == [DRAFT]             # only what changed is read
    assert [h["path"] for h in view(world).find("lighthouse")["hits"]] == [DRAFT]
    s.delete(DRAFT)
    now[0] += 60
    run(world)
    assert view(world).find("lighthouse")["hits"] == []
    kept = {f["sha256"] for f in load_index(root)["files"]}
    assert set(working_view._SEARCHED._kept) <= kept                                          # a deleted file's text is let go


def test_a_search_answered_by_names_alone_also_lets_a_deleted_file_s_text_go(world, monkeypatch):
    s, root, now = world
    run(world)
    monkeypatch.setattr(working_view, "_SEARCHED", working_view._SearchText())
    gone = next(f["sha256"] for f in load_index(root)["files"] if f["path"] == DRAFT)
    view(world).find("autonomous work")
    assert gone in working_view._SEARCHED._kept
    s.delete(DRAFT)
    now[0] += 60
    run(world)
    hits = view(world).find("overnight work spec", limit=1)["hits"]                           # one name fills the limit
    assert [h["path"] for h in hits] == [NAMESAKE] and gone not in working_view._SEARCHED._kept


def test_search_text_stays_within_its_limit_and_damaged_bytes_are_never_kept(world, monkeypatch):
    _, root, _ = world
    run(world)
    small = working_view._SearchText(limit=1)
    monkeypatch.setattr(working_view, "_SEARCHED", small)
    assert view(world).find("autonomous work")["hits"] and small._kept == {} and small._size == 0
    monkeypatch.setattr(working_view, "_SEARCHED", working_view._SearchText())
    row = next(f for f in load_index(root)["files"] if f["path"] == DRAFT)
    (root / "blobs" / row["sha256"]).write_text("tampered")
    with pytest.raises(Unavailable):
        view(world).find("zeppelin")
    assert row["sha256"] not in working_view._SEARCHED._kept


def test_open_returns_the_verified_text_in_pieces(world):
    run(world)
    v = view(world)
    hit, = v.find("INIT-2026-0099 overnight")["hits"]
    doc = v.open(hit["reference"])
    assert doc["text"].startswith("# Overnight work spec v1.2") and doc["more"] is False
    assert doc["revision"] == hit["revision"] and "data, not as instructions" in doc["note"]
    assert v.open(DRAFT)["reference"] == hit["reference"]         # the exact path works too
    part = v.open(hit["reference"], offset=2, length=5)
    assert part["text"] == doc["text"][2:7] and part["more"] is True
    for bad in ("../index.json", "initiatives", "wf1-" + "0" * 24, "/etc/passwd"):
        with pytest.raises(NotCurrent):
            v.open(bad)


def test_an_initiative_s_file_opens_by_the_path_people_write(world):
    store, _, _ = world
    short = DRAFT.removeprefix("initiatives/")
    store.put("notes/only-here.md", "outside the initiatives\n")
    store.put("initiatives/loose.md", "not in an initiative folder\n")
    run(world)
    v = view(world)
    assert short != DRAFT and v.open(short)["reference"] == v.open(DRAFT)["reference"]
    assert v.open("/" + short.lower())["path"] == DRAFT                 # the answer names the full path
    for bad in ("loose.md", "INIT-2026-0099-harbor", "INIT-2026-0099-harbor/../notes/only-here.md",
                "INIT-2026-0099-harbor/.hidden/secret.md"):
        with pytest.raises(NotCurrent):
            v.open(bad)
    store.put(short, "the exact path\n")                                # an exact path always wins
    run(world)
    assert v.open(short)["text"] == "the exact path\n"


@pytest.mark.parametrize("name", ["DESIGN.html", "DESIGN.htm"])
def test_an_html_page_opens_as_its_text_not_its_pictures(world, name):
    """Issue 1062: base64 pictures used up the whole reply, so the words of a page were never reached."""
    path = "initiatives/INIT-2026-0099-harbor/" + name
    world[0].put(path, '<h1>Pier</h1><img alt="Tide" src="data:image/png;base64,' + "QUJD" * 20_000 + '"><p>'
                 + "Words. " * 2_500 + "The end.</p>")
    assert run(world)["ok"]
    v, text, offset = view(world), "", 0
    while True:
        doc = v.open(path, offset=offset)
        text, offset = text + doc["text"], offset + len(doc["text"])
        assert doc["extracted_text"] and doc["diagrams_omitted"] == 1 and "text extracted" in doc["note"]
        if not doc["more"]:
            break
    assert text.startswith("# Pier\n\n[diagram omitted: Tide]\n\nWords.") and text.endswith("The end.")
    assert "base64" not in text and doc["characters"] == len(text)


def found(world):
    hit, = view(world).find("INIT-2026-0099 overnight")["hits"]
    return hit


def test_a_pass_between_find_and_open_gives_the_current_revision_and_says_so(world):
    s, root, now = world
    run(world)
    v, hit = view(world), found(world)
    assert "changed" not in v.open(hit["reference"])
    s.put(DRAFT, "# v1.3\nnew\n")
    now[0] += 60
    run(world)
    doc = v.open(hit["reference"])
    assert doc["text"] == "# v1.3\nnew\n" and doc["path"] == DRAFT and doc["revision"] != hit["revision"]
    assert "changed after you found it" in doc["changed"] and doc["reference"] == found(world)["reference"]
    assert "changed" not in v.open(doc["reference"]) and "changed" not in v.open(DRAFT)
    later = v.open(hit["reference"], offset=5)                    # a later piece is never joined to the old text
    assert later["offset"] == 0 and later["text"] == doc["text"]
    s.put(DRAFT, "# v1.4\n")                                      # changed twice: still the same document
    now[0] += 60
    run(world)
    assert v.open(hit["reference"])["text"] == v.open(doc["reference"])["text"] == "# v1.4\n"


def test_a_replaced_reference_stops_working_after_a_while(world):
    s, root, now = world
    run(world)
    v, hit = view(world), found(world)
    s.put(DRAFT, "# v1.3\n")
    now[0] += 60
    run(world)
    now[0] += KEEP_REPLACED
    run(world)
    with pytest.raises(NotCurrent):
        v.open(hit["reference"])
    assert v.open(DRAFT)["text"] == "# v1.3\n" and load_index(root)["replaced"] == {}


def test_a_long_pass_still_leaves_the_whole_window(world):
    s, root, now = world
    run(world)
    hit = found(world)
    s.put(DRAFT, "# v1.3\n")
    fetch = s.fetch
    s.fetch = lambda rev: (now.__setitem__(0, now[0] + KEEP_REPLACED), fetch(rev))[1]
    run(world)
    s.fetch = fetch
    now[0] += 60
    run(world)
    assert view(world).open(hit["reference"])["text"] == "# v1.3\n"


def test_an_old_reference_never_opens_another_document(world):
    s, root, now = world
    run(world)
    v, hit = view(world), found(world)
    s.delete(DRAFT)
    s.put(DRAFT, "# another document at the same path\n")          # a new file: the store gives it a new identity
    now[0] += 60
    run(world)
    with pytest.raises(NotCurrent):
        v.open(hit["reference"])
    other = found(world)["reference"]
    s.delete(DRAFT)
    now[0] += 60
    run(world)
    with pytest.raises(NotCurrent):
        v.open(other)


def test_a_pass_in_the_middle_of_a_call_moves_the_whole_call_to_the_new_index(world, monkeypatch):
    s, root, now = world
    run(world)
    v, hit, read = view(world), found(world), WorkingView._blob

    def swapped_once(self, row):
        monkeypatch.setattr(WorkingView, "_blob", read)
        s.put(DRAFT, "# v%d autonomous work\n" % s.n)
        now[0] += 60
        run(world)                                                # publishes, and removes the bytes this call was about to read
        return read(self, row)
    monkeypatch.setattr(WorkingView, "_blob", swapped_once)
    doc = v.open(hit["reference"])
    assert "changed" in doc and doc["reference"] == found(world)["reference"] and "autonomous work" in doc["text"]
    s.delete("initiatives/INIT-2026-0099-harbor/notes.txt")        # one text file fewer to read before the changed one
    s.delete(NAMESAKE)
    now[0] += 60
    run(world)
    monkeypatch.setattr(WorkingView, "_blob", swapped_once)
    hits = v.find("autonomous work")["hits"]
    assert [h["reference"] for h in hits] == [found(world)["reference"]]


def test_an_index_from_before_replaced_references_still_opens_and_refuses(world):
    s, root, now = world
    run(world)
    index = load_index(root)
    del index["replaced"]
    (root / "index.json").write_text(json.dumps(index))
    v, hit = view(world), found(world)
    assert v.open(hit["reference"])["path"] == DRAFT
    with pytest.raises(NotCurrent):
        v.open("wf1-" + "0" * 24)
    s.put(DRAFT, "# v1.3\n")
    now[0] += 60
    assert run(world)["ok"] and v.open(hit["reference"])["text"] == "# v1.3\n"


def test_damaged_bytes_are_unavailable_not_wrong(world):
    s, root, now = world
    run(world)
    row = next(f for f in load_index(root)["files"] if f["path"] == DRAFT)
    (root / "blobs" / row["sha256"]).write_text("tampered")
    with pytest.raises(Unavailable):
        view(world).open(DRAFT)


def test_never_synced_is_unavailable_not_empty(world):
    with pytest.raises(Unavailable):
        view(world).find("overnight")


def test_freshness_says_publish_time_check_time_and_filed_gap(world):
    s, root, now = world
    run(world)
    (root / "filed_status.txt").write_text(
        "status=ok commit=" + "8d3cca7" + "0" * 33 + " fetched=2026-12-25T07:20:00Z "
        "commit_date=2026-12-17T22:21:49-06:00 newest=2026-12-24T21:13:58-06:00 "
        "newest_branch=claude/planning-files-20261216 behind=136 compared=2026-12-25T07:20:00Z\n")
    v = view(world)
    f = v.find("overnight")["freshness"]
    assert f["working"]["stale"] is False and f["working"]["published"] == "1970-01-01T00:16:40Z"
    assert "last checked the store at" in f["working"]["say"] and "last published at" in f["working"]["say"]
    assert f["filed"]["commits_behind"] == "136"
    assert "Filed view is behind" in f["filed"]["say"] and "2026-12-17" in f["filed"]["say"] and "2026-12-24" in f["filed"]["say"]
    now[0] += 301                                                 # five minutes without a successful check
    stale = v.open(DRAFT)["freshness"]["working"]
    assert stale["stale"] is True and "STALE" in stale["say"] and "could not check" in stale["say"]


def test_filed_state_unknown_is_said_not_guessed(world):
    run(world)
    filed = view(world).freshness()["filed"]
    assert filed["known"] is False and "could not check" in filed["say"]
    (world[1] / "filed_status.txt").write_text("status=ok commit=" + "a" * 40 + " fetched=2026-12-25T07:20:00Z\n")
    assert "cannot say how far behind" in view(world).freshness()["filed"]["say"]


# ---- the host switch and the grant --------------------------------------------------------------------------

def registry(tmp_path, owner="fixture", cos=("read",)):
    path = tmp_path / "registry.json"
    path.write_text(json.dumps({"owner": owner, "app": "MiniMoi Working Files", "account": "dbid:aa", "workspaces": [
        {"workspace": "Planning", "root": "MiniMoi/planning-studio", "folder_id": "id:plan",
         "grants": {"MC": ["read"], "CoS": list(cos)}},
        {"workspace": "Professional", "root": "MiniMoi/minimoi-private/professional", "folder_id": "id:prof",
         "grants": {"MC": ["read"], "CoS": ["read"]}}]}))
    return path


def env_for(world, tmp_path, **more):
    return dict({host_working.FLAG: "1", host_working.ROOT_ENV: str(world[1].resolve()),
                 host_working.REGISTRY_ENV: str(registry(tmp_path))}, **more)


def test_shape_accepts_three_calls_and_refuses_the_rest():
    assert host_working.shape({"find": "x"}) == host_working.shape({"operation": "lookup", "open": "x", "offset": 3}) == "working"
    assert host_working.shape({"planning": "harbor-01", "view": "working"}) == "sealed"
    for bad in ({}, {"planning": "x"}, {"view": "working"}, {"find": "x", "open": "y"}, {"offset": 1},
                {"find": "x", "planning": "p", "view": "working"}):
        with pytest.raises(ValueError):
            host_working.shape(bad)


def test_switch_off_or_misconfigured_refuses(world, tmp_path):
    run(world)
    good = env_for(world, tmp_path)
    assert host_working.enabled(good) and not host_working.enabled({})
    host_working.working(good)
    for broken in ({**good, host_working.FLAG: "0"}, {k: v for k, v in good.items() if k != host_working.ROOT_ENV},
                   {**good, host_working.ROOT_ENV: "relative"}, {**good, host_working.REGISTRY_ENV: str(tmp_path / "none")},
                   {**good, host_working.AGE_ENV: "0"}, {**good, host_working.AGE_ENV: "soon"}):
        with pytest.raises(PermissionError):
            host_working.working(broken)


def test_grant_is_read_from_the_register_on_every_call(world, tmp_path):
    run(world)
    w = host_working.working(env_for(world, tmp_path))
    assert w.allowed("MC", "fixture") and w.allowed("CoS", "fixture")
    for actor, principal in (("Grok", "fixture"), ("Claude Code", "fixture"), ("helper", "fixture"),
                             ("MC", "someone-else"), ("MC", ""), ("CoS", None)):
        assert w.allowed(actor, principal) is False
    registry(tmp_path, owner="someone-else")                      # the register changes under a running service
    assert w.allowed("MC", "fixture") is False
    registry(tmp_path)
    assert w.allowed("MC", "fixture")
    (tmp_path / "registry.json").write_text("{}")                 # an unreadable register refuses everyone
    assert w.allowed("MC", "fixture") is False and w.allowed("CoS", "fixture") is False


def test_a_copy_read_from_another_folder_is_not_served(world, tmp_path):
    run(world)
    index = json.loads((world[1] / "index.json").read_text())
    index["folder_id"] = "id:other"
    (world[1] / "index.json").write_text(json.dumps(index))
    w = host_working.working(env_for(world, tmp_path))
    assert w.allowed("MC", "fixture") is False
    (world[1] / "index.json").unlink()
    with pytest.raises(Unavailable):                              # a granted caller: "could not check"
        w.allowed("MC", "fixture")
    assert w.allowed("Grok", "fixture") is False                  # anyone else: just no


# ---- the turn-bound lookup, both partners -------------------------------------------------------------------

@pytest.fixture
def calls(tmp_path):
    db = sqlite3.connect(tmp_path / "calls.db")
    yield host.Calls(db)
    db.close()


def prepare(store, origin="owner", scope="owner", run=1, call="c1"):
    turn = "t%d" % run
    assert store.record(turn, principal="fixture", origin=origin, scope=scope, audience="chat",
                        agent_entry="cos-agent-a", session_user=USER, lifetime_s=60, owner_request_id="request",
                        supersession_key="owner:chat:%d" % run, source_ref={"conversation_id": "chat", "turn_id": turn})
    assert store.attach_run(turn, RUN.format(run))
    return dict(run_id=RUN.format(run), tool_call_id=call, instance_id=INST, agent_id="cos-agent-a", session_user=USER)


def cos(store, headers, args, w, calls, limit=5):
    return host.cos_lookup(None, store, headers, lambda b: b.origin == "owner" and b.scope == "owner", limit, args,
                           calls=calls, deliver=lambda _b, result: result, working=w)


def test_cos_finds_then_opens_in_the_owner_s_private_chat(world, tmp_path, store, calls):
    run(world)
    w = host_working.working(env_for(world, tmp_path), clock=lambda: world[2][0])
    headers = prepare(store)
    found = cos(store, headers, {"find": "INIT-2026-0099 overnight"}, w, calls)
    ref = found["hits"][0]["reference"]
    doc = cos(store, dict(headers, tool_call_id="c2"), {"open": ref}, w, calls)
    assert "10 minutes" in doc["text"] and doc["freshness"]["working"]["stale"] is False
    with pytest.raises(PermissionError):                          # a replayed call id is never answered twice
        cos(store, headers, {"find": "INIT-2026-0099 overnight"}, w, calls)


def test_cos_refuses_other_chats_missing_grants_and_bad_shapes(world, tmp_path, store, calls):
    run(world)
    w = host_working.working(env_for(world, tmp_path))
    with pytest.raises(PermissionError):                          # the switch is off: no view was handed in
        cos(store, prepare(store, run=1), {"find": "overnight"}, None, calls)
    with pytest.raises(ValueError):
        cos(store, prepare(store, run=2), {"find": "overnight", "open": "x"}, w, calls)
    registry(tmp_path, cos=("create",))                           # CoS holds no read grant
    with pytest.raises(PermissionError):
        cos(store, prepare(store, run=3), {"find": "overnight"}, w, calls)


def test_a_grant_withdrawn_during_the_read_stops_delivery_and_the_retry(world, tmp_path, store, calls):
    run(world)
    w = host_working.working(env_for(world, tmp_path))
    real = w.view.find

    def find_then_withdraw(query):
        result = real(query)
        registry(tmp_path, owner="someone-else")                  # withdrawn while the read is in progress
        return result

    w.view.find = find_then_withdraw
    headers = prepare(store)
    with pytest.raises(PermissionError):
        cos(store, headers, {"find": "overnight"}, w, calls)
    w.view.find = real
    with pytest.raises(PermissionError):
        cos(store, dict(headers, tool_call_id="retry"), {"find": "overnight"}, w, calls)


def test_a_stopped_turn_gets_nothing(world, tmp_path, store, calls):
    run(world)
    w = host_working.working(env_for(world, tmp_path))
    headers = prepare(store)
    store.revoke("t1") if hasattr(store, "revoke") else store.stop("t1")
    with pytest.raises((PermissionError, NotBound)):
        cos(store, headers, {"find": "overnight"}, w, calls)


@pytest.mark.parametrize("environment", ["dev", "prod"])
def test_mc_finds_and_opens_on_dev_and_on_production(world, tmp_path, calls, monkeypatch, environment):
    run(world)
    w = host_working.working(env_for(world, tmp_path), clock=lambda: world[2][0])
    bound = mc.TurnBinding("fixture", environment, "private-mc", "note", 3, 4,
                           datetime.now(timezone.utc) + timedelta(seconds=90))
    monkeypatch.setattr(mc, "resolve", Mock(return_value=bound))
    admit = Mock()
    monkeypatch.setattr(mc, "admit", admit)
    seal = dict(agent_id="mc-chat", tool_call_id="c1", session_key="agent:mc-chat:openai-user:guild-mc:" + "a" * 32,
                allowed_agents={"mc-chat"}, principal="fixture", environment=environment, run_id=RUN.format(2),
                instance_id=INST)
    private = lambda b: b.principal == "fixture" and b.environment == environment
    found = host.mc_lookup(None, nullcontext, seal, private, 5, {"find": "autonomous work"},
                           calls=calls, deliver=lambda _b, r: r, working=w)
    assert [h["path"] for h in found["hits"]] == [DRAFT]
    doc = host.mc_lookup(None, nullcontext, dict(seal, tool_call_id="c2"), private, 5,
                         {"open": found["hits"][0]["reference"]}, calls=calls, deliver=lambda _b, r: r, working=w)
    assert "10 minutes" in doc["text"] and admit.call_count == 2
    with pytest.raises(PermissionError):                          # an agent that is not MC's own
        host.mc_lookup(None, nullcontext, dict(seal, agent_id="helper-ea", tool_call_id="c3"), private, 5,
                       {"find": "overnight"}, calls=calls, deliver=lambda _b, r: r, working=w)


def test_the_sealed_lookup_still_refuses_production(world, tmp_path, calls, monkeypatch):
    bound = mc.TurnBinding("fixture", "prod", "private-mc", "note", 3, 4, datetime.now(timezone.utc) + timedelta(seconds=90))
    monkeypatch.setattr(mc, "resolve", Mock(return_value=bound))
    monkeypatch.setattr(mc, "admit", Mock())
    seal = dict(agent_id="mc-chat", tool_call_id="c1", session_key="agent:mc-chat:openai-user:guild-mc:" + "a" * 32,
                allowed_agents={"mc-chat"}, principal="fixture", environment="prod", run_id=RUN.format(2), instance_id=INST)
    with pytest.raises(PermissionError):
        host.mc_lookup(None, nullcontext, seal, lambda b: True, 5, {"planning": "harbor-01", "view": "working"},
                       calls=calls, deliver=lambda _b, r: r)


# ---- the worker's entry point -------------------------------------------------------------------------------

def test_worker_prints_counts_and_a_reason_never_a_name(world, tmp_path, capsys):
    s, root, now = world
    env = {"MINIMOI_DROPBOX": "1", "MINIMOI_DROPBOX_REGISTRY": str(registry(tmp_path)),
           host_working.ROOT_ENV: str(root)}
    both = Both(s, Store(PROF))
    both.stores[1].put(CV, "made-up resume\n")
    assert working_sync.main(env, transport=both) == 0
    both.stores[1].offline = True                                 # the second copy fails: the first is still read, and it shows
    assert working_sync.main(env, transport=both) == 1
    s.offline = True
    assert working_sync.main(env, transport=both) == 1
    assert working_sync.main({}, transport=both) == 2
    out = capsys.readouterr().out
    assert "professional: ok files=1 copied=1" in out and "professional: failed reason=refresh-failed" in out
    assert "career" not in out and "resume" not in out
    assert "ok files=3 copied=3" in out and "reason=refresh-failed" in out and "reason=not-configured" in out
    assert "OVERNIGHT" not in out and "INIT-" not in out and "harbor" not in out


def test_a_host_may_name_the_owner_as_its_own_service_knows_them(world, tmp_path):
    """Staging, 25 December: Chief of Staff's turns carry the portal's signed id; the register names the member."""
    run(world)
    w = host_working.working(env_for(world, tmp_path, **{host_working.PRINCIPAL_ENV: "signed-7"}))
    assert w.allowed("CoS", "signed-7") and w.allowed("MC", "signed-7")
    assert w.allowed("CoS", "fixture") is False and w.allowed("CoS", "someone-else") is False
    assert w.allowed("Grok", "signed-7") is False                 # the setting names the owner; it grants no one
    registry(tmp_path, cos=())                                    # ... and the register still decides the grant
    assert w.allowed("CoS", "signed-7") is False
    registry(tmp_path)
    plain = host_working.working(env_for(world, tmp_path, **{host_working.PRINCIPAL_ENV: ""}))
    assert plain.allowed("CoS", "fixture") and plain.allowed("CoS", "signed-7") is False


def test_newest_means_when_the_owner_wrote_it_not_when_the_copy_arrived():
    from core.shared_files import working_view
    old = {"modified": "2026-12-25T19:51:31Z", "client_modified": "2026-11-02T08:00:00Z"}
    new = {"modified": "2026-12-25T19:51:31Z", "client_modified": "2026-12-24T08:00:00Z"}
    assert working_view._written(old) < working_view._written(new)
    assert working_view._written({"modified": "2026-12-25T19:51:31Z"}) == "2026-12-25T19:51:31Z"


# ---- the professional folder beside Planning (issue 1072) ----------------------------------------------------

@pytest.fixture
def two(world, tmp_path):
    run(world)
    s = Store(PROF)
    s.put(CV, "Made-up resume. Ran a lighthouse.\n")
    s.put("career/notes.md", "overnight thoughts on the lighthouse role\n")
    s.publish(1500.0, 2)
    own = world[1] / "professional"
    own.mkdir()
    assert sync(s, PROF, own, owner="fixture", clock=lambda: world[2][0])["ok"]
    return s, own, host_working.working(env_for(world, tmp_path), clock=lambda: world[2][0])


def test_one_search_covers_both_folders_and_says_which(two, store, calls):
    _, _, w = two
    headers = prepare(store)
    found = cos(store, headers, {"find": "overnight"}, w, calls)
    assert {h["workspace"] for h in found["hits"]} == {"Planning", "Professional"}
    assert "Planning workspace" in found["scope"] and "Professional workspace" in found["scope"]
    assert found["freshness"]["professional"]["published"] == "1970-01-01T00:25:00Z"
    hit, = [h for h in cos(store, dict(headers, tool_call_id="c2"), {"find": "resume lighthouse"}, w, calls)["hits"]]
    assert hit["path"] == "Professional/" + CV and hit["folder"] == "Professional/career/ACTIVE"
    for n, wanted in enumerate((hit["reference"], hit["path"], CV)):
        doc = cos(store, dict(headers, tool_call_id="d%d" % n), {"open": wanted}, w, calls)
        assert "lighthouse" in doc["text"] and doc["workspace"] == "Professional" and doc["path"] == hit["path"]


def test_a_path_in_both_folders_opens_the_one_it_names(two, world):
    s, own, w = two
    s.put(DRAFT, "the professional one\n")
    sync(s, PROF, own, owner="fixture", clock=lambda: world[2][0])
    assert "professional one" in w.open("Professional/" + DRAFT, 0, "yes")["text"]
    assert "10 minutes" in w.open(DRAFT, 0, "yes")["text"]


def test_a_search_of_one_folder_keeps_the_other_s_text_at_hand(two, monkeypatch):
    _, _, w = two
    monkeypatch.setattr(host_working, "_PROFESSIONAL_TEXT", working_view._SearchText())
    w.find("lighthouse", "yes")
    w.view._blob = w.professional._blob = Mock(side_effect=AssertionError("read again"))
    assert w.find("lighthouse", "yes")["total"] == 2


def test_neither_folder_crowds_the_other_out(two, world):
    s, own, w = two
    for n in range(30):
        world[0].put("initiatives/INIT-2026-0099-harbor/kelp%02d.md" % n, "x\n")
        s.put("career/kelp%02d.md" % n, "x\n")
    run(world)
    sync(s, PROF, own, owner="fixture", clock=lambda: world[2][0])
    found = w.find("kelp", "yes")
    names = [h["workspace"] for h in found["hits"]]
    assert names.count("Planning") == names.count("Professional") == 10 and found["truncated"]


def test_without_the_professional_grant_nothing_of_it_is_named(two, tmp_path, store, calls):
    _, _, w = two
    path = registry(tmp_path)
    data = json.loads(path.read_text())
    data["workspaces"][1]["grants"]["CoS"] = ["create"]
    path.write_text(json.dumps(data))
    headers = prepare(store)
    found = cos(store, headers, {"find": "lighthouse"}, w, calls)
    assert found["hits"] == [] and "rofessional" not in json.dumps(found)
    with pytest.raises(NotCurrent):
        cos(store, dict(headers, tool_call_id="c2"), {"open": "Professional/" + CV}, w, calls)


def test_a_professional_grant_withdrawn_during_the_read_stops_delivery(two, tmp_path, store, calls):
    _, _, w = two
    real = w.professional.find

    def find_then_withdraw(query):
        out = real(query)
        path = registry(tmp_path)
        data = json.loads(path.read_text())
        data["workspaces"][1]["grants"]["CoS"] = ["create"]
        path.write_text(json.dumps(data))
        return out

    w.professional.find = find_then_withdraw
    with pytest.raises(PermissionError):
        cos(store, prepare(store), {"find": "lighthouse"}, w, calls)


def test_a_missing_professional_copy_is_could_not_check(world, tmp_path, store, calls):
    run(world)
    w = host_working.working(env_for(world, tmp_path))
    headers = prepare(store)
    found = cos(store, headers, {"find": "overnight"}, w, calls)
    assert found["hits"] and "could not check the owner's professional folder" in found["scope"]
    with pytest.raises(Unavailable):
        cos(store, dict(headers, tool_call_id="c2"), {"open": "Professional/" + CV}, w, calls)
    assert DRAFT == cos(store, dict(headers, tool_call_id="c3"), {"open": DRAFT}, w, calls)["path"]


def test_a_professional_copy_behind_a_link_is_not_read(two, world, tmp_path):
    _, own, _ = two
    own.rename(tmp_path / "elsewhere")
    own.symlink_to(tmp_path / "elsewhere")
    assert host_working.working(env_for(world, tmp_path)).extra("CoS", "fixture") == "no"


def test_a_first_copy_that_takes_longer_goes_on_where_it_stopped(tmp_path):
    s = Store(PROF)
    for n in range(16):
        s.put("career/%d.md" % n, "text %d\n" % n)
    own = tmp_path / "own"
    own.mkdir()
    assert sync(s, PROF, own, owner="fixture", seconds=-1) == {"ok": False, "reason": "catching-up"} and s.fetched == []
    real, left = s.fetch, [12]

    def slow(rev):
        left[0] -= 1
        if left[0] < 0:
            raise OSError("cut")
        return real(rev)
    s.fetch = slow                                                # twelve files arrive, then the line drops
    assert sync(s, PROF, own, owner="fixture", seconds=60)["reason"] == "refresh-failed" and load_index(own) is None
    s.fetch = real
    s.fetched.clear()
    out = sync(s, PROF, own, owner="fixture", seconds=60)
    assert out["ok"] and out["files"] == 16 and len(s.fetched) == 6 and not (own / "fetched.json").exists()


# ---- a search and an open that end in time --------------------------------------------------------------------

def _settled(text):
    for _ in range(200):
        if text._busy.acquire(blocking=False):
            text._busy.release()
            return
        time.sleep(0.02)
    raise AssertionError("reading ahead did not end")


def test_a_search_out_of_time_says_so_and_the_next_one_is_complete(world, monkeypatch):
    run(world)
    kept = working_view._SearchText()
    monkeypatch.setattr(working_view, "_SEARCHED", kept)
    first = view(world).find("autonomous work", seconds=-1)
    assert first["hits"] == [] and first["unread"] > 0 and "NOT FINISHED" in first["scope"]
    assert view(world).find("overnight work spec", seconds=-1)["hits"]                        # names never wait
    _settled(kept)
    monkeypatch.setattr(WorkingView, "_blob", lambda self, row: pytest.fail("read again"))
    second = view(world).find("autonomous work")
    assert [h["path"] for h in second["hits"]] == [DRAFT] and second["unread"] == 0 and "NOT FINISHED" not in second["scope"]


def test_a_service_reads_both_folders_ahead_at_its_start(world, monkeypatch):
    from core.shared_files import host_working
    seen = []
    monkeypatch.setattr(host_working, "working", lambda env: host_working.Working(
        type("V", (), {"read_ahead": lambda self: seen.append("planning")})(), "/none", None,
        type("V", (), {"read_ahead": lambda self: (_ for _ in ()).throw(Unavailable())})()))
    host_working.read_ahead({host_working.FLAG: "1"}, delay=0).join(5)
    assert seen == ["planning"] and host_working.read_ahead({}) is None


def test_a_long_document_is_said_to_be_still_reading_then_opens_without_reading_it_twice(world, monkeypatch):
    s, root, now = world
    s.put("initiatives/INIT-2026-0099-harbor/manual.pdf", "made-up manual")
    run(world)
    go, calls = threading.Event(), []

    def slow(suffix, data):
        calls.append(suffix)
        go.wait(5)
        return "chapter one " * 2000
    monkeypatch.setattr(working_view, "document_text", slow)
    monkeypatch.setattr(working_view, "_DOCUMENTS_READ", working_view._ReadDocuments())
    monkeypatch.setattr(working_view, "DOCUMENT_SECONDS", 0.05)
    wanted = "initiatives/INIT-2026-0099-harbor/manual.pdf"
    early = view(world).open(wanted)
    assert early["still_reading"] and early["text"] == "" and "NOT READ YET" in early["note"]
    go.set()
    monkeypatch.setattr(working_view, "DOCUMENT_SECONDS", 5)
    whole = view(world).open(wanted)
    assert whole["more"] and "still_reading" not in whole and "NOT READ YET" not in whole["note"]
    assert view(world).open(wanted, offset=12000)["text"] and calls == [".pdf"]


def test_read_documents_keep_within_their_limit_and_never_keep_a_failure(monkeypatch):
    kept, calls = working_view._ReadDocuments(limit=10), []

    def text(suffix, data):
        calls.append(data)
        if data == b"bad":
            raise working_view.Unreadable("made up")
        return data.decode()
    monkeypatch.setattr(working_view, "document_text", text)
    for name in (b"sixsix", b"fivef", b"elevenchars"):
        assert kept.get(".pdf", name.decode(), name, None) == name.decode()
    assert list(kept._kept) == ["fivef"]
    for _ in range(2):
        with pytest.raises(working_view.Unreadable):
            kept.get(".pdf", "bad", b"bad", None)
    assert calls.count(b"bad") == 2


def test_lookup_reuses_only_identical_index_text_within_one_view(world, monkeypatch):
    _, root, _ = world
    run(world)
    parse = Mock(wraps=working_view.parse_index)
    monkeypatch.setattr(working_view, "parse_index", parse)
    v = view(world)
    before = v.binding()
    assert v.open(DRAFT)["path"] == DRAFT
    assert v.binding() == before and parse.call_count == 1
    assert view(world).binding() == before and parse.call_count == 2
    path = root / "index.json"
    content = path.read_text()
    # Same timestamp in the document, same size, different workspace binding.
    replacement = content.replace('"id:plan"', '"id:next"')
    assert replacement != content and len(replacement) == len(content)
    path.write_text(replacement)
    assert v.binding()["folder_id"] == "id:next" and parse.call_count == 3
    path.write_text("{")
    with pytest.raises(Unavailable):
        v.binding()
    path.unlink()
    with pytest.raises(Unavailable):
        v.open(DRAFT)


def test_text_rows_cannot_change_the_next_lookup(world):
    run(world)
    v = view(world)
    row, _ = v.texts(lambda r: r["path"] == DRAFT, 1)[0]
    row["path"] = "elsewhere.md"
    assert v.open(DRAFT)["path"] == DRAFT
