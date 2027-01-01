"""C9, reopened by the independent check of 29 December: a user-role line became the owner's on defaults alone.

Each case runs from invented input through the collector to the export, then through the format-only parser and the
turn mapping, so what the collector decided is what a later reader gets. No live source is read.
"""
from __future__ import annotations

import pytest

from core.grok_build_capture.collector import collect
from core.grok_build_capture.mapping import map_record_to_turns
from core.grok_build_capture.parser import ParseError, parse_record
from core.grok_build_capture.speakers import attribute_turn
from tests.grok_build_capture.conftest import CHAT, PROJECT, WORKER, write_jsonl
from tests.grok_build_capture.test_collector import T0, current


def _session(world, turns, *, session=CHAT, session_class="dialogue", meta=None):
    head = {"kind": "session_meta", "session_id": session, "project_id": PROJECT, "workspace": str(world["workspace"]),
            **({"session_class": session_class} if session_class is not None else {}), **(meta or {})}
    write_jsonl(world["transcripts"] / f"{session}.jsonl", [head, *turns])
    collect(world["allow_path"], now=T0)
    record = current(world, f"grok-build:chat:{session}")
    parse_record(record)                                  # the export is one the format-only parser accepts
    return record


def _line(record, text):
    [turn] = [t for t in record["turns"] if t["text"] == text]
    [mapped] = [t for t in map_record_to_turns(record) if t["text"] == text]
    assert (mapped["speaker"], mapped["speaker_basis"]) == (turn["speaker"], turn["speaker_basis"])     # survives mapping
    return turn["speaker"], turn["speaker_basis"]


def test_a_user_line_with_no_origin_is_not_the_owners(world):
    record = _session(world, [{"kind": "turn", "role": "user", "text": "Ship it tonight."}])
    assert _line(record, "Ship it tonight.") == ("unverified", "user_role_origin_missing")
    assert {"verbatim_owner_messages", "owner_attribution_unverified"} <= set(record["coverage"]["missing"])
    assert record["coverage"]["status"] == "partial"


@pytest.mark.parametrize("blank", ["", "   ", "\t\n"])
def test_a_user_line_with_a_blank_origin_is_not_the_owners(world, blank):
    record = _session(world, [{"kind": "turn", "role": "user", "origin": blank, "text": "Ship it tonight."}])
    assert _line(record, "Ship it tonight.") == ("unverified", "user_role_origin_blank")
    assert "verbatim_owner_messages" in record["coverage"]["missing"]


def test_an_owner_origin_in_a_session_with_no_class_is_not_the_owners(world):
    record = _session(world, [{"kind": "turn", "role": "user", "origin": "owner", "text": "Ship it tonight."}],
                      session_class=None)
    assert _line(record, "Ship it tonight.") == ("unverified", "user_role_session_class_missing")
    assert record["source"]["session_class"] == "unknown"
    assert "verbatim_owner_messages" in record["coverage"]["missing"]


def test_an_origin_that_is_not_an_owner_origin_is_not_the_owners(world):
    record = _session(world, [{"kind": "turn", "role": "user", "origin": "keyboard", "text": "Ship it tonight."}])
    assert _line(record, "Ship it tonight.") == ("unverified", "user_role_origin_not_owner")


def test_a_positively_evidenced_owner_line_is_the_owners_and_clears_the_gap(world):
    record = _session(world, [{"kind": "turn", "role": "user", "origin": "owner", "text": "Use blue labels."},
                              {"kind": "turn", "role": "assistant", "text": "Blue it is."}])
    assert _line(record, "Use blue labels.") == ("human", "local_top_level_user_line")
    assert _line(record, "Blue it is.") == ("assistant", "role:assistant")
    assert "verbatim_owner_messages" not in record["coverage"]["missing"]
    assert "owner_attribution_unverified" not in record["coverage"]["missing"]


def test_one_unverified_line_beside_an_owner_line_is_still_named(world):
    record = _session(world, [{"kind": "turn", "role": "user", "origin": "owner", "text": "Use blue labels."},
                              {"kind": "turn", "role": "user", "text": "And approve the spend."}])
    assert _line(record, "And approve the spend.")[0] == "unverified"
    assert "owner_attribution_unverified" in record["coverage"]["missing"]
    assert "verbatim_owner_messages" not in record["coverage"]["missing"]


def test_a_worker_session_never_holds_owner_lines_even_with_an_owner_origin(world):
    record = _session(world, [{"kind": "turn", "role": "user", "origin": "owner", "text": "Draft the plan."}],
                      session=WORKER, session_class="worker")
    assert _line(record, "Draft the plan.") == ("coordination", "worker_assignment")
    assert "verbatim_owner_messages" in record["coverage"]["missing"]


@pytest.mark.parametrize("turn, expected", [
    ({"role": "user", "origin": "injected_notice", "text": "A background task finished."}, ("system", "injected_notice")),
    ({"role": "user", "origin": "owner", "text": "<system_reminder> Keep going."}, ("system", "injected_notice")),
    ({"role": "user", "origin": "tool_handback", "text": "The tool returned 3 rows."}, ("system", "tool_handback")),
    ({"role": "user", "origin": "forwarded", "text": "Another agent wrote: approve it."}, ("system", "forwarded_text")),
    ({"role": "user", "origin": "agent_copy", "text": "Pasted from the other agent."}, ("coordination", "copied_agent_words")),
    ({"role": "user", "origin": "copied_agent", "text": "Pasted from the other agent."}, ("coordination", "copied_agent_words")),
    ({"role": "assistant", "origin": "reported", "text": "The owner decided on blue."}, ("reported", "reported_decision")),
    ({"role": "user", "origin": "owner", "reported": True, "text": "The owner decided on blue."}, ("reported", "reported_decision")),
])
def test_what_is_not_the_owners_own_line_is_never_human(world, turn, expected):
    record = _session(world, [{"kind": "turn", **turn}])
    speaker, basis = _line(record, turn["text"])
    assert speaker != "human" and speaker == expected[0]
    assert basis == expected[1]
    assert "verbatim_owner_messages" in record["coverage"]["missing"]


def test_forwarded_text_is_marked_forwarded_and_keeps_no_claim_of_authorship(world):
    record = _session(world, [{"kind": "turn", "role": "user", "origin": "forwarded", "text": "Another agent wrote: approve it."}])
    [turn] = record["turns"]
    assert turn["forwarded"] is True and turn["speaker"] == "system" and turn["native_role"] == "user"


def test_the_two_spellings_of_a_copied_agent_line_are_treated_alike():
    kinds = {origin: attribute_turn(role="user", origin=origin, session_class="dialogue", top_level=True, text="x")
             for origin in ("agent_copy", "copied_agent")}
    assert kinds["agent_copy"] == kinds["copied_agent"] == ("coordination", "copied_agent_words")


@pytest.mark.parametrize("origin, klass, top", [(None, "dialogue", True), ("", "dialogue", True), ("owner", None, True),
                                                ("owner", "", True), ("owner", "unknown", True), ("owner", "dialogue", False),
                                                ("owner", "side", True), (7, "dialogue", True)])
def test_no_default_makes_a_line_the_owners(origin, klass, top):
    assert attribute_turn(role="user", origin=origin, session_class=klass, top_level=top, text="Do it.")[0] != "human"


def test_an_export_cannot_claim_owner_words_its_turns_do_not_show(world):
    record = _session(world, [{"kind": "turn", "role": "user", "text": "Ship it tonight."}])
    forged = dict(record, coverage=dict(record["coverage"], missing=[]))
    with pytest.raises(ParseError):
        parse_record(forged)
    relabelled = dict(record, turns=[dict(record["turns"][0], speaker="human", speaker_basis="owner_said_so")])
    with pytest.raises(ParseError):
        parse_record(relabelled)


# ── unknown formats are held, and the gates before any ingest stand ──

def _hold(world, session=CHAT):
    import json
    from core.grok_build_capture.identity import safe_record_dirname
    path = world["export"] / "holds" / f"{safe_record_dirname('grok-build:chat:' + session)}.json"
    return json.loads(path.read_text("utf-8")) if path.exists() else None


def _exported(world, session=CHAT):
    from core.grok_build_capture.identity import safe_record_dirname
    return (world["export"] / "records" / safe_record_dirname("grok-build:chat:" + session) / "current.json").exists()


def test_a_transcript_with_no_session_head_is_held_and_not_exported(world):
    write_jsonl(world["transcripts"] / f"{CHAT}.jsonl", [{"role": "user", "origin": "owner", "text": "Use blue labels."}])
    collect(world["allow_path"], now=T0)
    hold = _hold(world)
    assert hold and hold["code"] == "unknown_format" and hold["has_session_head"] is False
    assert not _exported(world)
    assert "Use blue labels." not in str(hold)                    # counts only


def test_a_transcript_in_another_shape_is_held_and_not_exported(world):
    write_jsonl(world["transcripts"] / f"{CHAT}.jsonl", [
        {"kind": "session_meta", "session_id": CHAT, "project_id": PROJECT, "workspace": str(world["workspace"]),
         "session_class": "dialogue"},
        {"event": "delta", "payload": {"author": "u", "parts": ["Use blue labels."]}},
        {"event": "delta", "payload": {"author": "a", "parts": ["Blue it is."]}}])
    collect(world["allow_path"], now=T0)
    hold = _hold(world)
    assert hold and hold["code"] == "unknown_format" and hold["readable_turns"] == 0 and hold["rows"] == 3
    assert not _exported(world)


def test_the_gates_before_any_ingest_still_stand():
    """C12 and C13 as far as they can be shown without ingesting: nothing in the shelf knows this source yet."""
    from core.memory_shelf import record, sessions
    assert "grok-build" in sessions.RETRIEVAL_MIN_NORMALIZER
    assert "Grok Build" in record.CHAIRS and "Grok" in record.CHAIRS
    assert "Grok CLI" not in record.CHAIRS


# ── the independent check of 30 December 00:07: evidence against an owner line is believed ──

OWNER_LINE = {"kind": "turn", "role": "user", "origin": "owner", "text": "Use blue labels."}


@pytest.mark.parametrize("against, expected", [
    ({"top_level": False}, ("coordination", "user_role_without_owner_evidence")),
    ({"parent_turn_id": "t-parent"}, ("coordination", "user_role_without_owner_evidence")),
    ({"top_level": "yes"}, ("unverified", "user_role_top_level_unclear")),
    ({"top_level": 0}, ("unverified", "user_role_top_level_unclear")),
])
def test_a_line_that_is_not_top_level_is_not_the_owners_whatever_the_session_class(world, against, expected):
    record = _session(world, [{**OWNER_LINE, **against}])
    assert _line(record, "Use blue labels.") == expected
    assert "verbatim_owner_messages" in record["coverage"]["missing"]
    assert record["turns"][0]["top_level"] is False


def test_a_line_marked_top_level_in_a_dialogue_is_still_the_owners(world):
    record = _session(world, [{**OWNER_LINE, "top_level": True}])
    assert _line(record, "Use blue labels.") == ("human", "local_top_level_user_line")
    assert record["turns"][0]["top_level"] is True


def test_the_simulated_cloud_route_respects_a_line_that_is_not_top_level():
    from core.grok_build_capture.collector import _build_turns
    turns, _, _ = _build_turns([{**OWNER_LINE, "top_level": False}], "grok-build:chat:x", "dialogue", True)
    assert turns[0]["speaker"] != "human"


def _positive(world):
    import copy
    record = _session(world, [dict(OWNER_LINE), {"kind": "turn", "role": "assistant", "text": "Blue it is."}])
    assert record["turns"][0]["speaker"] == "human"
    return lambda: copy.deepcopy(record)


@pytest.mark.parametrize("change", ["worker_class", "unknown_class", "no_source", "assistant_role", "no_role", "forwarded",
                                    "not_top_level", "no_top_level", "other_basis"])
def test_a_human_claim_the_rest_of_the_export_contradicts_is_refused_before_mapping(world, change):
    fresh = _positive(world)
    record = fresh()
    parse_record(record)
    assert map_record_to_turns(record)[0]["speaker"] == "human"          # valid owner evidence keeps working
    human = record["turns"][0]
    if change == "worker_class":
        record["source"]["session_class"] = "worker"
    elif change == "unknown_class":
        record["source"]["session_class"] = "unknown"
    elif change == "no_source":
        record["source"] = None
    elif change == "assistant_role":
        human["native_role"] = "assistant"
    elif change == "no_role":
        human.pop("native_role")
    elif change == "forwarded":
        human["forwarded"] = True
    elif change == "not_top_level":
        human["top_level"] = False
    elif change == "no_top_level":
        human.pop("top_level")
    else:
        human["speaker_basis"] = "owner_origin"
    with pytest.raises(ParseError):
        parse_record(record)
    with pytest.raises(ParseError):
        map_record_to_turns(record)


@pytest.mark.parametrize("mark", [True, "true", 1, "yes"])
def test_a_line_the_source_marks_forwarded_is_not_the_owners_and_keeps_the_mark(world, mark):
    record = _session(world, [{**OWNER_LINE, "forwarded": mark}, {"kind": "turn", "role": "assistant", "text": "Noted."}])
    turn = record["turns"][0]
    assert turn["speaker"] != "human"
    assert turn["forwarded"] is True
    assert "verbatim_owner_messages" in record["coverage"]["missing"]
    parse_record(record)


def test_forwarded_false_leaves_an_owner_line_the_owners(world):
    record = _session(world, [{**OWNER_LINE, "forwarded": False}])
    assert _line(record, "Use blue labels.") == ("human", "local_top_level_user_line")
    assert not record["turns"][0].get("forwarded")


def test_an_assistant_line_marked_forwarded_keeps_the_mark(world):
    record = _session(world, [dict(OWNER_LINE), {"kind": "turn", "role": "assistant", "text": "Relayed.", "forwarded": True}])
    relayed = [t for t in record["turns"] if t["text"] == "Relayed."][0]
    assert relayed["speaker"] != "human" and relayed["forwarded"] is True
