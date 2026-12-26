"""T12: MC sealed Planning lookup. Synthetic Harbor only; no live git."""
import json
import unittest
from pathlib import Path
from unittest import mock

from core.mc_tools import availability, policy as P, read_only
from core.mc_tools.catalogue import ArgumentsRefused, validate

ROOT = Path(__file__).resolve().parents[2]


class Contract(unittest.TestCase):
    def test_both_catalogues_are_identical(self):
        self.assertEqual((ROOT / "core/mc_tools/tools.json").read_bytes(),
                         (ROOT / "services/mc_operations/plugins/minimoi-tools/tools.json").read_bytes())

    def test_arguments_need_planning_and_view(self):
        self.assertEqual(validate("minimoi_shared_lookup", {"planning": "harbor-01", "view": "working"})["view"],
                         "working")
        # Issue 977 added find and open, so the schema no longer requires planning and view together: a half-formed
        # call is refused by the handler (host_working.shape), tested in tests/shared_files/test_working_lookup.py.
        for bad in ({"planning": "harbor-01", "view": "live"},
                    {"planning": "harbor-01", "view": "working", "owner": "robert"}):
            with self.assertRaises(ArgumentsRefused, msg=bad):
                validate("minimoi_shared_lookup", bad)

    def test_it_is_a_tier_1_read(self):
        handler = P.HANDLERS["shared_lookup_v1"]
        self.assertEqual((handler.tool, handler.tiers, handler.verify, handler.egress),
                         ("minimoi_shared_lookup", frozenset({1}), None, "none"))
        self.assertIn("minimoi_shared_lookup", read_only.READ_TOOLS)
        raw = (ROOT / "services/mc_operations/policy/mc-policy.example.json").read_bytes()
        doc = json.loads(raw)
        authority = json.dumps({"schema": P.AUTHORITY_SCHEMA, "revision": doc["revision"],
                                "digest": P.digest_of(doc), "approved_by": "robert",
                                "approved_at": "2026-12-23T00:00:00Z", "ref": "T12"}).encode()
        rule = P.compile_policy(raw, authority).rule_for("minimoi_shared_lookup")
        self.assertEqual((rule.tier, rule.egress, rule.capability), (1, "none", "planning.harbor.lookup"))

    def test_mc_s_container_and_the_plugin_offer_it(self):
        offered = json.loads((ROOT / "docker/mc-agent-container/openclaw.json").read_text())
        self.assertEqual(json.dumps(offered).count('"minimoi_shared_lookup"'), 2)
        plugin = json.loads((ROOT / "services/mc_operations/plugins/minimoi-tools/openclaw.plugin.json").read_text())
        self.assertIn("minimoi_shared_lookup", plugin["contracts"]["tools"])
        self.assertEqual(plugin["configSchema"]["properties"]["tools"]["maxItems"],
                         len(plugin["contracts"]["tools"]))

    def test_availability_follows_the_planning_flag(self):
        from core.mc_tools import catalogue
        from core.mc_tools.service import ToolService
        s = ToolService(lambda: None, principal="fixture", environment="dev")
        with mock.patch("core.mc_tools.availability._planning_on", return_value=False):
            snap = availability.snapshot(s, catalogue.TOOLS, catalogue.TOOLS)["minimoi_shared_lookup"]
            self.assertEqual(snap["state"], "disabled")
        with mock.patch("core.mc_tools.availability._planning_on", return_value=True):
            self.assertEqual(
                availability.snapshot(s, catalogue.TOOLS, catalogue.TOOLS)["minimoi_shared_lookup"]["state"],
                "enabled")

    def test_flag_off_refuses_without_lookup(self):
        from core.mc_tools.service import ToolService
        from types import SimpleNamespace
        s = ToolService(lambda: None, principal="fixture", environment="dev")
        caller = SimpleNamespace(session_key="s", agent_id="mc-chat", run_id="r", tool_call_id="c",
                                 instance_id="i", rule=SimpleNamespace(max_operations_per_turn=5))
        with mock.patch("core.shared_files.host_inject.enabled", return_value=False):
            out = s._shared_lookup(validate("minimoi_shared_lookup",
                                            {"planning": "harbor-01", "view": "working"}), caller, None)
        self.assertEqual((out["status"], out["code"]), ("refused", "tool_unavailable"))
