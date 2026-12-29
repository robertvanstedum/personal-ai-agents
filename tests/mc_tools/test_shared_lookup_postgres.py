"""Master Craftsman's shared lookup on a real disposable PostgreSQL, through the tool service.

The unit tests of the lookup use an in-memory binding, where a second connection never waits. On PostgreSQL the final
check runs while the turn's row lock is held; it must not wait on that lock (Codex, 23 December 2026: the call ended
as "outcome unconfirmed" after a lock timeout). The snapshots are sealed and read-only, as on staging; the adapter's
own state goes to a separate writable folder.

Run: tests/mc_tools/run_postgres.sh <postgres bin>
"""
import os
import stat
import unittest
from pathlib import Path
from unittest import mock

from test_tool_path_postgres import DSN, Base, session_key

from core.shared_files import host_inject


@unittest.skipUnless(DSN, "requires disposable MC_BINDING_TEST_DSN")
class SharedLookup(Base, unittest.TestCase):
    def lookup_as(self, agent):
        tmp = Path(self.tmp.name).resolve()
        sealed = tmp / "sealed"
        sealed.mkdir()
        host_inject.reset()
        self.addCleanup(host_inject.reset)
        host_inject.write_harbor(sealed)
        for path in [sealed, *sealed.rglob("*")]:                     # sealed: nothing may be written beside the snapshots
            path.chmod(path.stat().st_mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
        env = dict(MINIMOI_PLANNING_LOOKUP="1", MINIMOI_PLANNING_SNAPSHOTS=str(sealed), MINIMOI_PLANNING_MAX_AGE="3600",
                   MINIMOI_PLANNING_JOURNAL=str(tmp / "calls.sqlite"),
                   MINIMOI_PLANNING_ADAPTER_STATE=str(tmp / "adapter-state"))
        patched = mock.patch.dict(os.environ, env)
        patched.start()
        self.addCleanup(patched.stop)
        if agent != "mc-chat":
            self.finish_turn(self.ledger_id)
            self.ledger_id = self.claim("alias-test")
            self.bind(self.ledger_id, "alias-test", agent=agent)
            self.run = self.runs[self.ledger_id]
            self.service.allowed_agents = {agent}

        def ask():
            return self.call("minimoi_shared_lookup", dict(planning="harbor-01", view="working"),
                             key=session_key(agent=agent), agent=agent)

        answer = ask()
        self.assertEqual(answer.get("code"), "ok", answer)
        hit = answer["data"]["hits"][0]
        self.assertEqual((hit["topic"], hit["revision"]), ("Harbor initiative pier ledger", "7"))
        self.assertFalse((sealed / ".adapter").exists())              # the sealed folder stayed as it was
        self.assertTrue((tmp / "adapter-state").is_dir())
        self.finish_turn(self.ledger_id)
        after = ask()                                                  # the turn has ended: nothing is read
        self.assertNotEqual(after.get("code"), "ok")
        self.assertNotIn("pier ledger", str(after))

    def test_the_chat_agent_reads_the_working_view_and_nothing_after_its_turn(self):
        self.lookup_as("mc-chat")

    def test_the_other_agent_name_reads_it_the_same_way(self):
        self.lookup_as("mc-agent")

    def test_past_the_policy_s_limit_is_that_refusal_not_a_complaint_about_the_arguments(self):
        # A turn's limit reached inside the lookup used to be answered "Give find, or open ...".
        from core.mc_tools.binding import NotBound
        env = dict(MINIMOI_PLANNING_LOOKUP="1", MINIMOI_PLANNING_SNAPSHOTS=self.tmp.name, MINIMOI_PLANNING_MAX_AGE="3600",
                   MINIMOI_PLANNING_JOURNAL=str(Path(self.tmp.name) / "calls.sqlite"))
        with mock.patch.dict(os.environ, env), \
                mock.patch("core.shared_files.host_lookup.mc_lookup", side_effect=NotBound("tool_quota_exceeded")), \
                mock.patch("core.shared_files.host_inject.adapter"), mock.patch("core.shared_files.host_inject.kwargs", return_value={}):
            answer = self.call("minimoi_shared_lookup", dict(planning="harbor-01", view="working"))
        self.assertEqual((answer.get("status"), answer.get("code")), ("refused", "tool_quota_exceeded"), answer)
        self.assertIn("as often as the policy allows", answer.get("message", ""))

    def test_a_sealed_folder_with_no_state_folder_named_is_refused_not_left_unknown(self):
        tmp = Path(self.tmp.name).resolve()
        sealed = tmp / "sealed"
        sealed.mkdir()
        host_inject.reset()
        self.addCleanup(host_inject.reset)
        host_inject.write_harbor(sealed)
        sealed.chmod(0o555)
        env = dict(MINIMOI_PLANNING_LOOKUP="1", MINIMOI_PLANNING_SNAPSHOTS=str(sealed), MINIMOI_PLANNING_MAX_AGE="3600",
                   MINIMOI_PLANNING_JOURNAL=str(tmp / "calls.sqlite"))
        with mock.patch.dict(os.environ, env):
            os.environ.pop("MINIMOI_PLANNING_ADAPTER_STATE", None)
            answer = self.call("minimoi_shared_lookup", dict(planning="harbor-01", view="working"))
        self.assertEqual((answer.get("status"), answer.get("code")), ("refused", "lookup_denied"), answer)
