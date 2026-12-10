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
            def search(self, words, current, request_id, boundary, offset, limit, anchor=None):
                return [{"id": 1, "author_kind": "owner", "who": "robert", "created_at": "2026-12-01", "cursor": 1,
                         "text": "the PR 872 fix build", "conversation_ref": "c-bbbbbbbbbbbb"}], 1, 2, True, 0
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


class SearchesEveryConversation(unittest.TestCase):
    """Staging release 9 (9 Dec): recall ran but found nothing for "the PR 872 fix build", held earlier that day: it read
    100 conversations per call in reference order, and the target was 616th of 795 (staging probe). The owner decided
    recall searches every eligible conversation at once, without listing them. The SQL is in test_recall_postgres."""
    CURRENT = "c-ffffffffffff"

    def source(self, convs, notes):
        class Source:
            skipped = {}
            searched = None
            def begin(self, deadline): pass
            def current(self, cid, request_id): pass
            def search(self, words, current, request_id, boundary, offset, limit, anchor=None):
                Source.searched = (Source.searched or 0) + 1
                rows = [{"id": i, "author_kind": "owner", "who": "robert", "created_at": c.get("created_at", ""),
                         "text": t, "conversation_ref": c["id"]}
                        for c in convs for i, t in enumerate(notes.get(c["id"], []), 1)
                        if all(w in t.lower() for w in words)]
                rows.sort(key=lambda r: (r["conversation_ref"] == current, r["created_at"], r["id"]), reverse=True)
                page = rows[offset:offset + limit]
                return ([dict(r, cursor=offset + k + 1) for k, r in enumerate(page)], 9, offset + len(page),
                        offset + len(page) >= len(rows), 0)
            def recheck(self): pass
        return Source()

    def read(self, source, args):
        from core.mc_tools import recall
        return recall.read(source, args, current_conversation=self.CURRENT, request_id="r")

    def test_query_words_are_matched_in_any_order_without_filler(self):
        from core.mc_tools import recall
        self.assertEqual(recall.terms("Find our earlier conversation about the PR 872 fix build"),
                         ["pr", "872", "fix", "build"])
        convs = [{"id": "c-000000000001", "created_at": "2026-12-01"}]
        notes = {"c-000000000001": ["We should BUILD the fix for PR #872 tonight.", "PR 872 is merged.", "fix build only"]}
        out = self.read(self.source(convs, notes), {"action": "find", "query": "PR 872 fix build"})
        self.assertEqual([i["text"] for i in out["items"]], ["We should BUILD the fix for PR #872 tonight."])
        self.assertEqual(out["match"]["words"], ["pr", "872", "fix", "build"])
        self.assertTrue(out["complete"])
        self.assertFalse(out["hits_more"])

    def test_the_oldest_of_hundreds_is_found_in_one_call(self):
        convs = [{"id": f"c-{i:012x}", "created_at": f"2026-11-{1 + i % 28:02d}T00:00:00Z"} for i in range(400)]
        convs.append({"id": "c-bfdd92bf8ed4", "created_at": "2025-01-01T00:00:00Z"})      # oldest, and late by reference
        source = self.source(convs, {"c-bfdd92bf8ed4": ["the PR 872 fix build ran"]})
        out = self.read(source, {"action": "find", "query": "872"})
        self.assertEqual([i["conversation_ref"] for i in out["items"]], ["c-bfdd92bf8ed4"])
        self.assertEqual(source.searched, 1)                                    # one search, no conversation cap
        self.assertTrue(out["complete"])
        self.assertNotIn("scan_limit", out["partial_because"])

    def test_more_hits_than_the_limit_continue_and_say_why(self):
        convs = [{"id": "c-000000000001"}]
        notes = {"c-000000000001": [f"needle {i}" for i in range(9)]}
        out = self.read(self.source(convs, notes), {"action": "find", "query": "needle"})
        self.assertEqual(len(out["items"]), 5)
        self.assertEqual(out["partial_because"], ["item_limit"])
        self.assertTrue(out["hits_more"])
        rest = self.read(self.source(convs, notes), {"action": "find", "query": "needle",
                                                    "continuation": out["continuation"]})
        self.assertEqual(len(rest["items"]), 4)
        self.assertTrue(rest["complete"])
        self.assertFalse({i["id"] for i in out["items"]} & {i["id"] for i in rest["items"]})


if __name__ == "__main__":
    unittest.main()
