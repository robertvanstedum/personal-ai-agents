"""Run with python -B -m unittest discover -s tests/partner_work."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
from unittest import TestCase
from unittest.mock import patch

from core.partner_work import drill, PartnerWork, verify_evidence
from core.partner_work.drill import _fixture
from core.partner_work.evidence import digest


class Evidence(TestCase):
    def setUp(self):
        self.docs, self.claims = _fixture()

    def test_cropped_token(self):
        cropped = dict(self.claims[2], quote="a10e441", value="a10e441", release="a10e441")
        self.assertEqual(verify_evidence(self.docs, [cropped])["status"], "contested")

    def test_basic(self):
        self.claims[2]["release"] = "a10e4416"
        checked = verify_evidence(self.docs, self.claims[:3])
        self.assertEqual(checked["status"], "verified")
        self.assertEqual(len(checked["citations"]), 3)
        self.assertNotIn("Yesterday", json.dumps(checked))

    def test_malformed(self):
        for pack, claims in (([], []), (None, []), ([], [None]), (self.docs*17, self.claims),
                             (self.docs, self.claims*65), (self.docs, [dict(self.claims[0], revision=False)])):
            self.assertEqual(verify_evidence(pack, claims)["status"], "unknown")

    def test_unicode_byte_count(self):
        text = "Überprüfung abgeschlossen."
        doc = dict(self.docs[0], text=text, sha256=hashlib.sha256(text.encode()).hexdigest(), bytes=len(text))
        claim = dict(self.claims[0], quote=text, value="Überprüfung")
        self.assertEqual(verify_evidence([doc], [claim])["status"], "contested")
        doc["bytes"] = len(text.encode())
        self.assertEqual(verify_evidence([doc], [claim])["status"], "verified")

    def test_duplicate_and_conflicting_claims(self):
        a, b = self.claims[2:]
        checked = verify_evidence(self.docs, [a, a, dict(a, id="copy"), b])
        self.assertEqual(checked["status"], "contested")
        self.assertEqual({i["code"] for i in checked["issues"]}, {"conflict", "duplicate_claim", "duplicate_claim_id"})

    def test_refusals(self):
        doc, claim = self.docs[2], self.claims[2]
        cases = (
            (dict(revoked=True), {}, "access_denied"),
            (dict(available=False), {}, "access_denied"),
            (dict(truncated=True), {}, "length_mismatch"),
            (dict(bytes=True), {}, "invalid_receipt"),
            (dict(sha256="0"*64), {}, "digest_mismatch"),
            (dict(revision=3), {}, "missing_reference"),
            ({}, dict(digest="0"*64), "citation_digest_mismatch"),
            ({}, dict(release="a10e441"), "release_mismatch"),
            ({}, dict(quote="other"), "quote_mismatch"),
            ({}, dict(value="a10e441"), "unsupported_value"),
        )
        for d, c, code in cases:
            with self.subTest(code=code):
                res = verify_evidence([dict(doc, **d)], [dict(claim, **c)])
                self.assertEqual(res["issues"][0]["code"], code)
                self.assertFalse(res["citations"])

    def test_duplicate_receipt_fails_closed(self):
        res = verify_evidence(self.docs+self.docs, self.claims)
        self.assertEqual(res["status"], "unknown")
        self.assertFalse(res["citations"])


class Worker(TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "private.sqlite"
        self.now = 1800000000
        self.db = PartnerWork(self.path, clock=lambda: self.now)
        self.docs, self.claims = _fixture()
        self.a = dict(id="A", actor="py-a", grant="K-grant1", claim_ids=["c-receipt"], cost_micros=5)
        self.b = dict(id="B", actor="py-b", grant="K-grant2", claim_ids=["c-memo"], cost_micros=5)

    def begin(self, *assignments, budget_micros=10, **kwargs):
        return self.db.start(run_id="R", lead="cos", objective="Investigate the conflicting release",
                             assignments=list(assignments) or [self.a], budget_micros=budget_micros, **kwargs)

    def work(self):
        return self.db.work(run_id="R", artifacts=self.docs, claims=self.claims)

    def claim(self):
        return self.db._claim("R", "A", "py-a", digest(self.db._scope(self.a, self.docs, self.claims)))

    def test_parallel_and_scoped(self):
        self.begin(self.a, self.b)
        gate = threading.Barrier(2)
        def both(docs, claims):
            self.assertEqual(len(docs), 1)
            self.assertEqual(len(claims), 1)
            gate.wait(timeout=5)
            return verify_evidence(docs, claims)
        with patch("core.partner_work.service.verify_evidence", both):
            result = self.work()
        self.assertEqual(result["status"], "contested")
        self.assertEqual(result["issues"][0]["code"], "conflict")
        self.assertEqual(result["spent_micros"], 10)
        self.assertEqual(result["events"][-1]["actor"], "python-cross-check")
        self.assertEqual(result["events"][-1]["issues"], result["issues"])
        self.assertEqual(result["lead"], "cos")
        self.assertIsNone(result["external_cost_micros"])
        self.assertTrue(all("ticket" not in t for t in result["tasks"].values()))
        self.assertNotIn("Dev overlay", json.dumps(result))
        self.assertNotIn(b"Dev overlay", self.path.read_bytes())
        self.assertEqual([e["ref"] for e in result["events"]], ["R#"+str(i+1) for i in range(len(result["events"]))])

    def test_same_claim_independently_reviewed(self):
        self.begin(self.a, dict(self.b, claim_ids=self.a["claim_ids"]))
        result = self.work()
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["issues"], [])
        self.assertEqual(set(result["events"][-1]["sources"]), {"A", "B"})

    def test_no_role_aliasing(self):
        for actor in ("cos", "python-cross-check", "python-supervisor"):
            with self.assertRaises(ValueError):
                self.begin(dict(self.a, actor=actor))

    def test_identical_assertions_from_distinct_claims(self):
        self.claims.append(dict(self.claims[2], id="another-id"))
        self.begin(self.a, dict(self.b, claim_ids=["another-id"]))
        result = self.work()
        self.assertEqual(result["status"], "contested")
        self.assertEqual(result["issues"][0]["code"], "duplicate_claim")

    def test_replay_after_restart_and_lost_response(self):
        self.begin()
        result = self.work()
        self.db = PartnerWork(self.path, clock=lambda: self.now)
        self.assertEqual(result, self.begin())
        self.assertEqual(result, self.work())
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["spent_micros"], 5)
        with self.assertRaises(ValueError):
            self.begin(self.b)
        self.docs[2]["revoked"] = True
        with self.assertRaises(ValueError):
            self.work()

    def test_concurrent_duplicate_callers_charge_once(self):
        self.begin(self.a, self.b)
        with ThreadPoolExecutor(max_workers=5) as pool:
            list(pool.map(lambda _: self.work(), range(10)))
        result = self.work()
        self.assertEqual((result["calls"], result["spent_micros"]), (2, 10))
        self.assertEqual(sum(e["action"] == "pickup" for e in result["events"]), 2)

    def test_failure_is_unknown_and_bounded(self):
        self.begin(max_attempts=2)
        with patch("core.partner_work.service.verify_evidence", side_effect=RuntimeError("never store confidential text")):
            first = self.work()
            self.assertEqual(first["status"], "unknown")
            self.assertEqual(first["tasks"]["A"]["state"], "retry")
            second = self.work()
        self.assertEqual(second["tasks"]["A"]["reason"], "retry_limit")
        self.assertNotIn("confidential", json.dumps(second))
        self.assertEqual(second["spent_micros"], 0)
        self.assertEqual(self.work(), second)

    def test_checkpoint_recovery_with_fencing(self):
        self.begin(self.a, self.b, lease_s=2)
        old = self.claim()
        self.assertIsNotNone(old)
        self.assertIsNone(self.claim())
        self.assertEqual(self.work()["tasks"]["B"]["state"], "completed")
        self.now += 2
        result = self.work()
        self.db._finish("R", "A", old, None)
        self.assertEqual(result, self.db.projection("R"))
        self.assertEqual(result["calls"], 3)
        self.assertEqual(result["spent_micros"], 10)
        self.assertEqual(result["reserved_micros"], 0)
        actions = [e["action"] for e in result["events"]]
        self.assertEqual(actions.count("pickup"), 2)
        self.assertEqual(actions.count("resume"), 1)

    def test_changed_input_blocks_late_completion(self):
        self.begin()
        old = self.claim()
        self.work()
        self.docs[2]["revoked"] = True
        result = self.work()
        self.db._finish("R", "A", old, None)
        self.assertEqual(result["tasks"]["A"]["reason"], "changed_inputs")
        self.assertEqual(result, self.db.projection("R"))
        self.assertEqual(result["reserved_micros"], 0)

    def test_revoked_before_pickup(self):
        self.begin()
        self.docs[2]["revoked"] = True
        result = self.work()
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["tasks"]["A"]["result"]["issues"][0]["code"], "access_denied")

    def test_missing_claim_fails_closed(self):
        self.begin(dict(self.a, claim_ids=["c-receipt", "c-missing"]))
        self.assertEqual(self.work()["status"], "unknown")

    def test_timeout_during_work(self):
        self.begin(timeout_s=1)
        ticket = self.claim()
        self.now += 1
        self.db._finish("R", "A", ticket, verify_evidence(self.docs, self.claims))
        result = self.db.projection("R")
        self.assertEqual(result["tasks"]["A"]["reason"], "timeout")
        self.assertEqual(result["spent_micros"], 0)

    def test_stop_during_work(self):
        self.begin()
        old = self.claim()
        with self.assertRaises(ValueError):
            self.db.stop("R", lead="mc", reason="not authorized")
        result = self.db.stop("R", lead="cos", reason="Suspend the review")
        self.db._finish("R", "A", old, verify_evidence(self.docs, self.claims))
        self.assertEqual(result, self.work())
        self.assertEqual(result["status"], "unknown")
        self.assertEqual(result["reserved_micros"], 0)

    def test_call_limit(self):
        self.begin(self.a, self.b, max_calls=1)
        result = self.work()
        self.assertEqual(result["calls"], 1)
        self.assertEqual(result["spent_micros"], 5)
        actions = [e["action"] for e in result["events"]]
        self.assertLess(actions.index("low_reserve"), actions.index("pickup"))
        self.assertEqual(result["status"], "unknown")

    def test_spend_limit(self):
        self.begin(self.a, self.b, budget_micros=5)
        self.work()
        result = self.work()
        self.assertEqual(result["spent_micros"], 5)
        self.assertEqual(result["calls"], 1)
        self.assertTrue(any(t.get("reason") == "budget_limit" for t in result["tasks"].values()))

    def test_expired_grant(self):
        self.begin(dict(self.a, expires=self.now))
        result = self.work()
        self.assertEqual(result["calls"], 0)
        self.assertEqual(result["tasks"]["A"]["reason"], "grant_expired")

    def test_transfer_and_rejected_attempts(self):
        self.begin()
        proposal = self.db.propose("R", "A", lead="cos", replacement="py-c", reason="worker unavailable")
        self.assertEqual(self.work()["calls"], 0)
        for target, expiry in (("other", self.now+10), (proposal, self.now)):
            with self.assertRaises(ValueError):
                self.db.transfer("R", "A", lead="cos", grant="K-fresh", proposal=target,
                                 expires=expiry, reason="new worker available")
        self.db.transfer("R", "A", lead="cos", grant="K-fresh", proposal=proposal,
                         expires=self.now+10, reason="authorized replacement")
        self.assertIsNone(self.claim())
        with self.assertRaises(ValueError):
            self.db.propose("R", "A", lead="cos", replacement="py-d", reason="avoid an unbounded loop")
        result = self.work()
        self.assertEqual(result["tasks"]["A"]["actor"], "py-c")
        self.assertEqual(result["lead"], "cos")
        self.assertEqual([e["actor"] for e in result["events"] if e["action"]=="pickup"], ["py-c"])

    def test_no_transfer_after_claim(self):
        self.begin()
        self.claim()
        with self.assertRaises(ValueError):
            self.db.propose("R", "A", lead="cos", replacement="py-c", reason="busy")

    def test_tamper_detection(self):
        self.begin()
        self.work()
        with sqlite3.connect(self.path) as db:
            db.execute("DELETE FROM audit WHERE seq=2")
        db.close()
        with self.assertRaises(RuntimeError):
            self.db.projection("R")

    def test_private_database(self):
        self.path.chmod(0o644)
        with self.assertRaises(ValueError):
            PartnerWork(self.path)

    def test_limits_apply_even_after_process_loss(self):
        self.begin(max_attempts=1, lease_s=1)
        self.claim()
        self.now += 2
        self.db = PartnerWork(self.path, clock=lambda: self.now)
        result = self.work()
        self.assertEqual(result["tasks"]["A"]["reason"], "attempt_limit")
        self.assertEqual((result["calls"], result["reserved_micros"]), (1, 0))

    def test_inflight_expiry_fences_valid_result(self):
        self.begin(dict(self.a, expires=self.now+2))
        ticket = self.claim()
        self.now += 2
        self.db._finish("R", "A", ticket, verify_evidence(self.docs[:1], self.claims[:1]))
        result = self.work()
        self.assertEqual(result["tasks"]["A"]["reason"], "grant_expired")
        self.assertEqual(result["spent_micros"], 0)

    def test_small_burst_duplicate_requests_and_multiple_leads(self):
        def host(i):
            rid = f"burst-{i % 8}"
            self.db.start(rid, "mc" if i%2 else "cos", "Review evidence", [self.a, self.b], budget_micros=10)
            self.db.work(rid, self.docs, self.claims)
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(host, range(16)))
        rows = [self.db.projection(f"burst-{i}") for i in range(8)]
        self.assertEqual(sum(r["calls"] for r in rows), 16)
        self.assertTrue(all(r["status"]=="contested" and r["spent_micros"]==10 and r["reserved_micros"]==0 for r in rows))

    def test_drill(self):
        target = self.path.with_name("drill.sqlite")
        report = drill(target)
        self.assertTrue(report["passed"])
        self.assertEqual(report["cases"]["clean"]["status"], "verified")
        self.assertEqual(report["cases"]["interrupted"]["calls"], 3)
        with self.assertRaises(ValueError):
            drill(target)
