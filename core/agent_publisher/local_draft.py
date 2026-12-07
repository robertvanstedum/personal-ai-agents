"""Disposable local draft-object target; no GitHub or external API.

Separate operation/grant/receipt from the prerequisite Git ref publication.
Target files are synthetic remote objects, never a second authoritative outcome
ledger. The existing ReceiptStore remains the sole effect outcome authority.
"""
import json
from datetime import datetime, timezone
from uuid import uuid4
from .contracts import Readback, require, verify_bytes, uuid
from .retained import encoded
from core.minimoi_actions.receipts import ReceiptStore


class DraftDependency:
    """A draft is its own operation; it requires the exact verified Git publication.

    Needs target_id, repository, git (the prerequisite target) and connect.
    Returns the draft document and the verified source Publication.
    """
    def _dependency(self, pub, artifact):
        doc = json.loads(artifact)
        # One reading only: with a key given twice, the approved bytes would also hold text that is not sent.
        require(type(doc) is dict and set(doc) == {'git_operation_id', 'git_request_sha256', 'title', 'body', 'draft'}
                and encoded(doc) == artifact, 'draft_artifact')
        require(uuid(doc['git_operation_id']) and doc['git_operation_id'] != pub.operation_id
                and doc['draft'] is True and pub.draft is True and pub.target == self.target_id
                and pub.target_version == 'absent' and type(doc['title']) is str and 0 < len(doc['title']) <= 200
                and type(doc['body']) is str and len(doc['body']) <= 10000, 'draft_binding')
        conn = self.connect()
        try:
            with conn:
                source = self.repository.load(conn, *pub.scope[:2], doc['git_operation_id'])
                require(source.task_id == pub.task_id and source.installation_id == pub.installation_id
                        and source.restore_epoch == pub.restore_epoch
                        and source.result_revision == pub.result_revision
                        and source.base_revision == pub.base_revision
                        and source.request.arguments_sha256 == doc['git_request_sha256'], 'draft_dependency')
                row = ReceiptStore().read(conn, *source.scope)
                require(row['state'] == 'verified', 'draft_dependency_unverified')
                with conn.cursor() as cur:
                    cur.execute('SELECT capability,capability_version,request_digest FROM guild.mc_action_receipts '
                                'WHERE principal_id=%s AND environment=%s AND operation_id=%s', source.scope)
                    require(cur.fetchone() == ('artifact.publish', 1, doc['git_request_sha256']), 'draft_dependency')
        finally:
            conn.close()
        observation = self.git.readback(source)
        require(observation.state == 'matched' and observation.request_sha256 == doc['git_request_sha256'],
                'draft_dependency_changed')
        return doc, source


class LocalDraftTarget(DraftDependency):
    def __init__(self, target_id, objects, observations, repository, git_target, connect):
        self.target_id, self.objects, self.observations = target_id, objects, observations
        self.repository, self.git, self.connect = repository, git_target, connect

    def send(self, pub, artifact, deadline):
        verify_bytes(pub, artifact)
        doc, _ = self._dependency(pub, artifact)
        require(datetime.now(timezone.utc) < deadline, 'draft_deadline')
        self.objects.bind(pub.scope[:2], 'draft-object', pub.target,
                          encoded({'request': pub.request.arguments_sha256, 'body': doc}))

    def readback(self, pub):
        if pub.target != self.target_id or pub.target_version != 'absent' or pub.draft is not True:
            return Readback('unknown')
        try:
            row = json.loads(self.objects.resolve(pub.scope[:2], 'draft-object', pub.target))
        except FileNotFoundError:
            return Readback('unknown')
        expected = json.loads(self.observations.get(pub.artifact_sha256))
        if (encoded(row) != encoded({'request': pub.request.arguments_sha256, 'body': expected})
                or expected.get('draft') is not True):
            return Readback('unknown')
        ref = str(uuid4())
        self.observations.bind(pub.scope[:2], 'readback', ref,
                               encoded({'target': pub.target, 'request': pub.request.arguments_sha256,
                                        'operation_id': pub.operation_id}))
        return Readback('matched', pub.request.arguments_sha256, ref)
