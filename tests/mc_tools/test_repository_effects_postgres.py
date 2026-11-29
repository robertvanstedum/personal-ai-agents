"""Private Git writes through the real listener, owner binding, grants and receipts.

Only the downstream repository service is substituted; the effect lifecycle is real.
"""
import hashlib
import unittest
from types import SimpleNamespace

from test_tool_path_postgres import Base, DSN, CONV, NOTE, INSTANCE, session_key
from core.mc_tools import binding
from core.mc_tools.tasks_adapter import TasksAdapter
from services.mc_tools.listener import create_app
from services.partnership_tasks.client import TaskServiceUnavailable


class RepositoryEffects(Base):
    def setUp(self):
        super().setUp()
        self.owner_notes[(CONV, NOTE)] = 'Save this private document at my request.'
        self.dispatched = []
        self.uncertain = False

        def save(action, command, **kwargs):
            self.dispatched.append((action, command, kwargs))
            if self.uncertain:
                raise TaskServiceUnavailable('response lost')
            return {'status': 'saved', 'committed': True, 'commit': 'b' * 40}

        self.service.tasks = TasksAdapter(
            SimpleNamespace(planning_initiatives=save, team_repositories=save),
            environment='dev', card_ref='a' * 40,
            platform=SimpleNamespace(submit=lambda c: {'outcome': 'accepted'}))
        token = 'synthetic-token-' + 'a' * 32
        self.http = create_app(self.service, token_sha256=hashlib.sha256(token.encode()).hexdigest()).test_client()
        self.headers = {'Authorization': 'Bearer ' + token, 'X-MC-Session': session_key(),
                        'X-MC-Agent': 'mc-chat', 'X-MC-Run': self.run,
                        'X-MC-Tool-Call': 'repository-call-1', 'X-MC-Instance': INSTANCE}

    def save(self):
        return self.http.post('/internal/mc/v1/tools/' + self.tool, headers=self.headers,
                              json={'arguments': self.arguments}).get_json()

    def test_saved_write_has_verified_durable_receipt(self):
        answer = self.save()
        self.assertEqual(answer['status'], 'done', answer)
        self.assertEqual(len(self.dispatched), 1)
        self.assertEqual([(r[0], r[1]) for r in self.receipts()], [(self.capability, 'verified')])

    def test_revoked_owner_turn_prevents_dispatch(self):
        with self.connect() as conn:
            binding.revoke(conn, ledger_id=self.ledger_id, claim_generation=1)
        answer = self.save()
        self.assertEqual(answer['status'], 'refused', answer)
        self.assertEqual(self.dispatched, [])
        self.assertEqual(self.receipts(), [])

    def test_transport_uncertainty_keeps_unknown_receipt_and_recovery_id(self):
        self.uncertain = True
        answer = self.save()
        self.assertEqual(answer['status'], 'unknown', answer)
        self.assertRegex(answer['data']['operation_id'], r'^[a-f0-9]{64}$')
        self.assertEqual(len(self.dispatched), 1)
        self.assertEqual([(r[0], r[1]) for r in self.receipts()], [(self.capability, 'unknown')])


@unittest.skipUnless(DSN, 'requires disposable MC_BINDING_TEST_DSN')
class PlanningEffects(RepositoryEffects, unittest.TestCase):
    tool = 'minimoi_planning_write'
    capability = 'planning.initiative.write'
    arguments = {'action': 'create', 'title': 'Acceptance fixture', 'content': 'No build authority.'}


@unittest.skipUnless(DSN, 'requires disposable MC_BINDING_TEST_DSN')
class DocumentEffects(RepositoryEffects, unittest.TestCase):
    tool = 'minimoi_repository_save'
    capability = 'team.repository.save'
    arguments = {'repository': 'studio', 'path': 'uat/test.md', 'revision': 'new', 'content': 'Fixture.'}
