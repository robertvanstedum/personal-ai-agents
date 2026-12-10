"""#881: production MC was offered minimoi_recall, and every call came back "That tool is not switched on here."

Cause (code): the portal wired recall only when MINIMOI_MC_RECALL=1 *and* the MC tools environment was "dev", a guard
left from the 25 Oct dev candidate (bec81f9d). The same day f0f3717f brought recall to production on purpose
(docker-compose.prod.yml sets MINIMOI_MC_RECALL from MINIMOI_MC_TOOLS, the prod policy admits recall_v1), and the MC
agent's openclaw.json offers the tool on every host, but the guard stayed. So prod and staging offered it and refused it.

These tests hold both halves: offered means callable (the switch alone decides, on every environment, and production's
configuration offers, switches and admits it together), and a refused recall says which switch, and where.
"""
import json
import re
import unittest
from pathlib import Path
from types import SimpleNamespace

from core.mc_tools.service import REFUSED_WORDS, ToolService
from minimoi_portal.guild_ui import mc_tools_wiring

ROOT = Path(__file__).resolve().parents[2]
SERVICES = SimpleNamespace(store=SimpleNamespace(folder="/synthetic", path="synthetic"),
                           floor=SimpleNamespace(floor="guild", _database_url=lambda: "synthetic"))


class OfferedMeansCallable(unittest.TestCase):
    def test_the_switch_alone_decides_whatever_the_environment(self):
        # recall_source_for takes no environment at all; settings() still allows only dev and prod, and staging runs
        # the prod compose, so it is "prod" there. The environment keys below must change nothing.
        for env in ("dev", "prod"):
            source = mc_tools_wiring.recall_source_for({"MINIMOI_MC_RECALL": "1", "MINIMOI_MC_TOOLS_ENV": env},
                                                       SERVICES, "robert")
            self.assertTrue(callable(source), env)
        for off in ({}, {"MINIMOI_MC_RECALL": "0"}, {"MINIMOI_MC_RECALL": "true"}):
            self.assertIsNone(mc_tools_wiring.recall_source_for(off, SERVICES, "robert"), off)

    def test_the_wired_source_is_the_portal_recall_source(self):
        from minimoi_portal.guild_ui.mc_recall import Source
        source = mc_tools_wiring.recall_source_for({"MINIMOI_MC_RECALL": "1"}, SERVICES, "robert")()
        self.assertIsInstance(source, Source)
        self.assertEqual(source.principal, "robert")

    def test_attach_builds_recall_through_the_switch_not_an_environment_test(self):
        text = (ROOT / "minimoi_portal/guild_ui/mc_tools_wiring.py").read_text()
        self.assertIn("recall_source=recall_source_for(environ, services, cfg[\"principal\"])", text)
        self.assertNotRegex(text, r"MINIMOI_MC_RECALL.*environment.\]\s*==")

    def test_production_offers_switches_and_admits_recall_together(self):
        agent = json.loads((ROOT / "docker/mc-agent-container/openclaw.json").read_text())
        offered = agent["plugins"]["entries"]["minimoi-tools"]["config"]["tools"]
        allowed = agent["agents"]["entries"]["mc-chat"]["tools"]["alsoAllow"]
        self.assertIn("minimoi_recall", offered)
        self.assertIn("minimoi_recall", allowed)
        compose = (ROOT / "docker-compose.prod.yml").read_text()
        # Recall follows MC's own tools switch, so wherever MC is offered its tools, recall is wired.
        self.assertIn("MINIMOI_MC_RECALL=${MINIMOI_MC_TOOLS:-0}", compose)
        self.assertRegex(compose, r"MINIMOI_MC_TOOLS_ENV=prod")
        policy = json.loads((ROOT / "services/mc_operations/policy/mc-policy.prod.json").read_text())
        self.assertIn("recall_v1", {rule["handler"] for rule in policy["rules"]})


class RefusalNamesTheCause(unittest.TestCase):
    def service(self, recall_source):
        return ToolService(lambda: None, principal="robert", environment="prod", recall_source=recall_source)

    def recall(self, service, offered):
        caller = SimpleNamespace(offered_tools=offered, tool="minimoi_recall")
        return service._recall({"action": "find", "query": "grok decision"}, caller, None)

    def test_switched_off_names_the_setting_and_where_it_is_set(self):
        r = self.recall(self.service(None), frozenset({"minimoi_recall"}))
        self.assertEqual((r["status"], r["code"]), ("refused", "recall_off"))
        self.assertIn("MINIMOI_MC_RECALL", r["message"])
        self.assertIn("docker-compose.prod.yml", r["message"])
        self.assertNotEqual(r["message"], REFUSED_WORDS["tool_unavailable"])

    def test_not_offered_by_the_runtime_names_the_plugin_list(self):
        for offered in (None, frozenset({"minimoi_describe_house"})):
            r = self.recall(self.service(lambda: None), offered)
            self.assertEqual((r["status"], r["code"]), ("refused", "recall_not_offered"), offered)
            self.assertIn("openclaw.json", r["message"])

    def test_recall_codes_have_words_and_fit_the_refusal_column(self):
        # The precondition for the refusal record keeping them: refusals.record and for_turn keep a code only if it is in
        # REFUSED_WORDS (else tool_refused), and the column's CHECK takes ^[a-z0-9_]{1,64}$. record() itself needs
        # PostgreSQL and is covered by the disposable-database suites, not here.
        for code in ("recall_off", "recall_not_offered"):
            self.assertIn(code, REFUSED_WORDS)
            self.assertRegex(code, re.compile(r"^[a-z0-9_]{1,64}$"))

    def test_an_old_plugin_without_an_offered_list_is_named_as_such(self):
        r = self.recall(self.service(lambda: None), None)
        self.assertIn("too old to send the offered list", r["message"])


class ReadSurvivesABadFile(unittest.TestCase):
    """recall.read over a source whose listing left one file out: the others are still recalled, and it says so."""
    def test_recall_finds_in_the_others_and_names_what_was_left_out(self):
        from core.mc_tools import recall

        class Source:
            skipped = {"recall_file_too_large": 1}
            def begin(self, deadline): pass
            def current(self, cid, request_id): pass
            def conversations(self): return [{"id": "c-bbbbbbbbbbbb"}]
            def snapshot(self, conv, current, request_id, boundary, max_bytes):
                return [{"id": 1, "author_kind": "owner", "who": "robert", "created_at": "2026-12-01",
                         "text": "the PR 872 fix build"}], 1
            def recheck(self): pass

        out = recall.read(Source(), {"action": "find", "query": "872"}, current_conversation="c-aaaaaaaaaaaa",
                          request_id="r")
        self.assertEqual([i["conversation_ref"] for i in out["items"]], ["c-bbbbbbbbbbbb"])
        self.assertEqual(out["skipped_unreadable"], {"recall_file_too_large": 1})
        self.assertFalse(out["complete"])

    def test_every_recall_code_has_its_own_words(self):
        import re as _re
        codes = set()
        for path in ("core/mc_tools/recall.py", "minimoi_portal/guild_ui/mc_recall.py"):
            codes |= set(_re.findall(r"Unavailable\('(recall_[a-z_]+)'\)", (ROOT / path).read_text()))
        self.assertNotIn("recall_unavailable", codes)
        self.assertGreater(len(codes), 10)
        for code in codes:
            self.assertIn(code, REFUSED_WORDS, code)
        self.assertEqual(len({REFUSED_WORDS[c] for c in codes}), len(codes))      # one cause, one sentence

    def test_a_refused_read_carries_its_codes_words(self):
        from core.mc_tools import recall
        from unittest.mock import patch
        service = ToolService(lambda: None, principal="robert", environment="prod", recall_source=lambda: None)
        caller = SimpleNamespace(offered_tools=frozenset({"minimoi_recall"}), tool="minimoi_recall")
        with patch.object(recall, "request", side_effect=recall.Unavailable("recall_floor_mismatch")):
            r = service._recall({"action": "find", "query": "x"}, caller, None)
        self.assertEqual((r["status"], r["code"]), ("refused", "recall_floor_mismatch"))
        self.assertEqual(r["message"], REFUSED_WORDS["recall_floor_mismatch"])


if __name__ == "__main__":
    unittest.main()
