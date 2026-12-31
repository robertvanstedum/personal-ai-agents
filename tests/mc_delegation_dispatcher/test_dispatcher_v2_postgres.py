"""Protocol version 2 of the delegation dispatcher on a real PostgreSQL (host runtime spec v0.5 §3.2, §4, §8.3, §9):
the migration, version 1 on the migrated schema, host contact, claims under grant, route gate and reservation, the
reservation race (T11m), the route gate (T11b), the expired and revoked grant (T10), progress ordering, and DUP-3 and
DUP-4 at unit level. Opt-in: a disposable mc12_test_* database (tests/minimoi_actions/postgres_fixture_support.py)."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests" / "minimoi_actions"))

from postgres_fixture_support import DSN, PostgresFixture  # noqa: E402

from core import stop  # noqa: E402
from core.mc_delegation_dispatcher import production  # noqa: E402
from core.mc_delegation_dispatcher.store import (Authority, AuthorityRefused, DispatcherStore,  # noqa: E402
                                                 item_subject_digest, parse_at)
from core.minimoi_actions.grants import CapabilityRule, GrantDefinition, GrantStore  # noqa: E402

MIGRATIONS = ("core/mc_delegation_dispatcher/sql/001_delegations.sql",
              "core/mc_delegation_dispatcher/sql/002_host_runtime_v2.sql",
              "core/minimoi_actions/sql/004_action_receipts.sql",
              "core/minimoi_actions/sql/005_action_grants.sql")
TEST_VALUES = json.loads((Path(__file__).resolve().parent / "authority.test_values.json").read_text())
AUTH = Authority.parse(TEST_VALUES)
# A test catalogue: the delegation capability as a plain zero-spend grant (S1-C adds delegate.card).
GRANTS = GrantStore({"delegate.start_build": CapabilityRule(1, False, True)})
CAPS = ["repo:personal-ai-agents", "scope:research", "scope:build", "actor:fakework", "actor:claude-code",
        "host:mac-local"]
V1_CAPS = {"cost_enforced_actors": ["claude-code"], "scopes": ["research"], "repositories": ["personal-ai-agents"]}
DIGEST = "sha256:" + "c" * 64
BRIEF = "Run the fakework program."


def facts(host, **over):
    return {"host_id": host, "bundle_digest": DIGEST, "roles": ["authority", "worker", "witness"],
            "availability": "intermittent", "grace": 900, "last_gap_s": 0, "announced": "online", **over}


@unittest.skipUnless(DSN, "requires disposable MC_BINDING_TEST_DSN")
class DispatcherV2(PostgresFixture, unittest.TestCase):
    migrations = MIGRATIONS

    def setUp(self):
        with self.connect() as conn, conn.cursor() as cur:
            cur.execute("""TRUNCATE guild.mc_delegations, guild.mc_delegation_runners, guild.mc_delegation_events,
                guild.mc_delegation_reservations, guild.mc_action_grant_consumptions, guild.mc_action_grants,
                guild.mc_action_events, guild.mc_action_receipts CASCADE""")
        self.store = self.make_store(AUTH)
        self.n, self.grant_of = 0, {}

    def make_store(self, authority):
        return DispatcherStore(self.connect, principal="robert", environment="dev", authority=authority, grants=GRANTS)

    # ── helpers ──
    def sql(self, query, args=()):
        from psycopg2.extras import RealDictCursor
        with self.connect() as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(query, args)
            return cur.fetchall() if cur.description else None

    def db_now(self):
        return self.sql("SELECT clock_timestamp() AS now")[0]["now"]

    def grant(self, *digests, ops=1, seconds=600, work_id=None):
        """An owner's grant for the work whose subject digests it names (R4.3-b's owner path, as a test identity)."""
        gid = str(uuid4())
        with self.connect() as conn:
            GRANTS.issue(conn, GrantDefinition(gid, "robert", "dev", "conversation", ("owner-turn",), ("mc",), "policy",
                                               "delegate.start_build", 1, tuple(digests), ops,
                                               self.db_now() + timedelta(seconds=seconds), work_id=work_id))
        return gid

    @staticmethod
    def subject(route="fakework", amount=1.5, actor="fakework", scope="build", caps=(), arts=()):
        return item_subject_digest(actor=actor, scope=scope, repository="personal-ai-agents", ref="a" * 40,
                                   brief=BRIEF, route=route, amount=amount, required_capabilities=list(caps),
                                   input_artifacts=list(arts))

    def beat(self, runner="mac-a", host=None, **over):
        return self.store.heartbeat(runner, "online", CAPS, protocol=2, facts=facts(host or runner, **over))

    def item(self, route="fakework", amount=1.5, *, grant=True, actor="fakework", scope="build", caps=(), arts=(),
             job=None, seconds=600):
        """Admit an item; by default under its own one-operation grant for exactly this work."""
        self.n += 1
        job = job or f"job-{self.n}"
        gid = self.grant(self.subject(route, amount, actor, scope, caps, arts), seconds=seconds) if grant is True \
            else (grant or None)
        self.grant_of[job] = gid
        self.assertEqual(self.store.enqueue(
            job_id=job, actor=actor, scope=scope, repository="personal-ai-agents", ref="a" * 40,
            brief=BRIEF, cost_cap_usd=1.0, deadline_s=600, route=route, amount=amount, grant_id=gid,
            required_capabilities=list(caps), input_artifacts=list(arts)), "accepted")
        time.sleep(0.002)                                          # distinct created_at, so "oldest" is well defined
        return job

    def row(self, job):
        return self.store.by_job(job)

    def claim(self, runner="mac-a", caps=CAPS):
        return self.store.claim(runner, caps, protocol=2)

    def events(self, kind=None, item=None):
        rows = self.sql("SELECT * FROM guild.mc_delegation_events ORDER BY seq")
        return [r for r in rows if (kind is None or r["kind"] == kind)
                and (item is None or str(r["item_id"]) == str(item))]

    def day_rows(self, route="fakework"):
        return self.sql("SELECT * FROM guild.mc_delegation_reservations WHERE route=%s ORDER BY day", (route,))

    def progress(self, env, at, *, runner="mac-a", event_id=None, phase="executing", checkpoint=None):
        return self.store.progress(env["request_id"], env["generation"], phase, protocol=2, runner_id=runner,
                                   event_id=event_id or str(uuid4()), at=at.isoformat(), checkpoint=checkpoint)

    def result(self, env, *, runner="mac-a", event_id=None, status="completed", route="fakework", amount=1.0,
               unit="test_units", stopped=True, at=None, generation=None):
        return self.store.result(env["request_id"], env["generation"] if generation is None else generation,
                                 event_id=event_id or str(uuid4()), status=status, artifacts=[], detail={},
                                 output_text="done", protocol=2, runner_id=runner,
                                 at=(at or self.db_now()).isoformat(), route=route,
                                 usage={"amount": amount, "unit": unit, "children_stopped": stopped})

    def race(self, *runners):
        """Each runner claims at the same instant, on its own connection."""
        barrier = threading.Barrier(len(runners))

        def go(r):
            barrier.wait()
            return self.claim(r)
        with ThreadPoolExecutor(len(runners)) as pool:
            return list(pool.map(go, runners))

    # ── stop (cube slice 7) ──
    def test_a_stop_hands_out_nothing_new_and_ends_what_runs_but_a_lost_file_ends_nothing(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.dict(os.environ, {stop.FILE: folder + "/stops.json"}):
            path = os.environ[stop.FILE]
            stop.create(path)
            self.beat()
            first = self.item()
            self.item()
            running = self.claim()["envelope"]
            self.assertEqual(running["request_id"], str(self.row(first)["request_id"]))
            asked = lambda: self.store.cancel_requested(running["request_id"], running["generation"], protocol=2)  # noqa: E731
            self.assertFalse(asked())
            for kind, ident in (("installation", ""), ("seat", "mac-a")):
                stop.put(path, kind, ident, "owner")
                self.assertIsNone(self.claim())
                holds = [f"{running['request_id']}:{running['generation']}"]
                self.assertEqual(self.store.claim("mac-a", CAPS, protocol=2, claim_id=str(uuid4()), held=holds),
                                 {"state": "refused", "code": "stopped_" + kind})
                self.assertTrue(asked())
                stop.lift(path, kind, ident, "owner")
            stop.put(path, "work", first, "owner")
            self.assertTrue(asked())
            stop.lift(path, "work", first, "owner")
            os.remove(path)
            self.assertIsNone(self.claim())                                   # nothing new on a guess
            self.assertFalse(asked())                                         # and nothing killed on one

    def test_while_a_restored_database_is_not_confirmed_queued_work_waits_and_running_work_is_not_killed(self):
        from core.cube import restore
        with tempfile.TemporaryDirectory() as folder:
            self.beat()
            job, closed = self.item(), mock.patch.dict(os.environ, {restore.FILE: folder + "/witness.json"})   # no such file: not confirmed
            with closed:
                self.assertIsNone(self.claim())
                self.assertEqual(self.row(job)["state"], "queued")
            running = self.claim()["envelope"]                                # confirmed: the same item goes out
            self.assertEqual(running["request_id"], str(self.row(job)["request_id"]))
            with closed:
                self.assertFalse(self.store.cancel_requested(running["request_id"], running["generation"], protocol=2))
                self.assertFalse(self.store.renew(running["request_id"], running["generation"], protocol=2, runner_id="mac-a"))
                self.assertNotIn(self.row(job)["state"], ("cancelled", "refused", "interrupted", "expired"))
            self.assertTrue(self.store.renew(running["request_id"], running["generation"], protocol=2, runner_id="mac-a"))

    def halted(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        env = mock.patch.dict(os.environ, {stop.FILE: folder.name + "/stops.json"})
        env.start()
        self.addCleanup(env.stop)
        stop.create(os.environ[stop.FILE])
        return os.environ[stop.FILE]

    def test_a_stopped_item_is_never_handed_out_and_never_stands_before_other_work(self):
        path = self.halted()
        self.beat()
        jobs = [self.item() for _ in range(3)]
        stop.put(path, "work", jobs[0], "owner")
        stop.put(path, "work", str(self.row(jobs[1])["request_id"]), "owner")          # by either name
        self.assertEqual(self.claim()["envelope"]["work_id"], jobs[2])
        self.assertEqual([self.row(j)["state"] for j in jobs], ["queued", "queued", "claimed"])
        self.assertIsNone(self.row(jobs[0])["runner_id"])

    def test_an_item_stopped_after_it_was_picked_is_not_admitted_and_its_grant_is_untouched(self):
        path = self.halted()
        self.beat()
        job = self.item()
        stop.put(path, "work", job, "owner")
        with mock.patch.object(stop, "named", return_value=([], [])):                  # the scan read the file just before
            self.assertIsNone(self.claim())
        self.assertEqual(self.row(job)["state"], "queued")
        stop.lift(path, "work", job, "owner")
        self.assertEqual(self.claim()["envelope"]["work_id"], job)

    def test_a_stopped_agent_leaves_the_others_working(self):
        path = self.halted()
        self.beat()
        self.item()
        stop.put(path, "seat", "fakework", "owner")
        self.assertIsNone(self.claim())
        stop.lift(path, "seat", "fakework", "owner")
        self.assertIsNotNone(self.claim())

    def test_version_1_leaves_out_a_stopped_job_and_takes_the_next(self):
        path = self.halted()
        store = DispatcherStore(self.connect, principal="robert", environment="dev")
        for n in (1, 2, 3):
            self.assertEqual(store.enqueue(job_id=f"old-{n}", actor="claude-code", scope="research",
                                           repository="personal-ai-agents", ref="a" * 40, brief=BRIEF, cost_cap_usd=1.0,
                                           deadline_s=600), "accepted")
            time.sleep(0.002)
        stop.put(path, "work", "old-1", "owner")
        self.assertEqual(store.claim("mac-old", V1_CAPS)["work_id"], "old-2")
        stop.put(path, "seat", "claude-code", "owner")
        self.assertIsNone(store.claim("mac-old", V1_CAPS))
        stop.lift(path, "seat", "claude-code", "owner")
        stop.put(path, "seat", "mac-old", "owner")
        self.assertIsNone(store.claim("mac-old", V1_CAPS))

    def test_a_claim_asked_again_under_a_stop_answers_the_same_and_reconciling_ends_the_item(self):
        path = self.halted()
        self.beat()
        job, claim_id = self.item(), str(uuid4())
        first = self.store.claim("mac-a", CAPS, protocol=2, claim_id=claim_id, held=[])
        stop.put(path, "work", job, "owner")
        again = self.store.claim("mac-a", CAPS, protocol=2, claim_id=claim_id, held=[])
        self.assertEqual((again["state"], again["replayed"], again["envelope"]), ("claimed", True, first["envelope"]))
        env = first["envelope"]                             # a replay is adopted and reconciled, never launched
        answer = self.store.reconcile("mac-a", env["request_id"], env["generation"], {"child": "stopped", "checkpoint": None}, [])
        self.assertEqual((answer["answer"], answer["code"]), ("stop", "stopped_work"))

    # ── the migration ──
    def test_migration_is_additive_and_idempotent(self):
        """001 then 002 into a scratch schema with a version 1 row in it; then both again, twice: nothing changes."""
        texts = [(ROOT / m).read_text().replace("guild.", "mig_check.") for m in MIGRATIONS[:2]]
        shape = """SELECT
            (SELECT json_agg(x ORDER BY x) FROM (SELECT table_name || '.' || column_name || ':' || data_type || ':'
               || is_nullable || ':' || coalesce(column_default, '') AS x FROM information_schema.columns
               WHERE table_schema='mig_check') c) AS columns,
            (SELECT json_agg(x ORDER BY x) FROM (SELECT conrelid::regclass::text || '.' || conname || ':'
               || pg_get_constraintdef(oid) AS x FROM pg_constraint WHERE connamespace='mig_check'::regnamespace) k)
               AS constraints,
            (SELECT json_agg(indexdef ORDER BY indexdef) FROM pg_indexes WHERE schemaname='mig_check') AS indexes"""
        try:
            with self.connect() as conn, conn.cursor() as cur:
                cur.execute("DROP SCHEMA IF EXISTS mig_check CASCADE; CREATE SCHEMA mig_check")
                cur.execute(texts[0])
                cur.execute("""INSERT INTO mig_check.mc_delegations (request_id, job_id, principal_id, environment, actor,
                    scope, repository, ref, brief, cost_cap_usd, deadline, state)
                    VALUES (gen_random_uuid(), 'old-job', 'robert', 'dev', 'codex', 'research', 'r', 'ref', 'b', 2,
                            clock_timestamp(), 'completed')""")
                cur.execute("INSERT INTO mig_check.mc_delegation_runners (runner_id, state, capabilities) VALUES ('m','online','{}')")
                cur.execute(texts[1])
                cur.execute(shape)
                first = cur.fetchone()
                for _ in range(2):
                    cur.execute(texts[0])
                    cur.execute(texts[1])
                cur.execute(shape)
                self.assertEqual(cur.fetchone(), first)
                cur.execute("SELECT state, route, required_capabilities, input_artifacts FROM mig_check.mc_delegations")
                self.assertEqual(cur.fetchone(), ("completed", None, [], []))
                cur.execute("SELECT protocol, host_id FROM mig_check.mc_delegation_runners")
                self.assertEqual(cur.fetchone(), (1, None))
                defs = " ".join(first[1])
                for name in ("'proposed'", "'lapsed'", "'paused'", "'unknown'", "'expired'", "'fakework'"):
                    self.assertIn(name, defs)
                # One state check and one actor check, not an old narrow one left beside the new.
                self.assertEqual(sum("state = ANY" in d for d in first[1]), 1)
                self.assertEqual(sum("actor = ANY" in d for d in first[1]), 1)
        finally:
            with self.connect() as conn, conn.cursor() as cur:
                cur.execute("DROP SCHEMA IF EXISTS mig_check CASCADE")

    def test_migration_002_waits_at_most_its_lock_timeout_and_then_changes_nothing(self):
        """Codex part 2: adding queue_seq rewrites the table under an exclusive lock, and 002 set no lock_timeout, so it
        could wait behind a long reader for ever while every new query queued behind it. Now it waits at most 5 s,
        then everything rolls back. (Before the fix this test ends on its own 20 s statement_timeout instead.)"""
        import psycopg2
        texts = [(ROOT / m).read_text().replace("guild.", "mig_lock.") for m in MIGRATIONS[:2]]
        holder = self.connect()
        try:
            with self.connect() as conn, conn.cursor() as cur:
                cur.execute("DROP SCHEMA IF EXISTS mig_lock CASCADE; CREATE SCHEMA mig_lock")
                cur.execute(texts[0])
            with holder.cursor() as cur:                              # a long reader, its transaction left open
                cur.execute("SELECT count(*) FROM mig_lock.mc_delegations")
            conn = self.connect()
            try:
                with conn.cursor() as cur:
                    # The fixture's own sessions carry lock_timeout 3 s: off here, so only 002's own bound applies.
                    cur.execute("SET lock_timeout = 0")
                    cur.execute("SET statement_timeout = '20s'")
                    started = time.monotonic()
                    with self.assertRaises(psycopg2.Error) as got:
                        cur.execute(texts[1])
                    waited = time.monotonic() - started
                conn.rollback()
            finally:
                conn.close()
            self.assertEqual(got.exception.pgcode, "55P03", got.exception.pgerror)   # lock_not_available
            self.assertLess(waited, 15)
            holder.rollback()
            with self.connect() as conn2, conn2.cursor() as cur:       # rolled back whole: not one column added
                cur.execute("""SELECT count(*) FROM information_schema.columns WHERE table_schema='mig_lock'
                    AND table_name='mc_delegations' AND column_name IN ('queue_seq', 'route', 'card_id')""")
                self.assertEqual(cur.fetchone()[0], 0)
                cur.execute(texts[1])                                  # nothing in the way: it applies
                cur.execute(texts[1])                                  # and again: idempotent
                cur.execute("""SELECT count(*) FROM information_schema.columns WHERE table_schema='mig_lock'
                    AND table_name='mc_delegations' AND column_name='queue_seq'""")
                self.assertEqual(cur.fetchone()[0], 1)
        finally:
            holder.close()
            with self.connect() as conn, conn.cursor() as cur:
                cur.execute("DROP SCHEMA IF EXISTS mig_lock CASCADE")

    # ── version 1 on the migrated schema ──
    def test_version_1_keeps_its_meaning_on_the_migrated_schema(self):
        for authority in (None, AUTH, Authority.load(ROOT / "core/mc_delegation_dispatcher/authority.prod.json")):
            self.setUp()
            store = DispatcherStore(self.connect, principal="robert",
                                    environment="prod" if authority is not None and authority.environment == "prod"
                                    else "dev", authority=authority,
                                    grants=GRANTS if authority is AUTH else None if authority is None
                                    else production.grant_store(authority))       # P1-a: the prod file is v2
            if authority is AUTH:
                self.beat()
                self.item("anthropic.api", 3.0, actor="claude-code", scope="research")   # one a v1 runner could match
            self.assertEqual(store.enqueue(job_id="v1-job", actor="claude-code", scope="research",
                                           repository="personal-ai-agents", ref="a" * 40, brief="Research.",
                                           cost_cap_usd=2.0, deadline_s=600), "accepted")
            store.heartbeat("mac-1", "online", V1_CAPS)
            env = store.claim("mac-1", V1_CAPS)
            self.assertEqual((env["work_id"], env["generation"], env["input_artifacts"]), ("v1-job", 1, []))
            store.progress(env["request_id"], 1, "executing")
            self.assertFalse(store.cancel_requested(env["request_id"], 1))
            self.assertTrue(store.renew(env["request_id"], 1))
            eid = str(uuid4())
            self.assertEqual(store.result(env["request_id"], 1, event_id=eid, status="completed", artifacts=[],
                                          detail={}, output_text="answer"), {"state": "accepted", "event_id": eid})
            # Version 1 is idempotent by event id, as today: another body under that id changes nothing (R3.2-d).
            self.assertEqual(store.result(env["request_id"], 1, event_id=eid, status="failed",
                                          artifacts=[{"kind": "output"}], detail={"exit_code": 9},
                                          output_text="else"), {"state": "already_applied", "event_id": eid})
            row = store.by_job("v1-job")
            self.assertEqual((row["state"], row["route"], row["reservation"], row["output_text"]),
                             ("completed", None, None, "answer"))
            self.assertEqual(self.sql("SELECT protocol FROM guild.mc_delegation_runners WHERE runner_id='mac-1'"),
                             [{"protocol": 1}])
            self.assertEqual(self.events(item=env["request_id"]), [])            # version 1 writes no audit
            if authority is AUTH:
                self.assertEqual(self.row("job-1")["state"], "queued")         # the version 2 item was never touched

    def test_a_version_1_claim_without_the_configuration_cannot_take_a_version_2_item(self):
        import psycopg2
        self.beat()
        self.item("anthropic.api", 3.0, actor="claude-code", scope="research")
        plain = DispatcherStore(self.connect, principal="robert", environment="dev")
        with self.assertRaises(psycopg2.errors.CheckViolation):              # mc_delegations_v2_owned_reserved
            plain.claim("mac-1", V1_CAPS)
        self.assertEqual((self.row("job-1")["state"], self.row("job-1")["generation"]), ("queued", 0))

    def test_version_1_and_version_2_never_act_on_each_others_items(self):
        self.beat()
        self.item()
        env = self.claim()
        rid = env["envelope"]["request_id"]
        self.assertFalse(self.store.renew(rid, 1))
        self.assertFalse(self.store.cancel_requested(rid, 1))
        self.store.progress(rid, 1, "executing")
        self.assertIsNone(self.row("job-1")["progress_phase"])
        self.assertEqual(self.store.result(rid, 1, event_id=str(uuid4()), status="refused", artifacts=[], detail={})["code"],
                         "protocol_mismatch")
        self.store.enqueue(job_id="v1-job", actor="claude-code", scope="research", repository="personal-ai-agents",
                           ref="a" * 40, brief="Research.", cost_cap_usd=2.0, deadline_s=600)
        v1 = self.store.claim("mac-1", V1_CAPS)
        self.assertEqual(self.store.renew(v1["request_id"], 1, protocol=2, runner_id="mac-1"), False)
        self.assertEqual(self.result({"request_id": v1["request_id"], "generation": 1}, runner="mac-1")["code"],
                         "protocol_mismatch")

    # ── heartbeat ──
    def test_heartbeat_records_contact_and_audits_only_a_change_of_facts(self):
        self.assertEqual(self.beat(), {"state": "recorded"})
        first = self.sql("SELECT * FROM guild.mc_delegation_runners")[0]
        self.assertEqual((first["host_id"], first["protocol"], first["environment"], first["roles"], first["announced"],
                          first["unreachable_grace_s"], first["expected_availability"], first["bundle_digest"]),
                         ("mac-a", 2, "dev", ["authority", "worker", "witness"], "online", 900, "intermittent", DIGEST))
        self.beat()
        second = self.sql("SELECT * FROM guild.mc_delegation_runners")[0]
        self.assertGreater(second["seen_at"], first["seen_at"])                # the host's last contact
        self.assertEqual(second["announced_at"], first["announced_at"])
        self.assertEqual(len(self.events("host.facts")), 1)
        self.beat(announced="stopping", last_gap_s=612.5)
        third = self.sql("SELECT * FROM guild.mc_delegation_runners")[0]
        self.assertGreater(third["announced_at"], first["announced_at"])
        [_, change] = self.events("host.facts")
        self.assertEqual((change["host_id"], change["source"], change["body"]["changed"]),
                         ("mac-a", "host", ["announced", "last_gap_s"]))
        with self.assertRaisesRegex(AuthorityRefused, "runner_host_mismatch"):     # an owner id is never taken over
            self.beat("mac-a", host="staging-1")

    def test_a_host_without_current_facts_gets_nothing(self):
        self.item()
        self.assertIsNone(self.claim())                                         # never in contact
        self.beat(announced="stopping")
        self.assertIsNone(self.claim())
        self.beat(roles=["witness"])
        self.assertIsNone(self.claim())
        self.beat()
        self.store.heartbeat("mac-a", "online", V1_CAPS)                         # it last spoke version 1
        self.assertIsNone(self.claim())
        self.beat()
        self.assertIsNotNone(self.claim())

    # ── claim ──
    def test_claim_matches_capabilities_reserves_and_returns_inputs_by_digest(self):
        self.beat()
        arts = [{"ref": "build-output.patch", "sha256": "e" * 64}]
        self.item(caps=["host:always-on"])
        self.item(caps=["host:mac-local"], arts=arts)
        claimed = self.claim()
        self.assertEqual(claimed["envelope"]["work_id"], "job-2")              # job-1 needs a host this is not
        self.assertEqual(claimed["envelope"]["input_artifacts"], arts)
        self.assertEqual((claimed["route"], claimed["unit"], claimed["reserved"], claimed["envelope"]["actor"]),
                         ("fakework", "test_units", 1.5, "fakework"))
        row = self.row("job-2")
        self.assertEqual((row["state"], row["generation"], row["runner_id"]), ("claimed", 1, "mac-a"))
        self.assertEqual({k: row["reservation"][k] for k in ("reserved", "unit", "generation")},
                         {"reserved": 1.5, "unit": "test_units", "generation": 1})
        self.assertIn("picked_up_at", row["facts"])
        lease_s = (row["lease_until"] - row["heartbeat_at"]).total_seconds()
        self.assertAlmostEqual(lease_s, 60, delta=1)                           # the test lease
        [day] = self.day_rows()
        self.assertEqual((float(day["reserved"]), float(day["observed"]), day["unit"], float(day["cap"])),
                         (1.5, 0.0, "test_units", 2.0))
        [ev] = self.events("item.claimed")
        self.assertEqual((ev["host_id"], ev["generation"], ev["schema"], ev["source"]),
                         ("mac-a", 1, "minimoi.runtime.event.v1", "authority"))
        self.assertEqual(self.row("job-1")["state"], "queued")
        self.item(amount=0.5)                                                   # a host that cannot run fakework
        self.assertIsNone(self.claim(caps=[c for c in CAPS if c != "actor:fakework"]))
        self.assertEqual((self.row("job-3")["state"], self.row("job-3")["reservation"]), ("queued", {"requested": 0.5}))

    def test_the_oldest_item_is_the_first_written_even_when_the_database_clock_steps_back(self):
        """R3.2-a: a claim takes the oldest queued row, in the order the rows were written. A database clock stepped
        back between two writes (the Mac's Colima VM has its clock stepped back about 0.1 s every 10 s or so) dates the
        later row earlier. created_at is set here as such a step dates it; the queue keeps the written order."""
        self.beat()
        first, second = self.item(amount=0.5), self.item(amount=0.5)
        self.sql("""UPDATE guild.mc_delegations SET created_at = (SELECT created_at FROM guild.mc_delegations
                    WHERE job_id=%s) - interval '110 milliseconds' WHERE job_id=%s""", (first, second))
        self.assertLess(self.row(second)["created_at"], self.row(first)["created_at"])      # the clock stepped back
        self.assertEqual([self.claim()["envelope"]["work_id"] for _ in range(2)], [first, second])

    def test_a_host_with_unreconciled_items_gets_nothing(self):
        self.beat()
        self.beat("mac-b")
        self.item(amount=0.5)
        env = self.claim()
        self.item(amount=0.5)
        self.sql("UPDATE guild.mc_delegations SET lease_until = clock_timestamp() - interval '1 second' WHERE job_id='job-1'")
        self.assertIsNone(self.claim())                                         # its own lapsed claim comes first
        self.assertIsNone(self.claim())
        [withheld] = self.events("host.claim_withheld")                         # recorded once, not every poll
        self.assertEqual(withheld["body"]["items"], [f"{env['envelope']['request_id']}:1"])
        self.assertEqual(self.claim("mac-b")["envelope"]["work_id"], "job-2")   # another host is not held back
        for state, blocks in (("paused", True), ("lapsed", True), ("unknown", False)):
            self.sql("UPDATE guild.mc_delegations SET state=%s WHERE job_id='job-1'", (state,))
            self.item(amount=0.5, job=f"after-{state}")
            self.assertEqual(self.claim() is None, blocks, state)

    # ── the route gate (T11b) ──
    def test_route_gate_t11b(self):
        self.beat()
        self.item(route="fakework.subscription")
        self.item(route="anthropic.api", amount=3.0, actor="claude-code")
        self.item(route="fakework")
        claimed = self.claim()
        self.assertEqual(claimed["envelope"]["work_id"], "job-3")               # the fakework item runs
        sub, api = self.row("job-1"), self.row("job-2")
        self.assertEqual((sub["state"], sub["result_detail"], sub["generation"]),
                         ("refused", {"code": "route_supervised_only", "reason": "route_configured"}, 0))
        self.assertEqual((api["state"], api["result_detail"], api["generation"]),
                         ("refused", {"code": "route_supervised_only", "reason": "closure_pending"}, 0))
        self.assertEqual(len(self.events("item.refused")), 2)
        self.assertEqual(self.day_rows("anthropic.api"), [])                   # nothing reserved for a refused item
        # A result on a route other than the reserved one is refused, and nothing is settled.
        env = {"request_id": claimed["envelope"]["request_id"], "generation": 1}
        self.assertEqual(self.result(env, route="fakework.api", unit="usd")["code"], "route_mismatch")
        self.assertEqual(self.result(env, unit="usd")["code"], "unit_mismatch")
        self.assertEqual((self.row("job-3")["state"], float(self.day_rows()[0]["reserved"])), ("claimed", 1.5))
        self.assertEqual(self.result(env)["state"], "accepted")
        # Launch closure alone no longer admits an arbitrary paid USD route.
        verified = self.make_store(Authority.parse({**TEST_VALUES, "launch_closure": "verified"}))
        self.store = verified
        self.item(route="anthropic.api", amount=3.0, actor="claude-code")
        self.assertIsNone(self.claim())
        self.assertEqual(self.row("job-4")["result_detail"]["code"], "paid_route_not_allowed")

    # ── reservations: T11m, units ──
    def test_reservation_race_t11m(self):
        for round_ in range(3):
            self.setUp()
            self.beat("mac-a")
            self.beat("mac-b")
            self.item()
            self.item()
            outcomes = self.race("mac-a", "mac-b")
            self.assertEqual(sum(o is not None for o in outcomes), 1, f"round {round_}: {outcomes}")
            self.claim("mac-a")
            self.claim("mac-b")
            states = sorted((self.row(j)["state"], (self.row(j)["reservation"] or {}).get("held")) for j in ("job-1", "job-2"))
            self.assertEqual(states, [("claimed", None), ("queued", "reservation_cap")])
            self.assertEqual(float(self.day_rows()[0]["reserved"]), 1.5)
        # The admitted item reports usage unknown: the route closes until a recorded resolution.
        claimed = next(j for j in ("job-1", "job-2") if self.row(j)["state"] == "claimed")
        waiting = "job-2" if claimed == "job-1" else "job-1"
        row = self.row(claimed)
        env = {"request_id": str(row["request_id"]), "generation": row["generation"]}
        self.assertEqual(self.result(env, runner=row["runner_id"], amount=None)["state"], "accepted")
        self.assertEqual(self.row(claimed)["reservation"]["state"], "usage_unknown")
        self.assertEqual(float(self.day_rows()[0]["reserved"]), 1.5)          # unknown is never counted as zero
        small = self.item(amount=0.1)
        self.assertIsNone(self.claim("mac-a"))
        self.assertEqual(self.row(small)["reservation"]["held"], "usage_unknown")
        with self.assertRaises(AuthorityRefused):
            self.store.resolve_usage_hold("fakework", note=" ", by="robert")
        self.assertTrue(self.store.resolve_usage_hold("fakework", note="Reconciled against the fakework log.", by="robert"))
        self.assertFalse(self.store.resolve_usage_hold("fakework", note="again", by="robert"))
        [resolved] = self.events("reservation.hold_resolved")
        self.assertEqual((resolved["source"], resolved["body"]["by"], resolved["body"]["holds"][0]["items"][0]["item_id"]),
                         ("owner", "robert", env["request_id"]))
        self.assertEqual(self.claim("mac-a")["envelope"]["work_id"], small)  # 1.5 still held + 0.1 fits under 2.0
        self.assertEqual(self.row(waiting)["reservation"]["held"], "reservation_cap")

    def test_concurrent_claims_across_many_grants_neither_deadlock_nor_overspend(self):
        hosts = [f"mac-{c}" for c in "abcd"]
        for h in hosts:
            self.beat(h)
        for _ in range(8):
            self.item()                                                         # each under its own grant
        got = []
        for _ in range(3):
            got.extend(o for o in self.race(*hosts) if o is not None)           # any lock wait error fails here
        self.assertEqual(len(got), 1)
        held = [self.row(f"job-{i}")["reservation"].get("held") for i in range(1, 9)]
        self.assertEqual(sorted(h or "" for h in held), [""] + ["reservation_cap"] * 7)
        self.assertEqual(float(self.day_rows()[0]["reserved"]), 1.5)

    def test_units_are_never_summed(self):
        values={**TEST_VALUES,"routes":{**TEST_VALUES["routes"],"fakework.api":{
            **TEST_VALUES["routes"]["fakework.api"],"unit":"usd_notional"}}}
        self.store=self.make_store(Authority.parse(values))
        self.beat()
        self.item(route="fakework", amount=1.5)
        self.item(route="fakework.api", amount=3.0)
        self.assertEqual(self.claim()["unit"], "test_units")
        self.assertEqual(self.claim()["unit"], "usd_notional")
        rows = {r["route"]: r for r in self.sql("SELECT * FROM guild.mc_delegation_reservations")}
        self.assertEqual({k: (r["unit"], float(r["reserved"])) for k, r in rows.items()},
                         {"fakework": ("test_units", 1.5), "fakework.api": ("usd_notional", 3.0)})
        # The route's unit changes mid-day: the day's row keeps its unit, and nothing is added to it.
        changed = {**values, "routes": {**values["routes"],
                                             "fakework": {"unit": "usd_notional", "actors": ["fakework"], "per_day": 10.0,
                                                          "per_item": 3.0, "supervised_only": False}}}
        self.store = self.make_store(Authority.parse(changed))
        self.item(route="fakework", amount=0.1)
        self.assertIsNone(self.claim())
        self.assertEqual(self.row("job-3")["reservation"]["held"], "route_unit_changed")
        self.assertEqual(float(self.day_rows()[0]["reserved"]), 1.5)

    def test_result_settles_and_a_cancelled_item_keeps_its_reservation_until_its_children_stop(self):
        self.beat()
        self.item(amount=0.5)
        self.item(amount=0.5)
        a, b = self.claim(), self.claim()
        a = {"request_id": a["envelope"]["request_id"], "generation": 1}
        b = {"request_id": b["envelope"]["request_id"], "generation": 1}
        self.assertEqual(self.result(a, amount=0.25)["state"], "accepted")
        row = self.row("job-1")
        self.assertEqual((row["reservation"]["state"], row["reservation"]["observed"]), ("settled", 0.25))
        self.assertTrue({"reported_at", "released_at"} <= set(row["facts"]))
        day = self.day_rows()[0]
        self.assertEqual((float(day["reserved"]), float(day["observed"])), (0.5, 0.25))
        self.assertEqual(self.store.stop("job-2"), "requested")
        self.assertEqual(self.result(b, amount=0.1, stopped=False)["state"], "accepted")
        row = self.row("job-2")
        self.assertEqual((row["state"], row["reservation"]["state"], row["reservation"]["kept"]),
                         ("cancelled", "kept", "children_unconfirmed"))       # Stop was pressed; children unconfirmed
        self.assertNotIn("released_at", row["facts"])
        day = self.day_rows()[0]
        self.assertEqual((float(day["reserved"]), float(day["observed"])), (0.5, 0.25))   # still reserved
        self.assertEqual([e["kind"] for e in self.events(item=b["request_id"])],
                         ["item.queued", "item.claimed", "item.cancel_requested", "result.accepted", "reservation.kept"])

    # ── grants: admission (R4.3-c) and T10 ──
    def test_admission_uses_one_grant_operation_per_item(self):
        self.beat()
        gid = self.grant(self.subject(), ops=1)
        self.item(grant=gid)
        self.item(grant=gid)                                                    # the same work, the same grant
        self.assertEqual([(self.row(j)["state"], (self.row(j)["result_detail"] or {}).get("code"))
                          for j in ("job-1", "job-2")], [("queued", None), ("proposed", "grant_exhausted")])
        three = self.grant(self.subject(amount=0.25), ops=3)
        for _ in range(4):
            self.item(amount=0.25, grant=three)
        self.assertEqual([self.row(f"job-{i}")["state"] for i in range(3, 7)], ["queued"] * 3 + ["proposed"])
        consumed = {r["grant_id"]: r["consumed_operations"]
                    for r in self.sql("SELECT grant_id::text, consumed_operations FROM guild.mc_action_grants")}
        self.assertEqual(consumed, {gid: 1, three: 3})
        claimed = [self.claim() for _ in range(5)]                             # a claim rechecks, never uses again
        self.assertEqual(sum(c is not None for c in claimed), 3)               # 1.5 + 0.25 + 0.25 fill today's 2.0
        consumed = {r["grant_id"]: r["consumed_operations"]
                    for r in self.sql("SELECT grant_id::text, consumed_operations FROM guild.mc_action_grants")}
        self.assertEqual(consumed, {gid: 1, three: 3})
        self.assertEqual(self.store.enqueue(
            job_id="job-3", actor="fakework", scope="build", repository="personal-ai-agents", ref="a" * 40,
            brief="Run the fakework program.", cost_cap_usd=1.0, deadline_s=600, route="fakework", amount=0.25,
            grant_id=three), "duplicate")                                       # a retry uses nothing
        self.assertEqual(len(self.events("item.queued")), 4)

    def test_admission_writes_proposed_with_the_reason(self):
        revoked = self.grant(self.subject())
        with self.connect() as conn:
            GRANTS.revoke(conn, "robert", "dev", revoked)
        self.item(grant=revoked)
        self.item(grant=str(uuid4()))                                            # names no grant that exists
        self.item(grant=self.grant(self.subject(), work_id="another-card"))
        self.item(grant=False)                                                   # no grant at all
        self.item(grant=self.grant("d" * 64))                                    # a grant for other work
        self.item(grant=self.grant(self.subject(), work_id="job-6"), job="job-6")
        got = {j: (self.row(j)["state"], (self.row(j)["result_detail"] or {}).get("code"))
               for j in ("job-1", "job-2", "job-3", "job-4", "job-5", "job-6")}
        self.assertEqual(got, {"job-1": ("proposed", "grant_revoked"), "job-2": ("proposed", "grant_not_found"),
                               "job-3": ("proposed", "grant_context_mismatch"), "job-4": ("proposed", "grant_missing"),
                               "job-5": ("proposed", "grant_effect_not_covered"), "job-6": ("queued", None)})
        self.assertEqual([e["body"]["code"] for e in self.events("item.proposed")],
                         ["grant_revoked", "grant_not_found", "grant_context_mismatch", "grant_missing",
                          "grant_effect_not_covered"])

    def test_an_expired_grant_ends_the_item_expired_never_claimed_w_exp(self):
        self.beat()
        self.item(seconds=1)                                                     # admitted while the grant is current
        self.assertEqual(self.row("job-1")["state"], "queued")
        deadline = time.monotonic() + 10
        while self.sql("SELECT expires_at <= clock_timestamp() AS past FROM guild.mc_action_grants")[0]["past"] is False:
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.2)
        self.assertIsNone(self.claim())
        row = self.row("job-1")
        self.assertEqual((row["state"], row["result_detail"], row["generation"], row["runner_id"]),
                         ("expired", {"code": "grant_expired"}, 0, None))
        self.assertEqual(len(self.events("item.expired")), 1)
        self.assertEqual(self.day_rows(), [])

    def test_a_grant_revoked_after_admission_ends_the_item_at_claim(self):
        self.beat()
        self.item()
        with self.connect() as conn:
            GRANTS.revoke(conn, "robert", "dev", self.grant_of["job-1"])
        self.assertIsNone(self.claim())
        self.assertEqual((self.row("job-1")["state"], self.row("job-1")["result_detail"]),
                         ("cancelled", {"code": "grant_revoked"}))

    def test_a_revoked_or_expired_grant_makes_renew_false(self):
        self.beat()
        self.item()
        self.item(amount=0.5, seconds=2)
        env, short = self.claim(), self.claim()
        rid = env["envelope"]["request_id"]
        self.assertTrue(self.store.renew(rid, 1, protocol=2, runner_id="mac-a"))
        self.assertFalse(self.store.renew(rid, 1, protocol=2, runner_id="mac-b"))   # not the owner
        before = self.row("job-1")["lease_until"]
        with self.connect() as conn:
            GRANTS.revoke(conn, "robert", "dev", self.grant_of["job-1"])
        self.assertFalse(self.store.renew(rid, 1, protocol=2, runner_id="mac-a"))
        self.assertFalse(self.store.renew(rid, 1, protocol=2, runner_id="mac-a"))
        self.assertEqual(self.row("job-1")["lease_until"], before)
        time.sleep(2.2)
        self.assertFalse(self.store.renew(short["envelope"]["request_id"], 1, protocol=2, runner_id="mac-a"))
        self.assertEqual(sorted(e["body"]["code"] for e in self.events("lease.renew_refused")),
                         ["grant_expired", "grant_revoked"])

    def test_a_result_after_revocation_ends_cancelled_never_completed(self):
        self.beat()
        self.item()
        claimed = self.claim()
        env = {"request_id": claimed["envelope"]["request_id"], "generation": 1}
        with self.connect() as conn:
            GRANTS.revoke(conn, "robert", "dev", self.grant_of["job-1"])
        ack = self.result(env, amount=0.5)
        self.assertEqual((ack["state"], ack["code"]), ("accepted", "grant_revoked"))
        row = self.row("job-1")
        self.assertEqual((row["state"], row["result_detail"]["code"], row["result_detail"]["reported_status"]),
                         ("cancelled", "grant_revoked", "completed"))
        self.assertEqual(row["reservation"]["state"], "settled")                # what it used is still accounted

    # ── progress ──
    def test_progress_keeps_the_newest_and_never_touches_the_lease(self):
        self.beat()
        self.item()
        claimed = self.claim()
        env = {"request_id": claimed["envelope"]["request_id"], "generation": 1}
        before = self.row("job-1")
        t0 = self.db_now() - timedelta(seconds=30)                              # the host's own times
        cp1 = {"name": "s1", "digest": "sha256:" + "1" * 64, "paths": ["README.md"]}
        cp2 = {"name": "s2", "digest": "sha256:" + "2" * 64, "paths": ["README.md", "core/x.py"]}
        e2 = str(uuid4())
        sent = self.db_now()
        self.assertEqual(self.progress(env, t0, event_id=e2, phase="building", checkpoint=cp2)["state"], "applied")
        answered = self.db_now()
        row = self.row("job-1")
        self.assertEqual((row["state"], row["progress_phase"], row["checkpoint"]["name"]), ("running", "building", "s2"))
        self.assertEqual((row["lease_until"], row["heartbeat_at"]), (before["lease_until"], before["heartbeat_at"]))
        # progress_at is the authority's clock when the progress arrived, not the host's (t0, 30 s earlier). That
        # clock is a wall clock and can step back between two readings (the Mac's Colima VM has it stepped back about
        # 0.1 s every 10 s or so), so it is bounded by the readings taken around the call, each widened by the clock
        # skew the authority allows (§2.5: under 1 s), never compared to the microsecond with an earlier reading.
        skew = timedelta(seconds=AUTH.clock_skew_s)
        self.assertTrue(sent - skew <= row["progress_at"] <= answered + skew, (sent, row["progress_at"], answered))
        self.assertGreater(row["progress_at"] - t0, timedelta(seconds=30) - skew)
        # An older event (a replayed pending record) never overwrites the newer one.
        self.assertEqual(self.progress(env, t0 - timedelta(seconds=5), phase="starting", checkpoint=cp1)["state"],
                         "superseded")
        row2 = self.row("job-1")
        self.assertEqual((row2["progress_phase"], row2["checkpoint"]["name"], row2["progress_at"]),
                         ("building", "s2", row["progress_at"]))
        self.assertEqual(self.progress(env, t0, event_id=e2, phase="building", checkpoint=cp2)["state"], "already_applied")
        # The same id with anything else in it is a conflict, never silently taken.
        self.assertEqual(self.progress(env, t0, event_id=e2, phase="testing", checkpoint=cp2)["code"],
                         "event_id_conflict")
        # A newer phase without a checkpoint keeps the stored checkpoint.
        self.assertEqual(self.progress(env, t0 + timedelta(seconds=1), phase="testing")["state"], "applied")
        row = self.row("job-1")
        self.assertEqual((row["progress_phase"], row["checkpoint"]["name"]), ("testing", "s2"))
        self.assertEqual((row["lease_until"], row["heartbeat_at"]), (before["lease_until"], before["heartbeat_at"]))
        self.assertEqual(len(self.events("item.progress")), 3)                  # the superseded one is still audited
        # Only the owner of the current generation, inside its lease by the database's clock.
        self.assertEqual(self.progress(env, t0, runner="mac-b")["code"], "not_owner")
        self.assertEqual(self.progress({**env, "generation": 2}, t0)["code"], "stale_generation")
        self.assertEqual(self.progress(env, self.db_now() + timedelta(seconds=120))["code"], "event_time_invalid")
        self.sql("UPDATE guild.mc_delegations SET lease_until = clock_timestamp() - interval '1 second'")
        # After the lapse, a host time from before its lease began is refused: the window is the database's lease.
        self.assertEqual(self.progress(env, t0 + timedelta(seconds=2))["code"], "lease_lapsed")
        # A replay is still answered as one, whatever has happened to the item since (DUP-5).
        self.assertEqual(self.progress(env, t0, event_id=e2, phase="building", checkpoint=cp2)["state"], "already_applied")

    def test_host_event_ids_never_take_the_authoritys_audit(self):
        self.beat()
        self.item()
        claimed = self.claim()
        env = {"request_id": claimed["envelope"]["request_id"], "generation": 1}
        [claim_event] = self.events("item.claimed")
        taken = self.progress(env, self.db_now(), event_id=str(claim_event["event_id"]))
        self.assertEqual((taken["state"], taken["code"]), ("refused", "event_id_conflict"))
        self.assertEqual(self.events("item.claimed")[0]["source"], "authority")
        # The authority's own ids are random, so a host can't take one in advance; once-only transitions use a key no
        # host can write. Stop twice: one audited cancel request.
        self.assertEqual(self.store.stop("job-1"), "requested")
        self.assertEqual(self.store.stop("job-1"), "requested")
        [cancel] = self.events("item.cancel_requested")
        self.assertEqual((cancel["source"], cancel["once_key"]), ("owner", f"cancel_requested:{env['request_id']}:1"))
        self.assertEqual({e["source"] for e in self.events() if e["once_key"]}, {"authority", "owner"})
        # A result under an id already in use is refused, and the item stays as it was.
        used = self.events("item.progress") or [claim_event]
        refused = self.result(env, event_id=str(used[0]["event_id"]))
        self.assertEqual((refused["state"], refused["code"]), ("refused", "event_id_conflict"))
        self.assertEqual(self.row("job-1")["state"], "claimed")

    # ── DUP-3, DUP-4 at unit level ──
    @staticmethod
    def overlaps(spans):
        """Pairs of lease intervals (host, start, end) on one item, held by different hosts, that overlap."""
        spans = sorted(spans, key=lambda s: s[1])
        return [(a, b) for i, a in enumerate(spans) for b in spans[i + 1:] if a[0] != b[0] and b[1] < a[2]]

    def test_dup3_one_host_holds_a_lease_at_a_time(self):
        from datetime import datetime
        t = datetime(2026, 10, 28, 20, 0)
        self.assertEqual(self.overlaps([("a", t, t + timedelta(seconds=60)), ("b", t + timedelta(seconds=60),
                                                                          t + timedelta(seconds=90))]), [])
        self.assertEqual(len(self.overlaps([("a", t, t + timedelta(seconds=60)),
                                            ("b", t + timedelta(seconds=30), t + timedelta(seconds=90))])), 1)
        self.beat("mac-a")
        self.beat("mac-b")
        for _ in range(4):
            self.item(amount=0.25)
        got = []
        for _ in range(4):
            got.extend(o for o in self.race("mac-a", "mac-b") if o is not None)
        self.assertEqual(sorted(o["envelope"]["work_id"] for o in got), ["job-1", "job-2", "job-3", "job-4"])
        for o in got:
            rid, owner = o["envelope"]["request_id"], self.row(o["envelope"]["work_id"])["runner_id"]
            other = "mac-b" if owner == "mac-a" else "mac-a"
            self.assertTrue(self.store.renew(rid, 1, protocol=2, runner_id=owner))
            self.assertFalse(self.store.renew(rid, 1, protocol=2, runner_id=other))
        # From the audit: per item and generation, [claimed at, last lease_until] for each host; none overlap.
        spans = {}
        for ev in self.events():
            if ev["kind"] in ("item.claimed", "lease.renewed"):
                key = (str(ev["item_id"]), ev["generation"], ev["host_id"])
                start = spans.get(key, (ev["at"], None))[0]
                spans[key] = (start, parse_at(ev["body"]["lease_until"]))
        by_item = {}
        for (item, _, host), (start, end) in spans.items():
            by_item.setdefault(item, []).append((host, start, end))
        self.assertEqual(len(by_item), 4)
        for item, item_spans in by_item.items():
            self.assertEqual(self.overlaps(item_spans), [], item)

    def test_dup4_one_accepted_result_per_item(self):
        self.beat("mac-a")
        self.beat("mac-b")
        self.item()
        claimed = self.claim()
        env = {"request_id": claimed["envelope"]["request_id"], "generation": 1}
        self.assertEqual(self.result(env, runner="mac-b")["code"], "not_owner")
        self.assertEqual(self.result(env, generation=2)["code"], "stale_generation")
        eid, made = str(uuid4()), self.db_now()
        self.assertEqual(self.result(env, event_id=eid, at=made), {"state": "accepted", "event_id": eid})
        self.assertEqual(self.result(env, event_id=eid, at=made)["state"], "already_applied")
        late = self.result(env, event_id=str(uuid4()), status="failed")
        self.assertEqual((late["state"], late["code"]), ("refused", "different_result_already_recorded"))
        self.assertEqual(len(self.events("result.accepted", item=env["request_id"])), 1)
        self.assertEqual(str(self.row("job-1")["result_event_id"]), eid)
        # Refused results are audited once per event and reason, however often they are resent.
        self.assertEqual(len([e for e in self.events("result.refused") if e["body"]["code"] == "not_owner"]), 1)

    def test_a_version_2_result_replay_must_match_exactly(self):
        """S1-A's rule for every version 2 owner write, on the result too: after a result is accepted, the identical
        report replayed under its event id is already_applied; a different body under that id is refused
        event_id_conflict and changes nothing."""
        self.beat()
        self.item()
        claimed = self.claim()
        env, eid, made = ({"request_id": claimed["envelope"]["request_id"], "generation": 1}, str(uuid4()),
                          self.db_now())
        arts = [{"kind": "output", "ref": "r-g1.output", "sha256": "e" * 64}]
        sent = dict(event_id=eid, status="completed", artifacts=arts, detail={"exit_code": 0}, output_text="done",
                    protocol=2, runner_id="mac-a", at=made.isoformat(), route="fakework",
                    usage={"amount": 1.0, "unit": "test_units", "children_stopped": True})

        def send(**over):
            return self.store.result(env["request_id"], over.pop("generation", 1), **{**sent, **over})
        self.assertEqual(send(), {"state": "accepted", "event_id": eid})
        self.assertEqual(send(), {"state": "already_applied", "event_id": eid})
        for other in (dict(status="failed"), dict(detail={"exit_code": 1}), dict(output_text="something else"),
                      dict(artifacts=[]), dict(artifacts=[{**arts[0], "sha256": "f" * 64}]),
                      dict(usage={**sent["usage"], "amount": 0.5}),
                      dict(usage={**sent["usage"], "children_stopped": False}),
                      dict(at=(made - timedelta(seconds=1)).isoformat())):
            self.assertEqual(send(**other), {"state": "refused", "event_id": eid, "code": "event_id_conflict"}, other)
        self.assertEqual(send(event_id=str(uuid4()))["code"], "different_result_already_recorded")
        row = self.row("job-1")
        self.assertEqual((row["state"], str(row["result_event_id"]), row["artifacts"], row["output_text"],
                          row["result_detail"], row["reservation"]["observed"]),
                         ("completed", eid, arts, "done", {"exit_code": 0}, 1.0))
        self.assertEqual(len(self.events("result.accepted", item=env["request_id"])), 1)
        self.assertEqual(send(), {"state": "already_applied", "event_id": eid})          # still, after all that

    def test_a_result_after_the_lease_lapsed_is_taken_only_if_made_while_it_ran(self):
        """R5.1-c: after a lapse, a result the host made while its lease ran is still taken (and settles); one stamped
        after the lease ended, or before the authority granted it, is refused. Both bounds are the database's (the
        claim and the stored lease_until), widened by clock_skew_s (1 s in the test values)."""
        self.beat()
        self.item(amount=0.5)
        claimed = self.claim()
        env = {"request_id": claimed["envelope"]["request_id"], "generation": 1}
        # The lease was granted 60 s ago and ran out 10 s ago (database clock).
        self.sql("""UPDATE guild.mc_delegations SET lease_until = clock_timestamp() - interval '10 seconds',
            facts = facts || jsonb_build_object('leased_at', clock_timestamp() - interval '60 seconds')""")
        now = self.db_now()
        for at in (now - timedelta(seconds=8), now, now - timedelta(seconds=62), now - timedelta(days=2)):
            ack = self.result(env, at=at, amount=0.5)                       # after the lapse, or before the claim
            self.assertEqual((ack["state"], ack["code"]), ("refused", "lease_lapsed"), at)
        row = self.row("job-1")
        self.assertEqual((row["state"], row["result_event_id"], row["reservation"]["reserved"]), ("claimed", None, 0.5))
        self.assertEqual(float(self.day_rows()[0]["reserved"]), 0.5)           # nothing settled by a refusal
        ack = self.result(env, at=now - timedelta(seconds=30), amount=0.25)       # made while the lease ran
        self.assertEqual(ack["state"], "accepted")
        row = self.row("job-1")
        self.assertEqual((row["state"], row["reservation"]["state"], row["reservation"]["observed"]),
                         ("completed", "settled", 0.25))
        self.assertEqual((float(self.day_rows()[0]["reserved"]), float(self.day_rows()[0]["observed"])), (0, 0.25))

    # ── the (route, actor) gate (SF1) ──
    def test_a_route_runs_only_the_workers_it_names(self):
        self.beat()
        with self.assertRaisesRegex(AuthorityRefused, "route_actor_mismatch"):
            self.item(route="fakework", actor="claude-code")                    # a real worker under a test name
        with self.assertRaisesRegex(AuthorityRefused, "route_actor_mismatch"):
            self.item(route="anthropic.api", amount=3.0, actor="codex")
        self.assertEqual(self.sql("SELECT count(*) AS n FROM guild.mc_delegations")[0]["n"], 0)
        # A route stops naming the worker after admission: the claim refuses the pair.
        self.item(route="fakework.api", amount=1.0)
        narrowed = {**TEST_VALUES, "routes": {**TEST_VALUES["routes"],
                                              "fakework.api": {**TEST_VALUES["routes"]["fakework.api"], "actors": []}}}
        self.store = self.make_store(Authority.parse(narrowed))
        self.assertIsNone(self.claim())
        self.assertEqual((self.row("job-3")["state"], self.row("job-3")["result_detail"]),
                         ("refused", {"code": "route_actor_mismatch"}))
        # The test worker on a route outside the test family meets the closure gate.
        mixed = {**TEST_VALUES, "routes": {**TEST_VALUES["routes"], "anthropic.api": {
            **TEST_VALUES["routes"]["anthropic.api"], "actors": ["claude-code", "fakework"]}}}
        self.store = self.make_store(Authority.parse(mixed))
        self.item(route="anthropic.api", amount=1.0)
        self.assertIsNone(self.claim())
        self.assertEqual(self.row("job-4")["result_detail"], {"code": "route_supervised_only", "reason": "closure_pending"})

    # ── waiting items never starve other routes (SF5) ──
    def test_held_items_on_one_route_never_starve_another(self):
        self.beat()
        self.beat("mac-b")
        self.item(amount=1.5)
        self.assertIsNotNone(self.claim())                                      # today's fakework budget: 1.5 of 2.0
        for _ in range(70):
            self.item(amount=1.0)                                               # 70 that can only wait today
        self.item(route="fakework.plan", amount=1.0)
        connects = []

        def counted():
            connects.append(1)
            return self.connect()
        store = DispatcherStore(counted, principal="robert", environment="dev", authority=AUTH, grants=GRANTS)
        got = store.claim("mac-b", CAPS, protocol=2)
        self.assertEqual((got["route"], got["envelope"]["work_id"]), ("fakework.plan", "job-72"))
        self.assertEqual(len(connects), 1)                                      # one connection for the poll
        held = self.sql("""SELECT reservation->>'held' AS held, count(*) AS n FROM guild.mc_delegations
            WHERE state='queued' GROUP BY 1""")
        self.assertEqual([(r["held"], r["n"]) for r in held], [("reservation_cap", 70)])
        marks = len(self.events("item.held"))
        self.assertIsNone(store.claim("mac-b", CAPS, protocol=2))
        self.assertEqual(len(self.events("item.held")), marks)                 # written once, not every poll
        self.assertEqual(len(connects), 2)
        # A route closed by unknown usage: its items wait, marked, and every other route still moves.
        first = self.row("job-1")
        self.result({"request_id": str(first["request_id"]), "generation": 1}, amount=None)
        self.item(route="fakework.plan", amount=1.0)
        self.assertEqual(store.claim("mac-b", CAPS, protocol=2)["envelope"]["work_id"], "job-73")
        self.assertEqual(self.sql("""SELECT DISTINCT reservation->>'held' AS held FROM guild.mc_delegations
            WHERE state='queued' AND route='fakework'"""), [{"held": "usage_unknown"}])

    def test_the_deployment_rule_an_unconfigured_store_beside_version_2_items(self):
        """002's header: an unconfigured version 1 store fails every claim while a version 2 item it matches is the
        oldest queued row, so version 1 work behind it waits. That is why they never share a database."""
        import psycopg2
        self.beat()
        self.item("anthropic.api", 3.0, actor="claude-code", scope="research")
        plain = DispatcherStore(self.connect, principal="robert", environment="dev")
        plain.enqueue(job_id="v1-job", actor="claude-code", scope="research", repository="personal-ai-agents",
                      ref="a" * 40, brief="Research.", cost_cap_usd=2.0, deadline_s=600)
        for _ in range(2):
            with self.assertRaises(psycopg2.errors.CheckViolation):
                plain.claim("mac-1", V1_CAPS)
        self.assertEqual(self.row("v1-job")["state"], "queued")
        self.assertEqual(self.store.claim("mac-1", V1_CAPS)["work_id"], "v1-job")   # configured: v1 work moves

    def test_every_transition_writes_one_audit_event(self):
        self.beat()
        self.item()
        claimed = self.claim()
        env = {"request_id": claimed["envelope"]["request_id"], "generation": 1}
        self.progress(env, self.db_now(), checkpoint={"name": "s1", "digest": DIGEST, "paths": []})
        self.assertTrue(self.store.renew(env["request_id"], 1, protocol=2, runner_id="mac-a"))
        self.result(env, amount=1.0)
        evs = self.events(item=env["request_id"])
        self.assertEqual([e["kind"] for e in evs], ["item.queued", "item.claimed", "item.progress", "lease.renewed",
                                                    "result.accepted", "reservation.settled"])
        for e in evs:                                                           # R7.6-d's fields
            self.assertTrue(e["event_id"] and e["at"] and e["schema"] == "minimoi.runtime.event.v1")
            self.assertEqual(str(e["item_id"]), env["request_id"])
        self.assertEqual([e["generation"] for e in evs], [0, 1, 1, 1, 1, 1])
        self.assertEqual([e["host_id"] for e in evs], [None, "mac-a", "mac-a", "mac-a", "mac-a", "mac-a"])
        self.assertEqual([e["source"] for e in evs], ["owner", "authority", "host", "authority", "host", "authority"])


if __name__ == "__main__":
    unittest.main()
