"""Independent review of one edition, run as an ordinary board card.

request(): installs the edition's result tree for the reviewer seat, builds
the packet and asks the board to admit one ``review`` card for it, through the
lead's own authenticated task client. Nothing starts here: the owner approves
the card and the dispatcher hands it to the reviewer seat's host, like any
other card.

record(): takes the verdict from two records the model cannot write, which
must agree: the dispatcher's item (exactly this card's step, completed) and
the executor's retained launch for that item and generation. Card and packet
are rebuilt here from the retained artifact, never read back from the board.

The review has its own task. Any change to the published task would raise its
revision and correctly invalidate the candidate (control_version).
"""
import base64
import hashlib
import json
from pathlib import Path
import sqlite3
import time

from core.agent_publisher.contracts import require
from core.agent_publisher.enrolled import assignment
from core.agent_publisher.git_base import GitDeltaLimits
from core.agent_publisher.retained import encoded
from core.mc_delegation_dispatcher import cards
from core.mc_delegation_runner.container_backend import (ContainerState, LaunchIntent, Observation, REVIEW_CAPABILITY)
from core.mc_delegation_runner.subscription import ROUTE
from .review_packet import record_review_launch, review_packet

INSTALL_S = 300


def retained_launch(directory, request_id, generation):
    """(intent, final observation) the operator retained for one item generation, read-only."""
    path = Path(directory) / 'ownership.sqlite'
    conn = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=.5)
    try:
        bodies = [json.loads(b) for b, in conn.execute('SELECT body FROM allocations LIMIT 257')]
    finally:
        conn.close()
    require(len(bodies) <= 256, 'review_launch_records')
    found = [b for b in bodies if (b['intent']['request_id'], b['intent']['generation']) == (request_id, generation)]
    require(len(found) == 1, 'review_launch_missing')
    body = found[0]
    intent = LaunchIntent(**body['intent'])
    require(body['digest'] == intent.digest and type(body['terminal']) is dict and not body['stop']
            and not body['ambiguous'], 'review_launch_incomplete')
    doc = dict(body['terminal'])
    for key in ('stdout', 'stderr'):
        doc[key] = base64.b64decode(doc[key], validate=True)
    doc['containers'] = tuple(ContainerState(**c) for c in doc['containers'])
    require(doc['operator_id'] == body['operator'], 'review_launch_incomplete')
    return intent, Observation(**doc)


class ReviewLaunches:
    def __init__(self, config, *, data_scope, kept, service, connect, binds=None, mounts=None):
        from services.agent_executor_linux.registry import ReadOnlyCheckoutMount
        from services.agent_executor_linux.review_checkout import ReadOnlyBind
        self.config, self.data_scope = dict(config), data_scope
        self.kept, self.service, self.connect = kept, service, connect
        self.binds, self.mounts = binds or ReadOnlyBind(), mounts or ReadOnlyCheckoutMount()

    def _plan(self, pub, review_task_id):
        """(packet, card, compiled card, outbox id): the same every time for one edition and review task."""
        c = self.config
        packet = review_packet(self.kept.get(pub.artifact_sha256), base_snapshots=c['base_snapshots'],
                               repository_id=c['repository_id'], limits=GitDeltaLimits(**c['limits']), pub=pub)
        key = hashlib.sha256(encoded([list(pub.scope), pub.request.arguments_sha256, review_task_id])).hexdigest()[:32]
        card = {'schema': cards.CARD_SCHEMA, 'card_id': 'C-rv-' + key, 'class': 'review', 'class_version': 1,
                'repository': c['repository_id'], 'ref': pub.result_revision,
                'workers': {'reviewer': {'actor': 'claude-code', 'route': ROUTE, 'amount': c['minutes'],
                                         'cost_cap_usd': c['cost_cap_usd']}},
                'briefs': {'review': packet.decode()}, 'attempts': 1, 'step_deadline_s': c['step_deadline_s'],
                'required_capabilities': [REVIEW_CAPABILITY]}
        return packet, card, cards.Catalogue.load().compile(card), 'OB-rv-' + key

    def _review_task(self, pub, review_task_id, states):
        """The review's own task: held by the published task's verifier, led by its lead."""
        from services.partnership_tasks.service import path_of

        def read():
            verifier, _ = assignment(self.service.journal, pub, 'review', self.data_scope, executing=True)
            lead, _ = assignment(self.service.journal, pub, 'publisher', self.data_scope, executing=True)
            return verifier, lead, self.service.journal.read(path_of('task', review_task_id))
        verifier, lead, task = self.service.journal.view(read)
        require(task is not None and review_task_id != pub.task_id and task['environment'] == pub.environment
                and task['data_scope'] == self.data_scope and task['state'] in states
                and (task['holder'], task['lead']) == (verifier, lead), 'review_task')
        return task

    def request(self, pub, review_task_id, client):
        """Ask the board for this edition's review card. Repeatable; never approves or starts it."""
        from services.agent_executor_linux.review_checkout import install_review_edition
        from services.partnership_tasks.client import command
        from services.partnership_tasks.service import path_of
        task = self._review_task(pub, review_task_id, ('submitted', 'working'))
        packet, card, compiled, operation = self._plan(pub, review_task_id)
        digest = 'sha256:' + compiled.digest
        install_review_edition(self.config['registry_root'], self.kept.get(pub.artifact_sha256),
                               repository_id=self.config['repository_id'], artifact_sha256=pub.artifact_sha256,
                               result_revision=pub.result_revision, binds=self.binds, mounts=self.mounts,
                               deadline=time.monotonic() + INSTALL_S)

        def entry():
            return self.service.journal.view(lambda: self.service.journal.read(path_of('outbox', operation)))
        if entry() is None:
            answer = client.submit(command(
                'task.request_admission', 'task', review_task_id,
                {'operation_id': operation, 'bundle_digest': digest,
                 'bundle_ref': {'store': 'harness', 'id': compiled.card_id, 'edition': None, 'digest': digest},
                 'fence_generation': task['fence_generation'], 'card': card},
                command_id='cmd-' + operation, environment=pub.environment, scope=self.data_scope,
                expected_revision=task['revision']))
            require(answer.get('outcome') == 'accepted', 'review_card_refused')
        saved = entry()
        require(saved is not None and saved['task_id'] == review_task_id and saved['bundle_digest'] == digest,
                'review_card_unconfirmed')
        return {'operation_id': operation, 'card_id': compiled.card_id, 'card_digest': digest, 'state': saved['state']}

    def _item(self, pub, review_task_id, compiled):
        """The dispatcher's one item of this exact card, admitted for this review task."""
        from psycopg2.extras import RealDictCursor
        conn = self.connect()
        try:
            with conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("SELECT task_id FROM guild.mc_task_operations WHERE principal=%s AND environment=%s "
                            "AND card_id=%s AND kind='admit_bundle' AND applied",
                            (pub.principal_id, pub.environment, compiled.card_id))
                admitted = cur.fetchall()
                cur.execute('SELECT * FROM guild.mc_delegations WHERE principal_id=%s AND environment=%s AND card_id=%s',
                            (pub.principal_id, pub.environment, compiled.card_id))
                rows = cur.fetchall()
        finally:
            conn.close()
        require([r['task_id'] for r in admitted] == [review_task_id] and len(rows) == 1, 'review_item_missing')
        # Every fixed field of the step (worker, commit, brief, route, capabilities) is in this digest.
        require(cards.row_step_digest(rows[0]) == compiled.step('review').digest, 'review_item_changed')
        require(rows[0]['state'] == 'completed' and not rows[0]['cancel_requested'], 'review_item_unfinished')
        return rows[0]

    def record(self, session, pub, review_task_id):
        """Record the finished review's verdict with the reviewer's own token (session)."""
        from services.agent_executor_linux import registry
        from services.agent_executor_operator.profile import Profile
        self._review_task(pub, review_task_id, ('submitted', 'working', 'waiting', 'completed'))
        packet, _, compiled, _ = self._plan(pub, review_task_id)
        item = self._item(pub, review_task_id, compiled)
        intent, observation = retained_launch(self.config['ownership_directory'], str(item['request_id']),
                                              item['generation'])
        root = registry._root(self.config['registry_root'])
        end = time.monotonic() + 10
        profile = Profile(**registry._profile(root, self.config['profile_digest'], end)['profile'])
        return record_review_launch(session, pub, packet=packet, repository_id=self.config['repository_id'],
                                    intent=intent, observation=observation, item=item, reviewer_profile=profile,
                                    author_auth_ref=self.config['author_worker_ref'],
                                    seat_identity=lambda ref: registry.worker_identity(root, ref, deadline=end))
