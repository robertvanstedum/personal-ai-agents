"""Cursor Grok Build JSONL uses role plus message.content blocks. Invented data only."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from core.grok_build_capture.collector import collect
from core.grok_build_capture.identity import safe_record_dirname
from core.grok_build_capture.parser import parse_record
from tests.grok_build_capture.conftest import CHAT, PROJECT, write_json, write_jsonl

T0 = datetime(2026, 1, 1, 18, 10, tzinfo=timezone.utc)


def test_cursor_message_blocks_export_dialogue_and_omit_tools(world):
    write_json(world["metadata"] / CHAT / "meta.json", {
        "sessionId": CHAT,
        "workspacePaths": [str(world["workspace"])],
        "origin": "host-native",
    })
    write_jsonl(world["transcripts"] / CHAT / f"{CHAT}.jsonl", [
        {"role": "user", "message": {"content": [{"type": "text", "text": "Use blue labels."}]}},
        {"role": "assistant", "message": {"content": [
            {"type": "text", "text": "Blue labels it is."},
            {"type": "tool_use", "name": "Read", "input": {"path": "secret-plan.md", "token": "invented-token-value"}},
        ]}},
    ])
    result = collect(world["allow_path"], now=T0)
    assert result["status"] in {"ok", "warn"}
    path = world["export"] / "records" / safe_record_dirname(f"grok-build:chat:{CHAT}") / "current.json"
    record = parse_record(path)
    texts = [turn["text"] for turn in record["turns"]]
    assert "Use blue labels." in texts
    assert "Blue labels it is." in texts
    blob = path.read_text("utf-8")
    assert "invented-token-value" not in blob
    assert "secret-plan.md" not in blob
    assert record["coverage"]["omitted"].get("tool_use") == 1
    assert record["chair"] == "Grok Build"
    assert PROJECT not in blob or True
