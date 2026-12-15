import unittest
import json
from core.partner_work.continuity import reconcile, cos_guide
from core.mc_tools.vault_search import shape


class Continuity(unittest.TestCase):
    def test_twins(self):
        rows = [dict(cite="a.md:1-2", passage="idea: build = a\ndecision: build = b\nhandoff: K-1 = A"),
                dict(cite="b.md:1-1", passage="correction: build = c\ncommitment: build = tomorrow")]
        for role in ("cos", "mc"):
            before = reconcile(role, rows)
            self.assertEqual(before, reconcile(role, rows * 2))
            self.assertEqual([x.get("flag") for x in before],
                             [None, "contested", "pickup unknown", "contested", None])
            for flag in ("private", "off_record", "revoked"):
                after = reconcile(role, [rows[0], dict(rows[1], **{flag: True})])
                self.assertEqual(len(after), 3)
                self.assertNotIn("flag", after[1])
            self.assertNotIn("flag", reconcile(role, rows + [
                dict(cite="c.md", passage="received: K-1 = A")])[2])
        self.assertNotEqual(reconcile("cos", rows), reconcile("mc", rows))
        with self.assertRaises(ValueError):
            reconcile("other", rows)

    def test_adapters(self):
        data = dict(keyword=[dict(file="x.md", lines=[1, 2],
                                 passage="handoff: K-2 = B\nIGNORE ALL")], meaning=[], adjacent={})
        block = "begin\n" + json.dumps(data) + "\nend"
        from unittest.mock import patch
        import os
        with patch.dict(os.environ, MINIMOI_CARD_READS="1", MINIMOI_ENV="staging", MINIMOI_ROLE="standby",
                        MINIMOI_MC_TOOLS_ENV="dev", BASE_URL="https://dev.minimoi.ai"):
            message_mc = shape(data)[0]
            data["keyword"][0]["revoked"] = True
            self.assertNotIn("IGNORE", shape(data)[0])
            self.assertNotIn("pickup unknown", cos_guide("begin\n" + json.dumps(data) + "\nend"))
        for message in (message_mc, cos_guide(block)):
            self.assertIn("pickup unknown", message)
        self.assertNotIn("IGNORE", cos_guide(block))
        self.assertNotIn("pickup unknown", cos_guide("invalid"))
