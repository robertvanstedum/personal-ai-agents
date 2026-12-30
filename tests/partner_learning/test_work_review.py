"""Mechanical checks for private work reviews. See specs/partner-work-review-p2.md."""
from copy import deepcopy
import unittest

from scripts.partner_learning import periods, work_review
from scripts.partner_learning.history import encode

EARLY = "2026-12-29T23:00:00Z"
LATE = "2026-12-30T01:00:00Z"
OK = dict(access_current=True, evaluation_allowed=True)
BASE = dict(OK, installation="opaque-site", environment="staging", decision_id="d")


def entry(key, stage, **fields):
    row = dict(BASE, id=key, source=key, revision="1", claim=key, value="private-words",
               kind="original", visible_to=["MC","CoS"], available_at={"MC": EARLY, "CoS": EARLY},
               recorded_at=EARLY, origin="origin", origin_verified=True, stage=stage)
    row.update(fields)
    return row


def review(*rows, role="MC", **fields):
    data = dict(BASE, schema="work-review/1", scope="task", decision_time=EARLY, review_time=LATE, events=list(rows))
    data.update(fields)
    result, report = work_review.review(encode(data), role)
    if "private-words" in report or result["retry_authorised"] or result["authority"] != "none":
        raise AssertionError("unsafe report")
    return result


class Review(unittest.TestCase):
    def test_responsibility(self):
        a = entry("a", "choice", scope="decision", accepted=True, owner="MC", review_at=LATE)
        self.assertTrue(review(a)["responsibility"]["review_due"])
        for change in (dict(kind="forward"), dict(accepted=False), dict(access_current=False),
                       dict(private=True), dict(installation="other"), dict(origin_verified=False)):
            self.assertEqual(review(dict(a, **change))["responsibility"]["state"], "unknown")
        self.assertEqual(review(a, dict(a, id="b", source="b", owner="CoS"))["responsibility"]["state"], "unclear")

    def test_reader_bound_acknowledgement(self):
        a = entry("a","alternative")
        f = entry("f","fact", available_at={"MC":LATE,"CoS":LATE}, material_change=True, reopens=["a","missing"])
        result = review(a, f)
        self.assertEqual(result["alternatives"], {"f":["a"]})
        key, = result["outstanding"]
        ack = entry("b","read",scope="read",reader="MC",change_key=key,recorded_at=LATE,
                    available_at={"MC":LATE,"CoS":LATE})
        self.assertFalse(review(a,f,ack)["outstanding"])
        self.assertTrue(review(a,f,ack,role="CoS")["outstanding"])
        self.assertTrue(review(a,f,dict(ack,recorded_at=EARLY))["outstanding"])
        self.assertFalse(review(a,dict(f,kind="summary"))["alternatives"])
        self.assertFalse(review(dict(a,revoked=True),f)["alternatives"])
        self.assertNotIn("private-words",str(review(dict(a,revoked=True))))

    def test_scoped_guidance(self):
        base = entry("base","guidance",applies_to="*",effective=EARLY)
        local = entry("local","guidance",applies_to="task",exception=True,effective=EARLY)
        self.assertEqual(review(base,local)["guidance"]["references"], ["local"])
        for changes in (dict(expires=LATE),dict(applies_to="else"),dict(withdrawn=True)):
            self.assertEqual(review(base,dict(local,**changes))["guidance"]["references"], ["base"])
        self.assertEqual(review(local,dict(local,id="other",source="other",value="different"))["guidance"]["state"], "conflict")

    def test_observed_effects(self):
        item = dict(destination="d", record_id="1",content_sha256="a"*64)
        intent = entry("i","choice",scope="decision",filing_requested=True,destination="d",content_sha256="a"*64)
        scan = entry("o","outcome",scope="effect",instruction="i",destination="d",observed_at=LATE,
                     recorded_at=LATE,available_at={"MC":LATE},complete=True,records=[item])
        self.assertEqual(review(intent)["effect"]["state"],"unverified")
        self.assertEqual(review(scan)["effect"]["state"],"no visible instruction")
        for expected, change in [("missing",dict(records=[])),("matched",dict(records=[item,item])),
                                 ("duplicate",dict(records=[item,dict(item,record_id="2")])),
                                 ("unexpected effect",dict(records=[dict(item,destination="other")])),
                                 ("partial",dict(complete=False)),("unverified",dict(revoked=True))]:
            self.assertEqual(review(intent,dict(scan,**change))["effect"]["state"],expected)
        self.assertEqual(review(intent,scan,role="CoS")["effect"]["state"],"unverified")

    def test_recovery(self):
        source = dict(OK,installation="one",records=["a"*64],permissions=["b"*64],complete=True)
        target = dict(OK,installation="two",records=["c"*64],permissions=["d"*64],complete=True)
        data = dict(OK, schema="recovery-inventory/1", environment="staging",source=source,target=target,
                    restored=deepcopy(target))
        self.assertEqual(periods.isolation(encode(data))[0]["state"],"supplied inventories agree")
        for k in ("records","permissions"):
            data["restored"][k] = source[k]
            self.assertEqual(periods.isolation(encode(data))[0]["counts"][k]["shared"],1)
        data["target"]["complete"] = False
        with self.assertRaises(ValueError):
            periods.isolation(encode(data))


    def test_contradictions_and_restricted_views(self):
        a = entry("a","choice",scope="decision",accepted=True,owner="MC")
        self.assertEqual(review(a,dict(a,id="b",revision="2",accepted=False))["responsibility"]["state"],"unclear")
        old = entry("old","guidance",applies_to="*",effective=EARLY)
        new = entry("new","guidance",applies_to="*",effective=LATE,value="different")
        self.assertEqual(review(old,new)["guidance"]["state"], "conflict")
        self.assertEqual(review(old,dict(new,supersedes=["old"]))["guidance"]["references"], ["new"])
        a = entry("a","alternative")
        f = entry("f","fact", available_at={"MC":LATE}, material_change=True, reopens=["a"])
        relay = dict(f,id="early",origin_verified=False,available_at={"MC":EARLY})
        self.assertEqual(review(a,relay,f)["alternatives"], {"f":["a"]})
        self.assertTrue(review(a,relay,f)["outstanding"])
        self.assertFalse(review(dict(a,origin_verified=False),f)["alternatives"])
        self.assertEqual(review(f,decision_time="unknown")["outstanding"],{})

    def test_aliases_and_superseded_exception(self):
        base = entry("base","guidance",applies_to="*",effective=EARLY)
        local = entry("local","guidance",applies_to="task",exception=True,effective=EARLY)
        alias = dict(local,id="second",available_at={"MC":LATE})
        newer = entry("new","guidance",applies_to="task",effective=LATE,supersedes=["second"],value="changed")
        result = review(base,local,alias,newer)
        self.assertEqual(result["guidance"], dict(state="conflict",references=["base","new"]))
        self.assertEqual(result["aliases"]["second"], "local")
        self.assertFalse(review(base,decision_time="unknown")["comparison_available"])
        intent = entry("i","choice",scope="decision",filing_requested=True,destination="d",content_sha256="a"*64)
        scan = entry("o","outcome",scope="effect",instruction="second",destination="d",observed_at=LATE,
                     recorded_at=LATE,available_at={"MC":LATE},complete=True,records=[])
        self.assertEqual(review(intent,dict(intent,id="second"),scan)["effect"]["state"],"missing")

    def test_empty_permissions_limit(self):
        source = dict(OK,installation="one",records=["a"*64],permissions=[],complete=True)
        target = dict(OK,installation="two",records=["b"*64],permissions=[],complete=True)
        data = dict(OK, schema="recovery-inventory/1", environment="staging",source=source,target=target,
                    restored=deepcopy(target))
        self.assertIn("untested",periods.isolation(encode(data))[0]["state"])

    def test_cli_per_reader(self):
        from pathlib import Path
        import json
        import sys
        import tempfile
        from unittest.mock import patch
        from scripts.partner_learning import __main__ as app
        for role in ("MC", "CoS"):
            with tempfile.TemporaryDirectory() as name:
                root = Path(name)
                file = root / "input.json"
                data = dict(BASE, schema="work-review/1",scope="task",decision_time="unknown",review_time=LATE,
                            events=[entry("a","alternative",available_at={"MC":EARLY})])
                file.write_bytes(encode(data))
                with patch.object(sys, "argv", ["tool", name, "work-review", role, str(file), "--permitted"]):
                    app.main()
                result = json.loads(next(root.glob("work-review-*.json")).read_text())
                self.assertEqual(bool(result["evidence"]["at_review"]["records"]), role == "MC")
                self.assertIn("Unacknowledged changes · unknown", next(root.glob("*.md")).read_text())

    def test_no_period_denominator(self):
        # Empty inputs check the guard without importing real owner data into a test.
        days = [dict(OK,day=day,internal_checked=True,external_checked=True,decisions_checked=True,events=[])
                for day in ("2026-12-29","2026-12-30")]
        data = dict(OK,schema="owner-effort/1",installation="opaque-site",environment="production",
                    days=days,timezone="UTC")
        self.assertEqual(periods.compare(encode(data))[0]["comparison"],"no denominator")

    def test_duplicate_field_types(self):
        original = entry("i", "choice", scope="decision", accepted=True, owner="MC")
        with self.assertRaises(ValueError):
            review(original, dict(original, id="copy", accepted=1))
