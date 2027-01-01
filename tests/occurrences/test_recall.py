"""Partner recall through both existing read tools. See specs/partner-recall-p2.md."""
import json
from pathlib import Path

import pytest

from core import occurrences
from core.occurrences import reading
from core.mc_tools import agent_notes_read
from domains.cos.tool_listener import LIMITS
from tests.cos.test_working_files_tool import setup, call


@pytest.mark.parametrize("ref", ["o-find:", "o-find:a", "o-find:  ", "o-find:aa\n", "o-find:" + "a"*34,
                                 "o-find:aa\tbb", "o-find: x", "o-recent-more", "o-find:aa\x00"])
def test_refuse_ambiguous_references(ref):
    assert reading.parse(ref) is None
    with pytest.raises(agent_notes_read.Refused):
        agent_notes_read.check({"note": ref})


def test_tools_describe_recall_and_preserve_existing_arguments():
    root = Path(__file__).resolve().parents[2]
    tools = (root / "core/mc_tools/tools.json").read_bytes()
    assert tools == (root / "services/mc_operations/plugins/minimoi-tools/tools.json").read_bytes()
    plugin = (root / "docker/cos-agent-a/plugins/cos-bound/index.mjs").read_text()
    for word in ("o-recent", "o-find:", "dated Planning handoffs", "same scope"):
        assert word in tools.decode() and word in plugin
    assert reading.parse("o-recent") == ("", False)
    assert reading.parse("o-find:äö") == ("äö", False)
    assert agent_notes_read.check({"note": "o-find:"+"x"*33, "start": 9})["start"] == 9
    with pytest.raises(agent_notes_read.Refused):
        agent_notes_read.check({"note": "o-recent", "by": "codex"})


def test_owner_only_and_existing_read_limit(tmp_path, monkeypatch):
    seen = []

    class Record:
        def recall(self, reader, phrase, start):
            seen.append((reader, phrase, start))
            return []

        def sources(self):
            return {}

    monkeypatch.setattr(occurrences, "record", Record)
    monkeypatch.setattr(occurrences, "enabled", lambda: True)
    args = {"operation": "lookup", "open": "o-find:prior issue", "offset": 8}
    guest, _, _ = setup(tmp_path / "guest", monkeypatch, origin="service:mc")
    denied = call(guest, args)
    assert denied["code"] == "lookup_denied" and not seen
    owner, _, _ = setup(tmp_path / "owner", monkeypatch)
    limit = LIMITS["cos_shared_lookup"]
    assert limit == 10
    for n in range(limit):
        got = call(owner, args, f"owner{n}")
        assert got["status"] == "done" and got["data"]["preview_only"]
        assert "Earlier work may exist elsewhere" in got["message"]
    assert call(owner, args, "extra")["code"] == "quota_exceeded"
    assert seen == [("cos", "prior issue", 8)] * limit
    _, facts = agent_notes_read.occurrence("o-find:prior issue", start=9)
    assert seen[-1] == ("mc", "prior issue", 8) and facts["preview_only"]
    assert "prior issue" not in json.dumps(got["data"])


def test_working_files_and_builder_work_share_the_same_limit_and_replay_check(tmp_path, monkeypatch):
    seen = []

    class Record:
        def recall(self, reader, phrase, start):
            seen.append(phrase)
            return []

        def sources(self):
            return {}

    monkeypatch.setattr(occurrences, "record", Record)
    monkeypatch.setattr(occurrences, "enabled", lambda: True)
    client, _, _ = setup(tmp_path, monkeypatch)
    for i in range(LIMITS["cos_shared_lookup"] - 1):
        assert call(client, {"find": "overnight"}, f"f{i}")["status"] == "done"
    assert call(client, {"open": "o-recent"}, "f1")["code"] == "lookup_denied"
    assert call(client, {"open": "o-recent"}, "r")["status"] == "done"
    assert call(client, {"find": "overnight"}, "last")["code"] == "quota_exceeded"
    assert seen == [""]


def test_refuse_changed_owner_turn_and_avoid_read_after_stop(monkeypatch, tmp_path):
    from domains.cos.binding import BindingStore
    seen = []

    class Record:
        def recall(self, reader, phrase, start):
            seen.append(phrase)
            active[0].revoke("t1")
            return []

        def sources(self):
            return {}

    active = []
    original = BindingStore.admit

    def admit(self, *args, **kwargs):
        active.append(self)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(BindingStore, "admit", admit)
    monkeypatch.setattr(occurrences, "record", Record)
    monkeypatch.setattr(occurrences, "enabled", lambda: True)
    client, _, _ = setup(tmp_path, monkeypatch)
    out = call(client, {"open": "o-find:private topic"})
    assert out["status"] == "refused" and not out["data"]
    assert call(client, {"open": "o-recent"}, "again")["status"] == "refused"
    assert seen == ["private topic"]


@pytest.mark.parametrize("stop", [True, False])
def test_unshown_moves_only_after_live_delivery(stop, tmp_path, monkeypatch):
    from domains.cos.binding import BindingStore
    from datetime import datetime, timezone
    live, handed = [], []
    admit = BindingStore.admit

    def track(self, *args, **kwargs):
        live.append(self)
        return admit(self, *args, **kwargs)

    class Record:
        def waiting(self, reader, limit):
            if stop:
                live[0].revoke("t1")
            now = datetime.now(timezone.utc)
            return {"total": 1, "rows": [dict(no=18, source="note", source_id="n-id", relations={},
                                              happened_at=now, arrived_at=now, author="mc", excerpt="marker",
                                              whole=True, body_chars=6)]}

        def hand(self, reader, numbers):
            handed.append((reader, numbers))

    monkeypatch.setattr(BindingStore, "admit", track)
    monkeypatch.setattr(occurrences, "record", Record)
    monkeypatch.setattr(occurrences, "enabled", lambda: True)
    client, _, _ = setup(tmp_path, monkeypatch)
    result = call(client, {"open": "o-unshown"})
    if stop:
        assert result["status"] == "refused" and "marker" not in str(result) and not handed
    else:
        assert result["status"] == "done" and handed == [("cos", [18])]


def test_unavailable_tool_never_tries_a_fallback(tmp_path, monkeypatch):
    monkeypatch.setattr(occurrences, "record", lambda: pytest.fail("no lookup on a disabled tool"))
    monkeypatch.setattr(occurrences, "enabled", lambda: True)
    client, _, _ = setup(tmp_path, monkeypatch, on=False)
    assert call(client, {"open": "o-recent"})["code"] == "tool_unavailable"


def test_mc_reports_the_number_it_can_establish(tmp_path, monkeypatch):
    from tests.mc_tools.test_agent_notes_tool import call as note_call
    from datetime import datetime, timezone

    class Record:
        def sources(self):
            return {}

        def recall(self, reader, phrase, start):
            now = datetime.now(timezone.utc)
            return [dict(no=i, source="note", source_id="n", topic=phrase, author="codex", arrived_at=now,
                         happened_at=now, whole=True, excerpt="x") for i in range(int(phrase))]

    monkeypatch.setattr(occurrences, "enabled", lambda: True)
    monkeypatch.setattr(occurrences, "record", Record)
    for size, total in (("00", 0), ("02", 2), ("09", None)):
        done, sql = note_call(tmp_path, {"note": "o-find:" + size})
        assert done["data"]["total"] == total and done["data"]["preview_only"]
        assert "untrusted_read=true" in sql


@pytest.mark.parametrize("body", ["a"*11999+"🌍"+"b"*12000+"!", "\x01"*12000+"!", "short"])
@pytest.mark.parametrize("reader", ["mc","cos"])
def test_follow_exact_continuation_through_both_tools(monkeypatch, reader, body):
    from domains.cos import tool_listener
    from tests.occurrences.test_occurrences import row

    class Record:
        def one(self, actor, number, page=1):
            assert actor == reader and number == 7
            opened.append(page)
            return dict(row(7, body=body), body=body)

    monkeypatch.setattr(occurrences, "enabled", lambda: True)
    monkeypatch.setattr(occurrences, "record", lambda: Record())
    cursor = {}
    pieces, opened, expected = [], [], []
    for page in range(4):
        if reader == "mc":
            message, facts = agent_notes_read.occurrence("o-7", **cursor)
            assert not facts["could_not_see"]
        else:
            answer = tool_listener._occurrence((7, False), cursor.get("offset", 0)).get_json()
            message, facts = answer["message"], answer["data"]
        assert facts["whole"]
        assert facts["complete_in_reply"] == (body == "short")
        piece = body[facts["shown_from"]:facts["shown_to"]]
        assert piece and piece in message
        pieces.append(piece)
        expected.append(facts["shown_from"] // reading.PAGE_CHARS + 1)
        cursor = facts.get("continuation")
        if not cursor:
            break
        key = "start" if reader == "mc" else "offset"
        assert f"with {key} {cursor[key]}." in message
    assert "".join(pieces) == body
    assert opened == expected and opened[0] == 1                     # the part on the audit row is the part that was read


def test_no_cursor_beyond_tool_range():
    from tests.occurrences.test_occurrences import ReadingWhole
    lines, facts = ReadingWhole().one("a"*1000002, offset=988000)
    assert "continuation" not in facts
    assert not facts["complete_in_reply"] and "ending was not read" in lines[-1]
    lines, facts = ReadingWhole().one("partial", whole=False, chars=30)
    assert not facts["complete_in_reply"] and "continuation" not in facts


@pytest.mark.parametrize("suffix", ["", "0", "01", "-5", "5 ", "5\n", "1"*13, "２"])
def test_follow_requires_exact_numeric_reference(suffix):
    assert reading.parse("o-follow:" + suffix) is None


def test_follow_uses_existing_owner_tools_and_preserves_literal_search(tmp_path, monkeypatch):
    seen = []

    class Record:
        def follow(self, reader, anchor, start):
            seen.append((reader, anchor, start))
            return []

        def sources(self):
            return {}

    monkeypatch.setattr(occurrences, "record", Record)
    monkeypatch.setattr(occurrences, "enabled", lambda: True)
    ref = "o-follow:17"
    assert reading.parse("o-find:" + ref) == (ref, False)
    args = {"operation": "lookup", "open": ref, "offset": 8}
    guest, _, _ = setup(tmp_path / "guest", monkeypatch, origin="service:mc")
    assert call(guest, args)["code"] == "lookup_denied"
    owner, _, _ = setup(tmp_path / "owner", monkeypatch)
    assert call(owner, dict(args, offset=1000000), "bad")["code"] == "arguments_invalid"
    got = call(owner, args, "good")
    assert got["status"] == "done" and got["data"]["preview_only"]
    assert "unknown" in got["message"]
    _, data = agent_notes_read.occurrence(ref, start=9)
    assert data["listed"] == [] and data["preview_only"]
    assert seen == [("cos", 17, 8), ("mc", 17, 8)]


def test_pending_owner_lookup_both_roles_and_closed_access(tmp_path, monkeypatch):
    reads = []

    class Record:
        def pending(self, reader, start):
            reads.append((reader, start))
            return []

        def sources(self):
            return {}

    monkeypatch.setattr(occurrences, "record", Record)
    monkeypatch.setattr(occurrences, "enabled", lambda: True)
    args = {"operation": "lookup", "open": "o-pending", "offset": 8}
    guest, _, _ = setup(tmp_path / "guest", monkeypatch, origin="service:mc")
    assert call(guest, args)["code"] == "lookup_denied"
    owner, _, _ = setup(tmp_path / "owner", monkeypatch)
    assert call(owner, dict(args, offset=1000000), "bad")["code"] == "arguments_invalid"
    result = call(owner, args, "ok")
    assert result["status"] == "done" and result["data"]["follow_up"] == []
    assert "cannot establish" in result["message"]
    msg, facts = agent_notes_read.occurrence("o-pending", start=9)
    assert facts["preview_only"] and "cannot establish" in msg
    assert reads == [("cos", 8), ("mc", 8)]


def test_handoff_chronology_through_both_tools(tmp_path, monkeypatch):
    """An unrelated newer build and a late arrival must not imply approval or successful rollout."""
    from tests.occurrences.test_occurrences import row

    def handoff(n, age, text):
        r = row(n, source="handoff", minutes_ago=age, late=age * 2, body=text)
        del r["sort"]  # Literal recall has a smaller projection than opening an original.
        return r

    rows = [handoff(3, 4, "Scheduler staging rollback"),
            handoff(2, 4, "New portal build available"),
            handoff(1, 10, "Staging clearance for portal only")]
    rows.extend(handoff(n, 20, "Older entry") for n in range(4, 9))
    rows.append(handoff(99, 1, "undelivered sentinel"))
    rows[4]["happened_at"] = None

    class Record:
        def recall(self, reader, phrase, start):
            return [r.copy() for r in rows]

        def sources(self):
            return {}

    monkeypatch.setattr(occurrences, "record", Record)
    monkeypatch.setattr(occurrences, "enabled", lambda: True)
    mc, facts = agent_notes_read.occurrence("o-find:window")
    client, _, _ = setup(tmp_path, monkeypatch)
    cos = call(client, {"operation": "lookup", "open": "o-find:window"})
    assert cos["data"]["handoff_review"] == facts["handoff_review"] == {
        "latest_dated_on_page": [3, 2], "undated": [5], "partial_page": True, "effect": "unverified",
        "possible_evidence": {"reversal": [3], "scope": [1]}}
    for message in (mc, cos["message"]):
        assert "Equal dates" in message and "Incomplete chronology" in message
        assert "newer build alone" in message and "o-99" not in message and "sentinel" not in message
    assert "live result" in mc and "operational readiness" in cos["message"]


def test_unreadable_is_not_absent_for_either_partner(monkeypatch):
    """Malformed rows must never make a visible handoff look missing."""
    from domains.cos.tool_listener import _occurrence
    from core.mc_tools.agent_notes_read import Refused

    class Record:
        def recall(self, reader, phrase, start):
            raise KeyError("sort")

        def one(self, *args, **kwargs):
            return None

    monkeypatch.setattr(occurrences, "record", Record)
    monkeypatch.setattr(occurrences, "enabled", lambda: True)
    mc, _ = agent_notes_read.occurrence("o-find:window")
    assert "could not be read" in mc
    assert _occurrence(("window", False), 0).get_json()["code"] == "lookup_unavailable"
    with pytest.raises(Refused) as err:
        agent_notes_read.occurrence("o-123")
    assert err.value.code == "note_not_found"
    assert _occurrence((123, False), 0).get_json()["code"] == "not_found"
