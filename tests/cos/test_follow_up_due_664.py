"""#664: a follow-up Chief of Staff takes for "next week" is dated, comes back as one reminder, and a long detail never
fails the save or reaches the owner as a retry. The store, the actions tool v2 and the reminder store run for real."""
import json
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from domains.cos import follow_up_due, reminders
from domains.cos.in_flight import _event
from domains.cos.store import actions_v2 as v2
from domains.cos.store.writer import StoreWriter
from domains.cos.tool_listener import _actions_done

ROOT = Path(__file__).resolve().parents[2]
NOW = datetime(2026, 11, 17, 0, 28, tzinfo=timezone.utc)      # the dry run: Mon 16 Nov, 18:28 in Chicago
NEXT_WEEK = "2026-11-23"
TITLE = "Discuss French as the language-domain standard"
DETAIL = ("Robert wants the three of us to talk about making French the standard for a new language domain. "
          "Keep it off MC's list until then; this records the discussion and does not start the work. ") * 8


@pytest.fixture
def env(tmp_path):
    writer = StoreWriter(tmp_path / "store", "dev")
    box = tmp_path / "reminders"

    def serve(n, op, args, at=NOW):
        call = v2.BoundCall(environment="dev", scope="owner", call_id=f"run-1:tool-{n}", at=at)
        return v2.serve(writer, call, op, args,
                        remind=lambda row: follow_up_due.sync(row, now=at, root=box))

    def stored():
        path = box / reminders.STORE_FILE
        return json.loads(path.read_text())["reminders"] if path.exists() else []
    return serve, stored, writer, box


def test_the_dry_run_sentence_gives_a_dated_item_one_reminder_and_one_clean_line(env):
    serve, stored, writer, _ = env
    out = serve(1, "open", {"title": TITLE, "kind": "decision", "with": "robert", "due": NEXT_WEEK,
                            "guildhall": True, "detail": DETAIL})
    assert out["status"] == 200, out
    row = out["body"]["row"]
    assert (row["due"], row["guildhall"], row["title"]) == (NEXT_WEEK, True, TITLE)
    assert len(DETAIL) > 200 and [c["text"] for c in row["comments"]] == [DETAIL.strip()]
    assert out["body"]["detail"]["state"] == "kept" and out["body"]["reminder"] == {"state": "set", "on": NEXT_WEEK}
    [one] = stored()
    due = reminders.parse_utc(one["due_utc"]).astimezone(ZoneInfo("America/Chicago"))
    assert (due.date().isoformat(), due.hour, due.minute) == (NEXT_WEEK, 9, 0)
    assert one["text"] == f"Due today: {TITLE}." + follow_up_due.GUILDHALL and "MC" not in one["text"]
    line = _actions_done(out["body"])
    assert line == ("Done. The detail is kept as the item's first comment. "
                    f"A reminder is set for the morning of {NEXT_WEEK}.")
    assert "didn't fit" not in line and "retry" not in line


def test_a_replayed_call_is_one_row_one_comment_one_reminder(env):
    serve, stored, writer, _ = env
    args = {"title": TITLE, "due": NEXT_WEEK, "detail": DETAIL}
    first = serve(1, "open", args)
    again = serve(1, "open", args)
    assert again["status"] == 200 and again["body"]["result"]["replayed"] is True
    assert len(writer.docs("cos.in_flight")) == 1 and len(again["body"]["row"]["comments"]) == 1
    assert len(stored()) == 1 and first["body"]["row"]["item_id"] == again["body"]["row"]["item_id"]


def test_moving_clearing_and_closing_keep_only_the_current_day(env):
    serve, stored, _, _ = env
    row = serve(1, "open", {"title": TITLE, "due": NEXT_WEEK})["body"]["row"]
    moved = serve(2, "update", {"item_id": row["item_id"], "revision": 1, "due": "2026-11-25"})
    assert moved["body"]["reminder"] == {"state": "set", "on": "2026-11-25"}
    assert [r["state"] for r in stored()] == ["withdrawn", "pending"]
    renamed = serve(3, "update", {"item_id": row["item_id"], "revision": 2, "title": "French: the three of us"})
    assert [r["state"] for r in stored()] == ["withdrawn", "withdrawn", "pending"]
    assert stored()[-1]["text"] == "Due today: French: the three of us." and renamed["status"] == 200
    cleared = serve(4, "update", {"item_id": row["item_id"], "revision": 3, "due": None})
    assert cleared["body"]["row"]["due"] is None and cleared["body"]["reminder"] == {"state": "withdrawn"}
    assert all(r["state"] == "withdrawn" for r in stored())
    serve(5, "update", {"item_id": row["item_id"], "revision": 4, "due": NEXT_WEEK})
    closed = serve(6, "close", {"item_id": row["item_id"], "revision": 5, "outcome": "done"})
    assert closed["body"]["reminder"] == {"state": "withdrawn"} and all(r["state"] == "withdrawn" for r in stored())


def test_a_withdrawn_reminder_is_never_delivered(env):
    serve, stored, _, box = env
    row = serve(1, "open", {"title": TITLE, "due": NEXT_WEEK})["body"]["row"]
    serve(2, "close", {"item_id": row["item_id"], "revision": 1, "outcome": "dropped"})
    sent = []
    later = datetime(2026, 11, 23, 16, 0, tzinfo=timezone.utc)
    assert not reminders.has_work(now=later, root=box)
    reminders.deliver_due(lambda text: sent.append(text) or {"ok": True, "message_id": 1}, now=later, root=box)
    assert sent == []


def test_due_today_needs_no_reminder_and_a_past_or_unreal_day_is_refused(env):
    serve, stored, writer, _ = env
    today = serve(1, "open", {"title": TITLE, "due": "2026-11-16"})            # Chicago's day at NOW
    assert today["status"] == 200 and today["body"]["reminder"] == {"state": "due_today"} and stored() == []
    assert _actions_done(today["body"]) == "Done. It is due today, so no reminder was set."
    for bad in ("2026-11-15", "2026-02-30", "next week", 20261123, None):
        out = serve(2, "open", {"title": TITLE, "due": bad})
        assert out["status"] == 422, bad
    assert len(writer.docs("cos.in_flight")) == 1


def test_an_item_without_a_day_touches_no_reminder(env):
    serve, stored, _, box = env
    out = serve(1, "open", {"title": "Draft the deck"})
    assert out["status"] == 200 and "reminder" not in out["body"] and not box.exists()
    assert _actions_done(out["body"]) == "Done."


def test_a_detail_over_the_cap_is_refused_before_anything_is_saved(env):
    serve, _, writer, _ = env
    for bad in ("x" * (v2.DETAIL_MAX + 1), "   ", 7):
        out = serve(1, "open", {"title": TITLE, "detail": bad})
        assert out["status"] == 422
    assert writer.docs("cos.in_flight") == []
    assert serve(1, "update", {"item_id": "IF-x", "revision": 1, "detail": "no"})["body"]["error"] == "unexpected_fields"


def test_a_reminder_that_cannot_be_kept_is_said_and_the_item_stays(env, monkeypatch):
    serve, *_ = env
    monkeypatch.setattr(reminders, "add", lambda *a, **k: (_ for _ in ()).throw(reminders.ReminderRefused("reminder_limit_reached")))
    out = serve(1, "open", {"title": TITLE, "due": NEXT_WEEK})
    assert out["status"] == 200 and out["body"]["reminder"] == {"state": "not_set", "why": "reminder_limit_reached"}
    assert _actions_done(out["body"]).endswith("No reminder could be set; tell Robert.")


def test_the_owner_page_can_date_an_item_too():
    at = NOW.isoformat()
    event, why = _event("open", {"title": "Call the bank", "due": NEXT_WEEK}, "IF-a", "op-00000001", at, "dev")
    assert why == "" and event["due"] == NEXT_WEEK
    event, why = _event("update", {"due": None}, "IF-a", "op-00000002", at, "dev")
    assert why == "" and event["due"] is None
    assert _event("open", {"title": "x", "due": None}, "IF-a", "op-00000003", at, "dev")[1]
    assert _event("open", {"title": "x", "guildhall": "yes"}, "IF-a", "op-00000004", at, "dev")[1]


def test_her_tool_and_instructions_carry_due_detail_and_guildhall():
    plugin = (ROOT / "docker/cos-agent-a/plugins/cos-bound/index.mjs").read_text()
    spec = plugin[plugin.index("export const ACTIONS_SPEC"):plugin.index("export const TASKS_SPEC")]
    for word in ("detail: {type: 'string', minLength: 1, maxLength: 4000}", "due: {anyOf:", "guildhall: {type: 'boolean'}"):
        assert word in spec
    guide = (ROOT / "docker/cos-agent-a/COS_AGENTS.md").read_text()
    section = guide[guide.index("## Follow-ups with a day"):]
    section = section[:section.index("\n## ", 5)]
    assert "`due`" in section and "`detail`" in section and "`guildhall`" in section
    assert "don't\ntell Robert about them" in section
    js = (ROOT / "domains/cos/static/cos-in-flight.js").read_text()
    assert "dueLabel(r)" in js and "data-fl-due" in js
