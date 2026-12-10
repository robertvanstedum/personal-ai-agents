"""Protocol version 2 of the delegation dispatcher, without a database (host runtime spec v0.5 §3.2, R2.3-b, R6.7-l,
R8.3): the authority configuration, the route gate, the reservation rule, the store's protocol switch, and the door's
strict shapes. A version 1 body still reaches the store exactly as before. The PostgreSQL half is
test_dispatcher_v2_postgres.py."""
from decimal import Decimal
import json
import re
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from core.mc_delegation_dispatcher import door  # noqa: E402
from core.mc_delegation_dispatcher.store import (Authority, AuthorityRefused, DispatcherStore, check_checkpoint,  # noqa: E402
                                                 check_facts, check_usage, in_test_family, item_subject_digest,
                                                 parse_at, reservation_hold, route_refusal)

PROD = ROOT / "core" / "mc_delegation_dispatcher" / "authority.prod.json"
TEST = Path(__file__).resolve().parent / "authority.test_values.json"
RID = "6f1c2a9e-1b2c-4d3e-8f90-0a1b2c3d4e5f"
EID = "0b0e7a52-3c1d-4f2e-9a8b-7c6d5e4f3a2b"
DIGEST = "sha256:" + "a" * 64
FACTS = {"host_id": "mac-test-1", "bundle_digest": DIGEST, "roles": ["authority", "worker", "witness"],
         "availability": "intermittent", "grace": 900, "last_gap_s": 0, "announced": "online"}
CAPS = ["repo:personal-ai-agents", "scope:build", "actor:fakework", "host:mac-local"]
AT = "2026-10-28T20:00:00+00:00"


def TEST_VALUES_ROUTES():
    return json.loads(TEST.read_text())["routes"]


def doc(**over):
    base = json.loads(TEST.read_text())
    base.update(over)
    return base


class AuthorityConfig(unittest.TestCase):
    def test_the_production_profile_is_robert_values_and_production_builds_none_unless_named(self):
        # P1-a: authority.prod.json is production's version 2 profile (spec v0.5 §5.3, §8.2). Nothing reads it
        # unless production's configuration names it; unnamed, production builds today's store (no authority).
        prod = Authority.load(PROD)
        self.assertEqual((prod.environment, prod.protocols, prod.speaks_v2, prod.launch_closure, prod.lease_s),
                         ("prod", frozenset({1, 2}), True, "pending", 120))
        self.assertEqual((prod.hosts.contact_interval_s, prod.hosts.contact_timeout_s, prod.hosts.renew_s,
                          prod.hosts.offline_hold_s), (30, 90, 40, 600))
        self.assertEqual((prod.sweeper.sweep_s, prod.sweeper.gap_threshold_s), (30, 60))
        self.assertEqual(dict(prod.grace_max_s), {"intermittent": 28800, "always_on": 1800})
        self.assertEqual(dict(prod.progress_timeout_s), {"build": 1800, "review": 600})
        for api in ("anthropic.api", "openai.api", "xai.api"):
            r = prod.routes[api]
            self.assertEqual((r.unit, r.per_day, r.per_item, r.supervised_only),
                             ("usd", Decimal("10.0"), Decimal("3.0"), True))
        self.assertEqual(prod.routes["xai.api"].actors, ())                      # Grok stopped: no worker
        claude = prod.routes["claude-code.subscription"]
        self.assertEqual((claude.unit, claude.per_item, claude.per_day, claude.supervised_only),
                         ("usd_notional", Decimal("10.0"), None, True))     # Robert raised a build to $10, 10 Dec 2026
        j = prod.judgment
        self.assertEqual((j.route, j.unit, j.calls_per_day, j.per_day), ("mc.judgment", "usd", 20, Decimal("1.0")))
        self.assertLess(j.per_call * j.calls_per_day, j.per_day)                # 20 calls fit strictly under 1 USD
        self.assertTrue(prod.test_routes_in_production)
        self.assertEqual({n for n in prod.routes if in_test_family(n)}, {"fakework", "fakejudge"})
        for name, r in prod.routes.items():                                     # every real route supervised-only
            self.assertEqual(r.supervised_only, in_test_family(name) is False, name)
        self.assertEqual(route_refusal(prod, "fakework", "fakework"), None)     # R6.7-l: the test route runs
        self.assertEqual(route_refusal(prod, "anthropic.api", "claude-code"),
                         {"code": "route_supervised_only", "reason": "route_configured"})
        self.assertEqual(route_refusal(prod, "fakejudge", "fakework"), {"code": "route_actor_mismatch"})
        # Unnamed (production today): version 1 only, every version 2 call refused before touching a database.
        store = DispatcherStore(_no_db, principal="robert", environment="prod")
        with self.assertRaisesRegex(AuthorityRefused, "protocol_not_enabled"):
            store.claim("mac-prod-1", CAPS, protocol=2)

    def test_test_routes_in_production_need_the_files_own_word_and_stay_test_routes(self):
        base = json.loads(PROD.read_text())
        without = {k: v for k, v in base.items() if k != "test_routes_in_production"}
        with self.assertRaisesRegex(AuthorityRefused, "authority_test_route_in_production"):
            Authority.parse(without)                                               # S1's rule, unchanged by default
        for name, route in (("fakework.api", {"unit": "usd", "actors": ["fakework"], "per_day": 1.0, "per_item": 1.0,
                                              "supervised_only": False}),
                            ("fakework", {"unit": "usd", "actors": ["fakework"], "per_day": 1.0, "per_item": 1.0,
                                          "supervised_only": False}),
                            ("anthropic.api", {"unit": "test_units", "actors": ["claude-code"], "per_day": 1.0,
                                               "per_item": 1.0, "supervised_only": True}),
                            ("openai.api", {"unit": "usd", "actors": ["fakework"], "per_day": 1.0, "per_item": 1.0,
                                            "supervised_only": True})):
            with self.assertRaisesRegex(AuthorityRefused, "authority_test_route_in_production", msg=name):
                Authority.parse({**base, "routes": {**base["routes"], name: route}})
        bad_judge = {**base, "judgment": {**base["judgment"], "route": "fakejudge.x", "unit": "test_units"}}
        with self.assertRaisesRegex(AuthorityRefused, "authority_test_route_in_production"):
            Authority.parse({**bad_judge, "routes": {k: v for k, v in base["routes"].items() if k != "fakejudge"}})
        with self.assertRaisesRegex(AuthorityRefused, "authority_test_routes_invalid"):
            Authority.parse({**base, "test_routes_in_production": "yes"})
        for grace in ({"intermittent": 0}, {"laptop": 10}, {}, {"always_on": True}):
            with self.assertRaisesRegex(AuthorityRefused, "authority_grace_invalid"):
                Authority.parse({**base, "grace_s": grace})

    def test_the_test_values_are_section_9_2s(self):
        t = Authority.load(TEST)
        self.assertTrue(t.speaks_v2)
        self.assertEqual((t.environment, t.lease_s, t.launch_closure), ("dev", 60, "pending"))
        fw = t.routes["fakework"]
        self.assertEqual((fw.unit, fw.per_day, fw.per_item, fw.supervised_only),
                         ("test_units", Decimal("2.0"), Decimal("1.5"), False))
        self.assertTrue(t.routes["fakework.subscription"].supervised_only)

    def test_missing_values_admit_nothing_and_closure_defaults_to_pending(self):
        d = doc()
        del d["launch_closure"]
        d["routes"] = {"fakework": {"unit": "test_units", "actors": ["fakework"], "per_item": 1.0,
                                    "supervised_only": False},
                       "fakework.unsaid": {"unit": "test_units", "actors": ["fakework"], "per_day": 2.0, "per_item": 1.0},
                       "fakework.nobody": {"unit": "test_units", "per_day": 2.0, "per_item": 1.0,
                                           "supervised_only": False}}
        a = Authority.parse(d)
        self.assertEqual(a.launch_closure, "pending")
        self.assertEqual(route_refusal(a, "fakework", "fakework"), {"code": "route_cap_missing"})   # no daily cap
        self.assertEqual(route_refusal(a, "fakework.unsaid", "fakework"),                           # not stated
                         {"code": "route_supervised_only", "reason": "route_configured"})
        self.assertEqual(route_refusal(a, "fakework.nobody", "fakework"), {"code": "route_actor_mismatch"})  # no actors
        self.assertEqual(route_refusal(a, "nowhere", "fakework"), {"code": "route_unknown"})

    def test_anything_malformed_is_refused(self):
        bad = [
            doc(extra=1), doc(schema="minimoi.authority.v2"), doc(environment="staging"),
            doc(protocols=[2]), doc(protocols=[1, 3]), doc(protocols=[True]), doc(protocols=[1, 1]),
            doc(launch_closure="open"), doc(lease_s=None), doc(lease_s=5), doc(lease_s=60.0),
            doc(routes={"Fake Work": {"unit": "test_units"}}),
            doc(routes={"fakework": {"unit": "credits"}}),
            doc(routes={"fakework": {"unit": "test_units", "cap": 1}}),
            doc(routes={"fakework": {"unit": "test_units", "per_day": 1.0, "per_item": 1.5}}),
            doc(routes={"fakework": {"unit": "test_units", "per_day": -1}}),
            doc(routes={"fakework": {"unit": "test_units", "per_day": 1.00001}}),
            doc(routes={"fakework": {"unit": "test_units", "per_day": True}}),
            doc(routes={"fakework": {"unit": "test_units", "supervised_only": "no"}}),
            doc(routes={"fakework": {"unit": "test_units", "actors": "fakework"}}),
            doc(routes={"fakework": {"unit": "test_units", "actors": ["grok"]}}),
            doc(routes={"fakework": {"unit": "test_units", "actors": ["fakework", "fakework"]}}),
            # A test route escapes the closure gate only because its worker carries no key: no other worker on it.
            doc(routes={"fakework": {"unit": "test_units", "actors": ["claude-code"]}}),
            doc(routes={"fakework.api": {"unit": "usd", "actors": ["fakework", "codex"]}}),
            doc(environment="prod", protocols=[1], routes={"anthropic.api": {"unit": "usd", "actors": ["fakework"]}}),
            # Test values never in production configuration.
            doc(environment="prod", protocols=[1]),
            doc(environment="prod", routes={"anthropic.api": {"unit": "test_units"}}),
            [],
        ]
        for d in bad:
            with self.assertRaises(AuthorityRefused, msg=str(d)[:120]):
                Authority.parse(d)
        Authority.parse(doc(protocols=[1], lease_s=None))          # version 1 needs no lease of its own

    def test_a_version_2_store_must_read_grants_and_match_its_environment(self):
        t = Authority.load(TEST)
        with self.assertRaisesRegex(ValueError, "authority_grant_store_missing"):
            DispatcherStore(_no_db, principal="robert", environment="dev", authority=t)
        from core.minimoi_actions.grants import GrantStore
        with self.assertRaisesRegex(ValueError, "authority_environment_mismatch"):
            DispatcherStore(_no_db, principal="robert", environment="prod", authority=t, grants=GrantStore())
        DispatcherStore(_no_db, principal="robert", environment="dev", authority=t, grants=GrantStore())


def _no_db():
    raise AssertionError("no database connection expected")


class RouteGateAndReservation(unittest.TestCase):
    def test_route_gate_judges_the_route_and_actor_pair(self):
        t = Authority.load(TEST)
        self.assertIsNone(route_refusal(t, "fakework", "fakework"))
        self.assertIsNone(route_refusal(t, "fakework.plan", "fakework"))       # the test worker on a test route
        self.assertEqual(route_refusal(t, "fakework.api", "fakework"), {"code": "paid_route_not_allowed"})   # USD: one route only
        self.assertEqual(route_refusal(t, "fakework.subscription", "fakework"),
                         {"code": "route_supervised_only", "reason": "route_configured"})
        self.assertEqual(route_refusal(t, "anthropic.api", "claude-code"),
                         {"code": "route_supervised_only", "reason": "closure_pending"})
        # A real worker under a test route's name gets no exemption: the route doesn't run it at all.
        for route, actor in (("fakework", "claude-code"), ("fakework", "codex"), ("anthropic.api", "fakework")):
            self.assertEqual(route_refusal(t, route, actor), {"code": "route_actor_mismatch"}, (route, actor))
        # The test worker on a route outside the test family meets the closure gate like any other.
        routes = {**TEST_VALUES_ROUTES(), "anthropic.api": {"unit": "usd", "actors": ["claude-code", "fakework"],
                                                            "per_day": 10.0, "per_item": 3.0, "supervised_only": False}}
        mixed = Authority.parse(doc(routes=routes))
        self.assertEqual(route_refusal(mixed, "anthropic.api", "fakework"),
                         {"code": "route_supervised_only", "reason": "closure_pending"})
        verified = Authority.parse(doc(launch_closure="verified"))
        self.assertEqual(route_refusal(verified, "anthropic.api", "claude-code"), {"code": "paid_route_not_allowed"})
        self.assertEqual(route_refusal(verified, "fakework.subscription", "fakework")["code"], "route_supervised_only")
        self.assertEqual(route_refusal(verified, "fakework", "claude-code"), {"code": "route_actor_mismatch"})

    def test_the_test_family_is_named_not_configured(self):
        for r in ("fakework", "fakejudge", "fakework.api", "fakejudge.x"):
            self.assertTrue(in_test_family(r), r)
        for r in ("fakeworks", "fake", "anthropic.api", "xfakework", "api.fakework"):
            self.assertFalse(in_test_family(r), r)

    def test_two_one_and_a_half_unit_items_against_two(self):
        cap, a = Decimal("2.0"), Decimal("1.5")
        self.assertIsNone(reservation_hold("test_units", "test_units", Decimal(0), Decimal(0), a, cap))
        self.assertEqual(reservation_hold("test_units", "test_units", a, Decimal(0), a, cap), "reservation_cap")
        self.assertIsNone(reservation_hold("test_units", "test_units", a, Decimal(0), Decimal("0.5"), cap))   # exact
        self.assertEqual(reservation_hold("test_units", "test_units", Decimal(0), a, Decimal("0.6"), cap),
                         "reservation_cap")                                   # observed usage counts too
        # A row in another unit is never added to: the claim waits instead.
        self.assertEqual(reservation_hold("test_units", "usd", Decimal(0), Decimal(0), Decimal("0.1"), cap),
                         "route_unit_changed")


class ValueChecks(unittest.TestCase):
    def test_facts_checkpoint_usage_and_time(self):
        self.assertEqual(check_facts(FACTS)["host_id"], "mac-test-1")
        for k, v in (("roles", []), ("roles", ["boss"]), ("availability", "sometimes"), ("grace", 0),
                     ("grace", 1.5), ("last_gap_s", -1), ("announced", "asleep"), ("bundle_digest", "a" * 64)):
            with self.assertRaises(AuthorityRefused, msg=k):
                check_facts({**FACTS, k: v})
        with self.assertRaises(AuthorityRefused):
            check_facts({**FACTS, "census": []})                     # S1-F adds census; not before
        self.assertIsNone(check_checkpoint(None))
        cp = {"name": "s1", "digest": DIGEST, "paths": ["core/x.py", "tests/y_test.py"]}
        self.assertEqual(check_checkpoint(cp), cp)
        for paths in (["/etc/passwd"], ["../x"], ["a/../../b"], ["a b"], ["x"] * 201):
            with self.assertRaises(AuthorityRefused, msg=str(paths)[:40]):
                check_checkpoint({**cp, "paths": paths})
        self.assertEqual(check_usage({"amount": 1.25, "unit": "test_units", "children_stopped": True})["amount"],
                         Decimal("1.25"))
        self.assertIsNone(check_usage({"amount": None, "unit": "usd", "children_stopped": False})["amount"])
        for u in ({"amount": -1, "unit": "usd", "children_stopped": True},
                  {"amount": 1, "unit": "credits", "children_stopped": True},
                  {"amount": 1, "unit": "usd"}, {"amount": 1, "unit": "usd", "children_stopped": 1}):
            with self.assertRaises(AuthorityRefused):
                check_usage(u)
        self.assertEqual(parse_at("2026-10-28T20:00:00Z").utcoffset().total_seconds(), 0)
        # The same answers on every Python this runs on (3.9's fromisoformat refuses two-digit fractions).
        self.assertEqual(parse_at("2026-10-28T20:00:00.12+00:00").microsecond, 120000)
        self.assertEqual(parse_at("2026-10-28T20:00:00.123456-05:30").utcoffset().total_seconds(), -19800)
        self.assertEqual(parse_at("2026-10-28T20:00:00.5Z"), parse_at("2026-10-28T20:00:00.500000+00:00"))
        for t in ("2026-10-28T20:00:00", "yesterday", 1730145600, "x" * 41, "2026-10-28 20:00:00Z",
                  "2026-10-28T20:00:00.1234567Z", "2026-02-30T20:00:00Z", "2026-10-28T20:00Z", "2026-10-28T20:00:00+24:00"):
            with self.assertRaises(AuthorityRefused):
                parse_at(t)


class Recorder:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        def call(*a, **kw):
            self.calls.append((name, a, kw))
            return {"ok": name}
        return call


V1_CAPS = {"cost_enforced_actors": ["claude-code", "codex"], "scopes": ["research"], "repositories": ["personal-ai-agents"]}


def v2(op, **args):
    bodies = {
        "heartbeat": {"runner_id": "mac-test-1", "state": "online", "capabilities": CAPS, "facts": FACTS},
        "claim": {"runner_id": "mac-test-1", "capabilities": CAPS},
        "progress": {"runner_id": "mac-test-1", "request_id": RID, "generation": 1, "event_id": EID, "at": AT,
                     "phase": "executing", "checkpoint": {"name": "s1", "digest": DIGEST, "paths": ["README.md"]}},
        "cancel_requested": {"request_id": RID, "generation": 1},
        "renew": {"runner_id": "mac-test-1", "request_id": RID, "generation": 1},
        "result": {"runner_id": "mac-test-1", "request_id": RID, "generation": 1, "event_id": EID, "at": AT,
                   "status": "completed", "artifacts": [], "detail": {}, "output_text": "done", "route": "fakework",
                   "usage": {"amount": 1.0, "unit": "test_units", "children_stopped": True}},
    }
    return {"op": op, "protocol": 2, **bodies[op], **args}


class DoorVersion1Unchanged(unittest.TestCase):
    def test_each_version_1_call_reaches_the_store_exactly_as_before(self):
        s = Recorder()
        door.handle(s, {"op": "heartbeat", "runner_id": "mac-prod-1", "state": "idle", "capabilities": V1_CAPS})
        door.handle(s, {"op": "claim", "runner_id": "mac-prod-1", "capabilities": V1_CAPS})
        door.handle(s, {"op": "progress", "request_id": RID, "generation": 1, "phase": "started"})
        door.handle(s, {"op": "cancel_requested", "request_id": RID, "generation": 1})
        door.handle(s, {"op": "renew", "request_id": RID, "generation": 1})
        door.handle(s, {"op": "result", "request_id": RID, "generation": 1, "event_id": "e-1", "status": "completed",
                        "artifacts": [], "detail": {}, "output_text": "answer"})
        self.assertEqual(s.calls, [
            ("heartbeat", ("mac-prod-1", "idle", V1_CAPS), {}),
            ("claim", ("mac-prod-1", V1_CAPS), {}),
            ("progress", (RID, 1, "started"), {}),
            ("cancel_requested", (RID, 1), {}),
            ("renew", (RID, 1), {}),
            ("result", (RID, 1), {"event_id": "e-1", "status": "completed", "artifacts": [], "detail": {},
                                  "output_text": "answer"})])

    def test_a_protocol_field_is_only_ever_version_2(self):
        base = {"op": "renew", "request_id": RID, "generation": 1}
        for p in (1, "2", True, 3, None, 2.0):
            with self.assertRaises(door.Refused, msg=repr(p)):
                door.handle(Recorder(), {**base, "protocol": p})


class DoorVersion2(unittest.TestCase):
    def test_each_version_2_call_is_checked_and_passed_through(self):
        s = Recorder()
        for op in ("heartbeat", "claim", "progress", "cancel_requested", "renew", "result"):
            door.handle(s, v2(op))
        self.assertEqual([c[0] for c in s.calls],
                         ["heartbeat", "claim", "progress", "cancel_requested", "renew", "result"])
        self.assertTrue(all(c[2].get("protocol") == 2 for c in s.calls))
        self.assertEqual(s.calls[0][2]["facts"], FACTS)
        self.assertEqual(s.calls[2][2]["checkpoint"]["name"], "s1")
        self.assertEqual(s.calls[4], ("renew", (RID, 1), {"protocol": 2, "runner_id": "mac-test-1"}))
        self.assertEqual((s.calls[5][2]["route"], s.calls[5][2]["usage"]["amount"], s.calls[5][2]["at"]),
                         ("fakework", 1.0, AT))
        door.handle(s, v2("progress", checkpoint=None))                         # a checkpoint is optional, the key is not

    def test_anything_else_is_refused(self):
        bad = [
            v2("heartbeat", census={"events": []}),                              # S1-F: a list, bounded
            v2("heartbeat", census=[{}] * 201),
            {k: v for k, v in v2("heartbeat").items() if k != "facts"},
            v2("heartbeat", facts={**FACTS, "grace": "8h"}),
            v2("heartbeat", capabilities=V1_CAPS),                               # version 1's shape
            v2("claim", capabilities=["Repo personal"]),
            v2("claim", runner_id="mac; rm"),
            v2("claim", principal="eve"),                                        # no authority fields
            {**v2("claim"), "op": "enqueue"},                                    # the runner never creates work
            v2("progress", event_id="e-1"),                                      # version 2 event ids are UUIDs
            v2("progress", at="2026-10-28 20:00"),
            v2("progress", checkpoint={"name": "s1", "digest": DIGEST, "paths": ["../../etc"]}),
            v2("progress", phase="x" * 41),
            v2("renew", generation=True),
            {k: v for k, v in v2("renew").items() if k != "runner_id"},
            v2("cancel_requested", runner_id="mac-test-1"),                      # unchanged: no new field
            v2("result", route="Fakework"),
            v2("result", usage={"amount": 1.0, "unit": "test_units"}),
            v2("result", usage={"amount": -0.5, "unit": "test_units", "children_stopped": True}),
            {k: v for k, v in v2("result").items() if k != "output_text"},      # every field, always
            v2("result", output_text="x" * (64 * 1024 + 1)),
        ]
        for body in bad:
            with self.assertRaises(door.Refused, msg=str(body)[:100]):
                door.handle(Recorder(), body)


class SubjectDigest(unittest.TestCase):
    def test_the_digest_names_the_work_not_the_item(self):
        base = dict(actor="fakework", scope="build", repository="personal-ai-agents", ref="a" * 40, brief="b",
                    route="fakework", amount=1.5, required_capabilities=["host:mac-local", "cap:x"],
                    input_artifacts=[{"ref": "r", "sha256": "e" * 64}])
        d = item_subject_digest(**base)
        self.assertRegex(d, r"^[0-9a-f]{64}$")
        self.assertEqual(d, item_subject_digest(**{**base, "amount": 1.50,
                                                   "required_capabilities": ["cap:x", "host:mac-local"]}))
        for k, v in (("brief", "c"), ("ref", "b" * 40), ("route", "fakework.api"), ("amount", 1.4), ("step", "fix"),
                     ("input_artifacts", []), ("actor", "codex")):
            self.assertNotEqual(d, item_subject_digest(**{**base, k: v}), k)


class StoreProtocolSwitch(unittest.TestCase):
    def test_a_version_2_authority_needs_python_3_10(self):
        from types import SimpleNamespace
        from unittest import mock
        from core.mc_delegation_dispatcher import store as store_mod
        from core.minimoi_actions.grants import GrantStore
        with mock.patch.object(store_mod, "sys", SimpleNamespace(version_info=(3, 9, 6, "final", 0))):
            with self.assertRaisesRegex(RuntimeError, "authority_requires_python_3_10"):
                DispatcherStore(_no_db, principal="robert", environment="dev", authority=Authority.load(TEST),
                                grants=GrantStore())
            with self.assertRaisesRegex(RuntimeError, "authority_requires_python_3_10"):     # P1-a: the v2 profile
                DispatcherStore(_no_db, principal="robert", environment="prod", authority=Authority.load(PROD),
                                grants=GrantStore())
            DispatcherStore(_no_db, principal="robert", environment="prod")


    def test_version_1_calls_carry_no_version_2_field(self):
        store = DispatcherStore(_no_db, principal="robert", environment="dev")
        with self.assertRaisesRegex(AuthorityRefused, "protocol_fields_invalid"):
            store.renew(RID, 1, runner_id="mac-test-1")
        with self.assertRaisesRegex(AuthorityRefused, "protocol_fields_invalid"):
            store.enqueue(job_id="j", actor="codex", scope="research", repository="r", ref="a" * 40, brief="b",
                          cost_cap_usd=1, deadline_s=60, grant_id=RID)
        for call in (lambda: store.heartbeat("m", "online", CAPS, protocol=2, facts=FACTS),
                     lambda: store.progress(RID, 1, "x", protocol=2, runner_id="m", event_id=EID, at=AT),
                     lambda: store.result(RID, 1, event_id=EID, status="completed", artifacts=[], detail={},
                                          protocol=2, runner_id="m", at=AT, route="fakework",
                                          usage={"amount": 0, "unit": "test_units", "children_stopped": True}),
                     lambda: store.enqueue(job_id="j", actor="fakework", scope="build", repository="r", ref="a" * 40,
                                           brief="b", cost_cap_usd=1, deadline_s=60, route="fakework", amount=1)):
            with self.assertRaisesRegex(AuthorityRefused, "protocol_not_enabled"):
                call()
        with self.assertRaisesRegex(AuthorityRefused, "protocol_invalid"):
            store.renew(RID, 1, protocol=True)


if __name__ == "__main__":
    unittest.main()


PY39 = "/usr/bin/python3"


def _python_3_9():
    import subprocess
    try:
        out = subprocess.run([PY39, "-c", "import sys; print(sys.version_info[:2] == (3, 9))"], capture_output=True,
                             text=True, timeout=20)
    except OSError:
        return False
    return out.stdout.strip() == "True"


@unittest.skipUnless(Path(PY39).exists() and _python_3_9(), "needs the Mac's Python 3.9 at /usr/bin/python3")
class ProductionBundleOnPython39(unittest.TestCase):
    """The production runner's bundle is what install_delegation_runner.sh archives (two files of core and the two
    delegation packages) run by /usr/bin/python3 -I. Version 1 must keep compiling, importing and working there."""

    def test_the_host_runtimes_bundle_imports_on_its_own(self):
        """What runtime_install.py renders for a version 2 host (the Mac's Dev runtime): nothing outside its own list."""
        import os
        import subprocess
        import tempfile
        listed = (ROOT / "scripts/mc_host/runtime_install.py").read_text()
        paths = re.findall(r'"(core/[^"]+)"', re.search(r"^BUNDLE_PATHS = \((.*)\)$", listed, re.M)[1])
        with tempfile.TemporaryDirectory() as tmp:
            os.mkdir(tmp + "/core")
            for path in paths:
                os.symlink(ROOT / path, f"{tmp}/{path}")
            probe = ("import sys; sys.path.insert(0, sys.argv[1])\n"
                     "from core.mc_delegation_runner import cli, runner, dispatcher_adapter\n"
                     "from core.mc_delegation_dispatcher import store, server, door, cards\n"
                     "assert cli.main(['version']) == 0\n")
            out = subprocess.run([sys.executable, "-B", "-I", "-c", probe, tmp], capture_output=True, text=True, timeout=60, cwd=tmp)
        self.assertEqual(out.returncode, 0, out.stderr[-2000:])

    def test_the_version_1_bundle_compiles_imports_and_refuses_version_2_by_name(self):
        import shutil
        import subprocess
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "bundle"
            (bundle / "core").mkdir(parents=True)
            script = (ROOT / "scripts/mc_host/install_delegation_runner.sh").read_text()
            [paths] = re.findall(r"archive origin/main ((?:core/\S+ ?)+)", script)        # the installer's own list
            for path in paths.split():
                if (ROOT / path).is_dir():
                    shutil.copytree(ROOT / path, bundle / path, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
                else:
                    shutil.copy(ROOT / path, bundle / path)
            probe = (
                "import sys, py_compile, pathlib\n"
                "root = pathlib.Path(sys.argv[1]); sys.path.insert(0, str(root))\n"
                "for f in sorted(root.rglob('*.py')):\n"
                "    py_compile.compile(str(f), cfile=str(f) + '.check', doraise=True)\n"
                "from core.mc_delegation_runner import cli, runner, envelope, cost, commands, workspace, launch_env\n"
                "from core.mc_delegation_runner import dispatcher_adapter\n"
                # S1-D's modules in the same bundle: host.yaml, pending records, fakework, the version 2 adapters.
                "from core.mc_delegation_runner import host, journal, fakework\n"
                "assert fakework.parse_program('fakework/1\\ncheckpoint s1\\nresult ok')[0][0] == 'checkpoint'\n"
                "assert host.PRESEEDED_DO_NOT_RESUME[0].startswith('01a17dde')\n"
                "assert host.required_python(['worker'], 'door') == (3, 9)\n"
                "j = journal.Journal(root / 'probe.pending.jsonl'); j.note('wake', 'now', gap_s=1)\n"
                "assert j.entries()[0]['kind'] == 'wake' and runner.GapDetector(30).tick() is None\n"
                "assert runner.HostRuntime and dispatcher_adapter.StoreDispatcherV2 and 'fakework' in cost.UNIT_ENFORCERS\n"
                "assert 'fakework' not in cost.ENFORCERS and 'fakework' not in envelope.ACTORS\n"
                "assert cli.main(['version']) == 0\n"
                # S1-E: the launch contract in the same bundle: the policy file is copied with the package and read.
                "from core.mc_delegation_runner import launch\n"
                "import hashlib\n"
                "pol = root / 'core/mc_delegation_runner/launch_policy.json'\n"
                "assert launch_env.POLICY_DIGEST == 'sha256:' + hashlib.sha256(pol.read_bytes()).hexdigest()\n"
                "assert set(workspace.child_env()) <= set(launch_env.BASE_ALLOW) | {'GIT_TERMINAL_PROMPT'}\n"
                "assert commands.argv('claude-code', 'research', 'b', root)[0] == 'claude'\n"
                "h = root / 'h'; (h / '.fakecli').mkdir(parents=True)\n"
                "(h / '.fakecli/auth.json').write_text('{\"auth_mode\": \"plan\"}')\n"
                "assert launch.check_tool('fakecli', route_kind='subscription', home=str(h))['signin'] == 'present'\n"
                "(h / '.codex').mkdir(); (h / '.codex/config.toml').write_text('model = 1')\n"
                "(h / '.codex/auth.json').write_text('{\"auth_mode\": \"chatgpt\"}')\n"
                "try:\n"
                "    launch.check_tool('codex', route_kind='subscription', home=str(h))\n"
                "    raise SystemExit('a TOML file was not refused on 3.9')\n"
                "except launch.LaunchRefused as exc:\n"
                "    assert exc.code == 'key_config_unreadable'\n"
                "r = launch.record(start_path='runtime', tool='fakework', profile='unattended', route_name='fakework',\n"
                "                  binary_path='x', binary_digest='sha256:0', pinned_by='bundle', env_names=['PATH'],\n"
                "                  parent_names=['PATH', 'GH_TOKEN'], checks={}, at='now')\n"
                "assert r['removed'] == ['GH_TOKEN'] and r['policy']['sha256'] == launch_env.POLICY_DIGEST\n"
                "assert launch.TestCredentialStore({'k': 'v'}).read('test:k') == 'v'\n"
                "assert cost.FakeworkUnits().apply(['/x/fakecli', '--program', 'p'], {}, 1.0, 'usd')[0][-1] == 'usd'\n"
                # S1-F: the census, its OTLP writer, the Claude Code hook and fakework's spawn, in the same bundle;
                # fakework and the hook run as files (-I), loading the census beside them.
                "from core.mc_delegation_runner import census, otel, claude_hook\n"
                "import subprocess, json as _j\n"
                "f = census.CensusFile(root / 'census')\n"
                "e = f.append('census.start', census.start('r1', source='runtime.child', verified=True,\n"
                "                                          children='exposed'))\n"
                "assert f.batch() == [e] and f.acknowledge([{'event_id': e['event_id'], 'state': 'applied'}]) == 1\n"
                "assert not f.unsent() and f.retain() == []\n"
                "rows = f.rows(host_id='h', environment='dev')\n"
                "assert rows[0]['state'] == 'running' and runner.census_agent_id('t-g1') == 'runtime:t-g1'\n"
                "otel.write(root / 'otlp', rows, host_id='h', environment='dev')\n"
                "assert fakework.parse_program('fakework/1\\nspawn a role=x hold_s=0\\nresult ok')[0][0] == 'spawn'\n"
                "fw = root / 'core/mc_delegation_runner/fakework.py'\n"
                "r = subprocess.run([sys.executable, '-I', '-B', str(fw), '--program',\n"
                "                    'fakework/1\\nspawn a role=x hold_s=0\\nresult ok', '--channel', str(root / 'ch'),\n"
                "                    '--cap', '1', '--unit', 'test_units', '--census', str(root / 'c2'),\n"
                "                    '--agent', 'runtime:t-g1'], capture_output=True, text=True)\n"
                "assert r.returncode == 0 and len(census.CensusFile(root / 'c2').unsent()) == 2, r.stdout\n"
                "hk = root / 'core/mc_delegation_runner/claude_hook.py'\n"
                "r = subprocess.run([sys.executable, '-I', '-B', str(hk), '--census', str(root / 'c3'), '--start-path',\n"
                "                    'fallback', '--route', 'subscription'], capture_output=True, text=True,\n"
                "                   input=_j.dumps({'hook_event_name': 'SessionStart', 'session_id': 's-0123456789'}))\n"
                "assert r.returncode == 0 and r.stdout == '' and len(census.CensusFile(root / 'c3').unsent()) == 1\n"
                "from core.mc_delegation_dispatcher import door, store, relay\n"
                "s = store.DispatcherStore(lambda: None, principal='robert', environment='prod')\n"
                "door.HttpDispatcher(door.DOORS[0], 't' * 40, root)\n"
                "door.HttpDispatcherV2(door.DOORS[1], 't' * 40, root)\n"
                "a = store.Authority.load(root / 'core/mc_delegation_dispatcher/authority.prod.json')\n"
                # P1-a: the Mac's production worker reads its host values from this file on 3.9; only the authority
                # (EC2, 3.12) builds a store over it.
                "assert a.speaks_v2 and a.hosts.contact_interval_s == 30 and a.sweeper.gap_threshold_s == 60\n"
                "try:\n"
                "    store.DispatcherStore(lambda: None, principal='robert', environment='prod', authority=a)\n"
                "    raise SystemExit('a version 2 store was built on 3.9')\n"
                "except RuntimeError:\n"
                "    pass\n"
                "assert store.parse_at('2026-10-28T20:00:00.12+00:00').microsecond == 120000\n"
                "v2 = store.Authority.parse({'schema': store.AUTHORITY_SCHEMA, 'environment': 'dev',\n"
                "                            'protocols': [1, 2], 'lease_s': 60,\n"
                "                            'sweeper': {'sweep_s': 15, 'gap_threshold_s': 30}})\n"
                "try:\n"
                "    store.DispatcherStore(lambda: None, principal='robert', environment='dev', authority=v2)\n"
                "except RuntimeError as exc:\n"
                "    print(exc)\n"
                # S1-G: the snapshot's pure rules, state.json and the read path, in the same bundle on 3.9.
                "from core.mc_delegation_dispatcher import snapshot as snap\n"
                "import datetime as _dt, hashlib as _h\n"
                "now = _dt.datetime(2026, 10, 29, tzinfo=_dt.timezone.utc)\n"
                "doc = snap.build({'now': now, 'environment': 'dev', 'values': {'contact_timeout_s': 45,\n"
                "    'gap_threshold_s': 30, 'progress_timeout_s': {}, 'judgment': None}, 'items': [], 'card_items': [],\n"
                "    'events': [], 'runners': [], 'blocked': {}, 'suspended': [], 'grants': {}, 'liveness': {},\n"
                "    'judgment_day': None, 'codes': {}, 'agents': [], 'agents_unknown': None, 'authority': {}})\n"
                "assert doc['schema'] == 'minimoi.runtime.state.v1' and doc['authority']['sweeper_age_s'] is None\n"
                "snap.write_state_file(root / 'st', doc)\n"
                "assert snap.read_state_file(root / 'st' / 'state.json')['as_of'] == doc['as_of']\n"
                "rd = {'c': {'sha256': _h.sha256(b'x' * 40).hexdigest(), 'role': 'observer'}}\n"
                "assert snap.read_request({'Authorization': 'Bearer ' + 'x' * 40}, readers=rd, provide=lambda: doc)[0] == 200\n"
                "assert snap.legacy_items([]) == ([], [])\n"
                # S1-H: the authority service's module and the door client's reading of replies, in the same bundle;
                # the venv pin's digest is computable here too.
                "from core.mc_delegation_dispatcher import server\n"
                "assert server.answer(None, {'h': '0' * 64}, '', b'{}', 'application/json')[0] == 401\n"
                "assert issubclass(door.DoorUnreachable, OSError) and not issubclass(door.DoorRefused, OSError)\n"
                "assert host.packages_digest().startswith('sha256:')\n"
                "from core.mc_delegation_runner import witness\n"
                "import datetime as _d2\n"
                "wn = witness.Witness('h', 'e', witness.FileNotifier(root / 'wn.jsonl'), witness.Memory(root / 'wm.jsonl'), 45)\n"
                "wn.observe(50, _d2.datetime(2026, 10, 29, tzinfo=_d2.timezone.utc))\n"
                "assert len(witness.Memory(root / 'wm.jsonl').told) == 1\n"
                "print(sys.version_info[:2], 'ok')\n")
            out = subprocess.run([PY39, "-B", "-I", "-c", probe, str(bundle)], capture_output=True, text=True,
                                 timeout=60, cwd=tmp)
        self.assertEqual(out.returncode, 0, out.stderr[-2000:])
        lines = [x for x in out.stdout.split("\n") if not x.startswith('{"program"')]   # the version command's line
        self.assertEqual(lines[:2], ["authority_requires_python_3_10", "(3, 9) ok"])
