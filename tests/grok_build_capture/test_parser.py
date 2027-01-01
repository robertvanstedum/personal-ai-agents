"""C1 schema parser, document/task mapping, C10 export refusal."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.grok_build_capture.codes import BAD_EXPORT, FORBIDDEN_PAYLOAD, SCHEMA_MISMATCH, SCHEMA_VERSION
from core.grok_build_capture.mapping import map_record_to_turns
from core.grok_build_capture.parser import ParseError, parse_record, parse_records

PROJECT = "00000000-0000-4000-8000-0000000000aa"
CHAT = "00000000-0000-4000-8000-000000000001"


def conversation(**over):
    rec = {
        "schema": SCHEMA_VERSION,
        "record_id": f"grok-build:chat:{CHAT}",
        "revision": 1,
        "supersedes": None,
        "kind": "conversation",
        "chair": "Grok Build",
        "provider": "grok-build",
        "fidelity": "verbatim",
        "capture": {"route": "local_transcript", "captured_at": "2026-01-01T18:10:00Z"},
        "source": {"native_ids": [CHAT], "session_class": "dialogue"},
        "turns": [
            {"turn_id": "t0u", "id_basis": "source", "speaker": "human",
             "speaker_basis": "local_top_level_user_line", "native_role": "user", "top_level": True,
             "text": "Blue or green?"},
            {"turn_id": "t1a", "id_basis": "derived", "speaker": "assistant",
             "speaker_basis": "role:assistant", "text": "Green."},
        ],
        "coverage": {"status": "partial", "missing": ["turns_after_cloud_handover"], "omitted": {"tool_use": 1}},
    }
    rec.update(over)
    return rec


def document():
    return {
        "schema": SCHEMA_VERSION,
        "record_id": f"grok-build:{PROJECT}:doc:store:docs/example.md",
        "revision": 1,
        "supersedes": None,
        "kind": "document",
        "chair": "Grok Build",
        "provider": "grok-build",
        "fidelity": "verbatim",
        "capture": {"route": "store_mirror", "captured_at": "2026-01-01T18:30:00Z"},
        "document": {"path": "docs/example.md", "root": "store",
                     "sha256": "a" * 64, "text": "# Example\n"},
        "coverage": {"status": "partial", "missing": ["authorship_time"], "omitted": {}},
    }


def task():
    return {
        "schema": SCHEMA_VERSION,
        "record_id": f"grok-build:{PROJECT}:task:EX-1",
        "revision": 1,
        "supersedes": None,
        "kind": "task",
        "chair": "Grok Build",
        "provider": "grok-build",
        "fidelity": "verbatim",
        "capture": {"route": "task_snapshot", "captured_at": "2026-01-01T18:30:00Z"},
        "task": {"key": "EX-1", "title": "Label plan", "status": "for-review",
                 "description": "Draft a plan for demo garden labels."},
        "links": [],
        "coverage": {"status": "partial", "missing": ["source_timestamps", "status_history"], "omitted": {}},
    }


def project():
    return {
        "schema": SCHEMA_VERSION,
        "record_id": f"grok-build:project:{PROJECT}",
        "revision": 1,
        "supersedes": None,
        "kind": "project",
        "chair": "Grok Build",
        "provider": "grok-build",
        "fidelity": "verbatim",
        "capture": {"route": "allowlist", "captured_at": "2026-01-01T18:30:00Z"},
        "project": {"id": PROJECT, "name": None},
        "coverage": {"status": "partial", "missing": ["project_name", "cloud_inventory"], "omitted": {}},
    }


def test_c1_well_formed_conversation_document_task_accepted():
    assert parse_record(conversation())["kind"] == "conversation"
    assert parse_record(document())["kind"] == "document"
    assert parse_record(task())["kind"] == "task"
    assert parse_record(project())["kind"] == "project"


def test_c1_wrong_schema_refused_with_fixed_code():
    bad = conversation(schema="minimoi.grok-build-record/0-draft")
    with pytest.raises(ParseError) as err:
        parse_record(bad)
    assert err.value.code == SCHEMA_MISMATCH
    wrapped = {"records": [conversation(schema="other")]}
    with pytest.raises(ParseError) as err:
        parse_records(wrapped)
    assert err.value.code == SCHEMA_MISMATCH


def test_a_record_filed_as_grok_chat_is_refused():
    rec = conversation(chair="Grok", provider="grok")
    with pytest.raises(ParseError) as err:
        parse_record(rec)
    assert err.value.code == BAD_EXPORT


def test_document_and_task_map_to_one_system_turn_each():
    doc_turns = map_record_to_turns(parse_record(document()))
    task_turns = map_record_to_turns(parse_record(task()))
    assert len(doc_turns) == 1 and doc_turns[0]["speaker"] == "system"
    assert doc_turns[0]["speaker_basis"] == "document_record"
    assert "docs/example.md" in doc_turns[0]["text"]
    assert len(task_turns) == 1 and task_turns[0]["speaker"] == "system"
    assert task_turns[0]["speaker_basis"] == "task_record"
    assert "EX-1" in task_turns[0]["text"]
    # Mapping is deterministic.
    assert map_record_to_turns(document())[0]["text"] == doc_turns[0]["text"]


def test_c10_parser_refuses_forbidden_payloads():
    rec = conversation()
    rec["turns"][1]["tool_input"] = "rm -rf /invented"
    with pytest.raises(ParseError) as err:
        parse_record(rec)
    assert err.value.code == FORBIDDEN_PAYLOAD
    rec = conversation()
    rec["turns"][0]["text"] = "token=SECRET-VALUE-9999"
    with pytest.raises(ParseError) as err:
        parse_record(rec)
    assert err.value.code == FORBIDDEN_PAYLOAD
    rec = conversation()
    rec["reasoning"] = "hidden chain"
    with pytest.raises(ParseError) as err:
        parse_record(rec)
    assert err.value.code == FORBIDDEN_PAYLOAD


def test_human_without_named_basis_is_refused():
    rec = conversation()
    rec["turns"][0]["speaker_basis"] = "role:user"
    with pytest.raises(ParseError) as err:
        parse_record(rec)
    assert err.value.code == BAD_EXPORT
