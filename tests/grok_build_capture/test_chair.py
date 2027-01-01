"""Chair Grok Build and provider grok-build. Capture stays closed until a source is configured and approved."""
from __future__ import annotations

import json

from core.memory_index import policy
from core.memory_shelf import cli as shelf_cli
from core.memory_shelf import config as shelf_config
from core.memory_shelf import grok_build, record, report, sessions, watchers
from core.memory_shelf.inbox import GROK_BACKEND
from tests.grok_build_capture.conftest import CHAT, PROJECT
from tests.grok_build_capture.test_collector import T0, current
from tests.grok_build_capture.test_parser import conversation, document, project, task
from core.grok_build_capture.collector import collect
from tests.grok_build_capture.conftest import local_dialogue


def test_the_chair_decision_is_registered_and_grok_chat_is_unchanged():
    assert "Grok Build" in record.CHAIRS
    assert "Grok" in record.CHAIRS
    assert "Grok CLI" not in record.CHAIRS
    assert sessions.NORMALIZER_VERSION["grok-build"] == grok_build.NORMALIZER == 1
    assert sessions.RETRIEVAL_MIN_NORMALIZER["grok-build"] == policy.MIN_NORMALIZER["grok-build"] == 1
    assert sessions.RETRIEVAL_MIN_NORMALIZER["grok"] == 1
    assert "grok-build" in shelf_config.SOURCE_KINDS
    assert grok_build.KIND in watchers.PARSERS
    assert watchers.KIND_PROVIDER[grok_build.KIND] == "grok-build"
    assert report.LABELS["grok"] == "Grok export"
    assert report.LABELS["grok-build"] == "Grok Build"
    assert "grok-build" in shelf_cli.LIST_SOURCES
    assert GROK_BACKEND == "prod-grok-backend.json"


def test_the_shelf_parser_keeps_the_grok_build_chair_on_invented_exports():
    for fixture in (conversation(), document(), task(), project()):
        parsed = grok_build.parse([json.dumps(fixture).encode()])
        assert parsed.chair == "Grok Build"
        assert parsed.provider == "grok-build"
        assert parsed.turns


def test_collect_writes_chair_on_conversation_project_and_task(world):
    local_dialogue(world)
    collect(world["allow_path"], now=T0)
    chat = current(world, f"grok-build:chat:{CHAT}")
    proj = current(world, f"grok-build:project:{PROJECT}")
    assert chat["chair"] == proj["chair"] == "Grok Build"
    assert chat["provider"] == proj["provider"] == "grok-build"
    parsed = grok_build.parse([json.dumps(chat).encode()])
    assert parsed.chair == "Grok Build" and parsed.source_id == chat["record_id"]
