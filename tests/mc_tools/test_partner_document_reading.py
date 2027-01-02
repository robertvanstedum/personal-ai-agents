"""Protect the reading guidance on both partner routes. See specs/partner-document-reading-p2.md.

A successful read can still lose the middle when several results reach the model together.
These checks establish availability of the advice, never that a partner followed it.
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _check(words):
    for phrase in ("key document by itself", "lose the middle", "recover the missing passage",
                   "within the call limit", "say what remains unchecked"):
        assert phrase in words


def test_mc_both_installed_catalogues_offer_recovery_on_each_read_route():
    for file in ("core/mc_tools/tools.json", "services/mc_operations/plugins/minimoi-tools/tools.json"):
        tools = {tool["name"]: tool["description"] for tool in json.loads((ROOT / file).read_text())["tools"]}
        for name in ("minimoi_shared_lookup", "minimoi_planning_read"):
            _check(tools[name])
        assert "Never combine find and open" in tools["minimoi_shared_lookup"]
        for name in ("minimoi_host_read", "minimoi_host_list"):
            assert "next_offset as offset" in tools[name]
            assert "sha256 from the first page" in tools[name]
        assert "if minimoi_shared_lookup is among your tools" in tools["minimoi_planning_read"]


def test_cos_each_read_route_offers_recovery_and_keeps_the_lookup_limit():
    plugin = (ROOT / "docker/cos-agent-a/plugins/cos-bound/index.mjs").read_text()
    for name in ("cos_shared_lookup", "cos_tasks"):
        words = plugin.split("name: '" + name + "'", 1)[1].split("description: ", 1)[1].splitlines()[0]
        if name == "cos_tasks":
            words = words.split("planning_read:", 1)[1].split("planning_create:", 1)[0]
        else:
            from domains.cos.tool_listener import LIMITS
            assert f"At most {LIMITS['cos_shared_lookup']} lookups per message" in words
            assert "Never combine find and open" in words
        _check(words)
