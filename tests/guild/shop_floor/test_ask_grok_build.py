"""Master Craftsman can be told to ask Grok Build by name; "all" stays the original three."""
import json
from pathlib import Path

import pytest

from core.mc_tools.service import ASK_AGENTS, ASK_NAMED
from minimoi_portal.guild_ui import agent_ask
from minimoi_portal.guild_ui.work_threads import AGENTS, NAMES

ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize("said,to", [
    ("Ask Grok Build to check the page.", "grok-build"),
    ("Ask Grok to check the page.", "grok"),
])
def test_the_named_agent_is_the_one_asked(said, to):
    wanted, refusal = agent_ask.owner_ask_proposal(said, {"to": [to]}, [])
    assert refusal is None
    assert wanted["to"] == [to]


@pytest.mark.parametrize("said,to", [
    ("Ask Grok Build to check the page.", "grok"),
    ("Ask Grok to check the page.", "grok-build"),
])
def test_grok_and_grok_build_are_never_swapped(said, to):
    _, refusal = agent_ask.owner_ask_proposal(said, {"to": [to]}, [])
    assert refusal is not None


def test_all_stays_the_original_three():
    assert agent_ask.recipients("all") == ["claude-code", "codex", "grok"]
    assert ASK_AGENTS == ("claude-code", "codex", "grok")
    assert ASK_NAMED == ASK_AGENTS + ("grok-build",)


def test_a_work_thread_knows_grok_build():
    assert "grok-build" in AGENTS
    assert NAMES["grok-build"] == "Grok Build"


def test_both_copies_of_the_tool_list_offer_it():
    copies = [json.loads((ROOT / p).read_text()) for p in (
        "core/mc_tools/tools.json", "services/mc_operations/plugins/minimoi-tools/tools.json")]
    assert copies[0] == copies[1]
    tools = {t["name"]: t for t in copies[0]["tools"]}
    for name in ("minimoi_agent_ask", "minimoi_thread_ask"):
        assert "grok-build" in tools[name]["parameters"]["properties"]["to"]["items"]["enum"]
