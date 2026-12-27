"""The move of Chief of Staff's rows into the Action Log, rehearsed with made-up rows (specs/action-log.md, step 8).

Her side is built with her own code (the store writer, her actions tool, her due-date job, her reminder file), so
the rows, receipts and reminders have the form they have today. Codex's pre-save review asks for: existing ids kept
on every relation, a run interrupted twice, two identical comments, a rescheduled reminder, and every id, reference,
receipt and delivery count compared.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import jsonschema
import pytest

from domains.cos import follow_up_due, reminders
from domains.cos.store import actions_v2 as V2
from domains.cos.store.writer import StoreWriter
from services.partnership_tasks import action_log as AL
from services.partnership_tasks import action_log_move as MOVE

T0 = datetime(2026, 12, 20, 15, 0, tzinfo=timezone.utc)
NOW = "2026-12-29T12:00:00+00:00"
SCHEMA = json.loads((Path(__file__).resolve().parents[2] / "contracts/action-log/v1/records.schema.json").read_text())


def valid(kind, value):
    jsonschema.Draft202012Validator({"$ref": "#/$defs/" + kind, "$defs": SCHEMA["$defs"]}).validate(value)


class Hers:
    """Her list, her reminder file and her tool, on temporary folders."""

    def __init__(self, root: Path):
        self.store, self.reminders, self.n = root / "cos-store", root / "cos-reminders", 0
        self.writer = StoreWriter(self.store, "dev", clock=lambda: "2026-12-20T15:00:00+00:00")

    def call(self, op, at=T0, **args):
        self.n += 1
        out = V2.serve(self.writer, V2.BoundCall("dev", "owner", f"run-1:call-{self.n}", at), op, args,
                       remind=lambda row: follow_up_due.sync(row, now=at, root=self.reminders))
        assert out["status"] == 200, out
        return out["body"]["row"]

    def reminder_records(self):
        return json.loads((self.reminders / "reminders.json").read_text())["reminders"]

    def fingerprint(self):
        return {str(p.relative_to(p.parents[1])): hashlib.sha256(p.read_bytes()).hexdigest()
                for folder in (self.store, self.reminders) for p in sorted(folder.rglob("*")) if p.is_file()}


@pytest.fixture
def hers(tmp_path):
    h = Hers(tmp_path)
    a = h.call("open", title="Send the quarterly note", kind="follow-up", due="2026-12-30", detail="Same words.")
    a = h.call("comment", item_id=a["item_id"], revision=a["revision"], text="Same words.")     # two identical comments
    a = h.call("update", item_id=a["item_id"], revision=a["revision"], due="2027-01-05")        # the reminder is moved
    b = h.call("open", title="Renew the licence", due="2026-12-28")
    delivered = reminders.deliver_due(lambda text: {"ok": True, "message_id": 77},
                                      now=datetime(2026, 12, 28, 16, 0, tzinfo=timezone.utc), root=h.reminders)
    assert delivered["delivered"] == 1
    c = h.call("open", title="Look at the old plan", priority=3)
    c = h.call("close", item_id=c["item_id"], revision=c["revision"], outcome="dropped", note="No longer needed.")
    d = h.call("open", title="Book the room")
    d = h.call("close", item_id=d["item_id"], revision=d["revision"], outcome="done")
    e = h.call("open", title="Agree the release order", guildhall=True, **{"with": "mc"})
    reminders.add(datetime(2027, 1, 2, 15, 0, tzinfo=timezone.utc), "Call the dentist", "owner-asked-0001", now=T0,
                  root=h.reminders)                                                              # not an action
    h.ids = {"a": a["item_id"], "b": b["item_id"], "c": c["item_id"], "d": d["item_id"], "e": e["item_id"]}
    return h


def new_log(tmp_path):
    root = tmp_path / "action-log"
    root.mkdir(exist_ok=True)
    return AL.ActionLog(root, environment="dev", installation="home", clock=lambda: NOW, due_timezone="America/Chicago")


def test_every_row_moves_with_the_ids_it_has_and_nothing_differs(hers, tmp_path):
    before, log = hers.fingerprint(), new_log(tmp_path)
    report = MOVE.move(log, hers.store, hers.reminders)
    assert report == {"rows": 5, "moved": 5, "already_moved": 0, "changed_since_move": [], "not_ready": {},
                      "other_reminders_left": 1, "dated_without_reminder": []}
    result = MOVE.compare(log, hers.store, hers.reminders)
    assert result["differences"] == []
    assert result["counts"] == {"rows": 5, "comments": 3, "receipts": 10, "reminders": 3, "reminders_sent": 1,
                                "reminders_pending": 1}
    assert hers.fingerprint() == before                                   # her list and her reminders are untouched

    a = log.read(AL.OWNER, "get", {"id": hers.ids["a"]})
    assert a["action"]["id"].startswith("IF-") and a["action"]["revision"] == 4 and a["action"]["moved_from"] == "cos.in_flight"
    assert (a["action"]["due"], a["action"]["due_timezone"]) == ("2027-01-05", "America/Chicago")
    assert [c["text"] for c in a["comments"]] == ["Same words.", "Same words."]
    assert len({c["id"] for c in a["comments"]}) == 2 and all(c["id"].startswith("cmt-") for c in a["comments"])
    old = {r["operation_id"].split(":")[2]: r for r in hers.reminder_records() if hers.ids["a"] in r["operation_id"]}
    assert (old["2026-12-30"]["state"], old["2027-01-05"]["state"]) == ("withdrawn", "pending")
    assert a["reminder"]["id"] == old["2027-01-05"]["id"] and a["reminder"]["state"] == "pending"   # same id as today
    assert log._reminders[old["2026-12-30"]["id"]]["state"] == "cancelled"
    assert all(h["receipt_id"].startswith("rcpt-") for h in a["history"][:-1]) and a["history"][-1]["operation"] == "move"

    b = log.read(AL.OWNER, "get", {"id": hers.ids["b"]})
    assert b["reminder"]["state"] == "sent" and b["action"]["status"] == "open"          # delivered once, not again
    assert log.read(AL.OWNER, "reminders_due", {"on": "2027-12-31"})["reminders"] == [a["reminder"]]
    c = log.read(AL.OWNER, "get", {"id": hers.ids["c"]})
    assert (c["action"]["status"], c["action"]["outcome"], c["action"]["priority"]) == ("cancelled", "cancelled", 3)
    assert [x["text"] for x in c["comments"]] == ["No longer needed."]
    assert log.read(AL.OWNER, "get", {"id": hers.ids["d"]})["action"]["status"] == "done"

    lines = [json.loads(l) for l in (log.root / "journal.jsonl").read_text().splitlines()]
    assert len(lines) == 5
    for line in lines:
        valid("journal_line", line)
    for path in (log.root / "reminders").iterdir():
        valid("reminder", json.loads(path.read_text()))
    words = (log.root / "journal.jsonl").read_text() + "".join(p.read_text() for p in (log.root / "reminders").iterdir())
    assert "cos-due:" not in words and "Due today" not in words                # her retry key and its digest stay behind


def test_who_can_see_a_moved_row_and_that_it_works_like_any_other(hers, tmp_path):
    log = new_log(tmp_path)
    MOVE.move(log, hers.store, hers.reminders)
    a, e = hers.ids["a"], hers.ids["e"]
    assert log.read("cos", "get", {"id": a})["action"]["visible_to"] == [AL.OWNER, "cos"]
    with pytest.raises(AL.Refused) as hidden:
        log.read("mc", "get", {"id": a})                                   # her list was hers and the owner's
    assert (hidden.value.code, hidden.value.status) == ("not_found", 404)
    shared = log.read("mc", "get", {"id": e})["action"]                    # already a matter for the three of them
    assert (shared["visible_to"], shared["next_move"], shared["workers"]) == ([AL.OWNER, "cos", "mc"], "mc", ["cos", "mc"])
    reminder = log.read("cos", "get", {"id": a})["reminder"]["id"]
    after = log.write("cos", "update", {"id": a, "revision": 4, "due": "2027-01-09"}, "after-move-0001")
    assert after["action"]["revision"] == 5
    assert log.read("cos", "get", {"id": a})["reminder"] == dict(log._reminders[reminder], due="2027-01-09")   # same id
    closed = log.write("cos", "close", {"id": a, "revision": 5, "note": "Sent."}, "after-move-0002")
    assert closed["action"]["status"] == "done" and log._reminders[reminder]["state"] == "cancelled"


def test_a_move_interrupted_twice_ends_the_same_with_no_second_id(hers, tmp_path, monkeypatch):
    log = new_log(tmp_path)
    assert MOVE.move(log, hers.store, hers.reminders, limit=2)["moved"] == 2          # first stop: after two rows
    first = {i: [c["id"] for c in log._comments.get(i, [])] + [h["id"] for h in log._history[i]] for i in log._actions}
    assert len(first) == 2

    second = new_log(tmp_path)                                                         # a new process
    commits = {"n": 0}
    real = AL.ActionLog._commit

    def stops(self, action, entries):
        commits["n"] += 1
        if commits["n"] == 2:
            raise OSError("the disk went away")                                        # second stop: kept copy written, no line
        return real(self, action, entries)
    monkeypatch.setattr(AL.ActionLog, "_commit", stops)
    with pytest.raises(OSError):
        MOVE.move(second, hers.store, hers.reminders)
    monkeypatch.setattr(AL.ActionLog, "_commit", real)
    assert len((tmp_path / "action-log" / "journal.jsonl").read_text().splitlines()) == 3
    assert len(list((tmp_path / "action-log" / "moved" / "cos.in_flight").iterdir())) == 4   # one kept copy has no row yet

    third = new_log(tmp_path)
    report = MOVE.move(third, hers.store, hers.reminders)
    assert (report["moved"], report["already_moved"], report["not_ready"], report["changed_since_move"]) == (2, 3, {}, [])
    assert MOVE.compare(third, hers.store, hers.reminders)["differences"] == []
    for item, ids in first.items():                                                    # the first run's ids stand
        assert [c["id"] for c in third._comments.get(item, [])] + [h["id"] for h in third._history[item]] == ids
    everything = [e["id"] for l in (third.root / "journal.jsonl").read_text().splitlines()
                  for e in json.loads(l)["entries"] if e["record"] != "reminder"]
    assert len(everything) == len(set(everything)) and len(third._actions) == 5
    assert sum(h["operation"] == "move" for hs in third._history.values() for h in hs) == 5
    again = MOVE.move(new_log(tmp_path), hers.store, hers.reminders)                   # and once more: nothing to do
    assert (again["moved"], again["already_moved"]) == (0, 5)
    assert len((third.root / "journal.jsonl").read_text().splitlines()) == 5


def test_a_row_she_changed_after_its_move_is_reported_and_not_overwritten(hers, tmp_path):
    log = new_log(tmp_path)
    MOVE.move(log, hers.store, hers.reminders)
    b = hers.ids["b"]
    hers.call("comment", item_id=b, revision=1, text="Added on her list after the move.")
    report = MOVE.move(log, hers.store, hers.reminders)
    assert (report["moved"], report["already_moved"], report["changed_since_move"]) == (0, 4, [b])
    assert log.read(AL.OWNER, "get", {"id": b})["action"]["revision"] == 1 and log.read(AL.OWNER, "get", {"id": b})["comments"] == []
    assert [d["what"] for d in MOVE.compare(log, hers.store, hers.reminders)["differences"] if d["id"] == b][:1] == ["revision"]


def test_a_reminder_caught_mid_send_holds_its_row_back(hers, tmp_path):
    file = hers.reminders / "reminders.json"
    document = json.loads(file.read_text())
    for record in document["reminders"]:
        if hers.ids["a"] in record["operation_id"] and record["state"] == "pending":
            record["state"] = "sending"
    file.write_text(json.dumps(document))
    log = new_log(tmp_path)
    report = MOVE.move(log, hers.store, hers.reminders)
    assert report["not_ready"] == {hers.ids["a"]: "reminder_mid_send"} and report["moved"] == 4
    assert hers.ids["a"] not in log._actions and not (log.root / "moved" / "cos.in_flight" / (hers.ids["a"] + ".json")).exists()


def test_a_row_from_another_environment_and_a_taken_id_are_refused(hers, tmp_path):
    root = tmp_path / "other"
    root.mkdir()
    staging = AL.ActionLog(root, environment="staging", installation="home", clock=lambda: NOW)
    assert set(MOVE.move(staging, hers.store, hers.reminders)["not_ready"].values()) == {"row_from_another_environment"}
    assert not (root / "journal.jsonl").exists()
    log = new_log(tmp_path)
    one = MOVE.bundle(MOVE.read_source(hers.store, hers.reminders)["rows"][hers.ids["d"]], log, timezone_name="UTC")
    hidden = dict(one, action=dict(one["action"], next_move="mc"))                     # someone who could not see it
    with pytest.raises(ValueError):
        log.move_in(hidden)
    assert log.move_in(one)["result"] == "moved"
    other = dict(one, action=dict(one["action"], moved_from="another.list"))
    with pytest.raises(ValueError):
        log.move_in(other)                                                             # the id is taken


def test_the_rehearsal_command_prints_ids_and_counts_only(hers, tmp_path, capsys):
    (tmp_path / "action-log").mkdir()
    code = MOVE.main(["--store", str(hers.store), "--reminders", str(hers.reminders), "--to", str(tmp_path / "action-log"),
                      "--environment", "dev", "--installation", "home"])
    printed = capsys.readouterr().out
    assert code == 0 and json.loads(printed)["move"]["moved"] == 5 and json.loads(printed)["differences"] == []
    assert "quarterly" not in printed and "licence" not in printed
    with pytest.raises(SystemExit):
        MOVE.main(["--store", "x", "--to", "y", "--environment", "prod", "--installation", "home"])


def test_a_missing_misplaced_or_unreadable_source_stops_the_run_before_anything_is_written(hers, tmp_path):
    """Codex's review of dc87796f1: a reminder folder that was not there moved five rows with no reminders and
    reported no difference."""
    log, root = new_log(tmp_path), tmp_path / "action-log"
    before = sorted(p.name for p in root.rglob("*"))
    empty = tmp_path / "empty"
    empty.mkdir()
    garbled = tmp_path / "garbled"
    garbled.mkdir()
    (garbled / "reminders.json").write_text("{not json")
    other = Hers(tmp_path / "other")
    other.n = 100                                                                    # so its row has an id of its own
    other.call("open", title="Somebody else's row", due="2026-12-29")
    for store, source, why in ((hers.store, tmp_path / "nowhere", "reminder_source_missing"),
                               (hers.store, empty, "reminder_source_missing"),
                               (hers.store, garbled, "reminder_source_unreadable"),
                               (hers.store, None, "reminder_source_not_named"),
                               (hers.store, other.reminders, "reminders_of_another_store"),
                               (hers.store, MOVE.NO_REMINDERS, "open_dated_rows_need_a_reminder_source"),
                               (tmp_path / "no-store", hers.reminders, "store_has_no_row_folder")):
        for run in (MOVE.move, MOVE.compare):
            with pytest.raises(MOVE.SourceRefused, match=why):
                run(log, store, source)
    assert sorted(p.name for p in root.rglob("*")) == before and log.read(AL.OWNER, "list", {"open_only": False})["total"] == 0
    assert MOVE.main(["--store", str(hers.store), "--reminders", str(tmp_path / "nowhere"), "--to", str(root),
                      "--environment", "dev", "--installation", "home"]) == 2
    report = MOVE.move(log, hers.store, hers.reminders)                                  # the right source, first try
    assert (report["moved"], report["changed_since_move"], report["dated_without_reminder"]) == (5, [], [])
    assert MOVE.compare(log, hers.store, hers.reminders)["differences"] == []


def test_a_reminder_file_with_nothing_in_it_is_a_source_and_no_source_must_be_said(tmp_path):
    plain = Hers(tmp_path / "plain")
    done = plain.call("open", title="No date on this one")
    (plain.reminders / "reminders.json").parent.mkdir(parents=True, exist_ok=True)
    (plain.reminders / "reminders.json").write_text('{"reminders": []}')
    log = new_log(tmp_path)
    assert MOVE.move(log, plain.store, plain.reminders)["moved"] == 1
    assert MOVE.move(new_log(tmp_path), plain.store, MOVE.NO_REMINDERS)["already_moved"] == 1
    dated = plain.call("open", title="Dated, and her reminder file does not know it", due="2027-02-01")
    (plain.reminders / "reminders.json").write_text('{"reminders": []}')
    assert MOVE.move(new_log(tmp_path), plain.store, plain.reminders)["dated_without_reminder"] == [dated["item_id"]]
    assert done["item_id"] != dated["item_id"]
