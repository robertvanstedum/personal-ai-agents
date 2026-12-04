"""One-shot external dispatch over the existing minimoi_actions receipt owner.

Dependency injection is a TRUST boundary, not a sandbox. Construct this service
only in a separately privileged publisher process. It has no HTTP/model route.
Workers may submit an operation reference to a trusted authenticated adapter;
they cannot supply these dependencies, Publication, evidence or GrantExecution.
"""
from contextlib import contextmanager, nullcontext
from typing import Protocol

from core.minimoi_actions.context import ActionContractError
from core.minimoi_actions.grants import GrantExecution
from core.minimoi_actions.receipts import ReceiptStore
from .contracts import Publication, Readback, require, uuid, validate_quality, verify_bytes


class Repository(Protocol):
    def load(self, conn, principal: str, environment: str, operation_id: str) -> Publication:
        """Return retained immutable manifest through authenticated scoped lookup."""

    def execution(self, conn, publication: Publication) -> GrantExecution:
        """Lock/check current installation epoch, task intent/control/generation,
        qualification, limits and owner reviewed-diff approval. Return existing
        exact GrantExecution with LIVE policy version. Hold locks until commit;
        use task/binding -> grant -> receipt ordering. Never mint grants here.
        """

    def quality(self, conn, publication: Publication):
        """Verify retained authenticated test/review evidence including direct
        edition access, all blocking findings, log/report and environment hashes.
        Serialize changing verdict/control state against execution until commit.
        """

    def artifact(self, publication: Publication) -> bytes:
        """Fetch bounded immutable bytes by digest from trusted artifact storage.
        No worker filesystem path, arbitrary URL, git hooks or code execution.
        """

    def authorize_readback(self, conn, publication: Publication):
        """Authenticate trusted verifier scope/restore epoch. No mutation grant
        needed; revocation cannot erase truth about previously dispatched work.
        This grants observation only, never execution or grant renewal.
        """


class Target(Protocol):
    def send(self, publication: Publication, artifact: bytes, deadline):
        """Exactly ONE bounded call, no retry even on transport failure. Resolve
        opaque approved target through operator allowlist; conditionally enforce
        target_version and deadline at the target. No multi-effect push+PR here.
        Credentials stay here. A reply alone is not proof of publication.
        """

    def readback(self, publication: Publication) -> Readback:
        """Read exact original correlation/target; persist verified observation
        evidence before returning matched. No writes, fallback or retries of send.
        """


class Publisher:
    def __init__(self, connect, repository: Repository, target: Target, *, worker_id):
        self.connect, self.repository, self.target = connect, repository, target
        self.worker_id = worker_id
        self.receipts = ReceiptStore()

    @contextmanager
    def _transaction(self):
        # psycopg2 connection context commits/rolls back but does NOT close it.
        guard = getattr(self.repository, 'transaction_guard', nullcontext)
        with guard():
            conn = self.connect()
            try:
                require(not conn.autocommit, 'transaction_required')
                with conn:
                    yield conn
            finally:
                conn.close()

    def _load(self, conn, principal, environment, operation_id):
        pub = self.repository.load(conn, principal, environment, operation_id)
        require(type(pub) is Publication and pub.scope == (principal, environment, operation_id),
                'scope_mismatch')
        return pub

    def _bound_receipt(self, conn, pub):
        row = self.receipts.read(conn, *pub.scope)
        # ReceiptStore's public view omits the request digest. Read the SAME
        # authoritative row, already locked; never introduce a shadow receipt.
        with conn.cursor() as cur:
            cur.execute('''SELECT capability,capability_version,request_digest FROM guild.mc_action_receipts
                WHERE principal_id=%s AND environment=%s AND operation_id=%s''', pub.scope)
            require(cur.fetchone() == (pub.request.operation, pub.request.operation_version,
                                      pub.request.arguments_sha256), 'receipt_binding')
        return row

    def publish(self, principal, environment, operation_id):
        """Admit/dispatch once. Duplicate/unknown operations never send again.

        Pre-dispatch failures roll back fully. A crash or lost commit ACK leaves
        the existing durable receipt for reconcile(); callers never guess that a
        network/DB error means the effect did not happen.
        """
        with self._transaction() as conn:
            pub = self._load(conn, principal, environment, operation_id)
            authority = self.repository.execution(conn, pub)
            require(type(authority) is GrantExecution, 'authority_required')
            require(authority.intent.request == pub.request and
                    authority.intent.operation_id == pub.operation_id and
                    authority.intent.proposal_id is not None and
                    authority.intent.expected_target_version == pub.target_version and
                    (authority.context.principal_id, authority.context.environment) == pub.scope[:2],
                    'authority_binding')
            validate_quality(pub, self.repository.quality(conn, pub))
            artifact = self.repository.artifact(pub)
            verify_bytes(pub, artifact)
            row = authority.store.prepare_effect(conn, authority.context, authority.intent,
                                                current_policy_version=authority.current_policy_version)
            if row['state'] != 'prepared':
                return row
            lease = self.receipts.claim(conn, *pub.scope, self.worker_id, authority=authority)
            self.receipts.dispatch(conn, lease, authority=authority)
            deadline = self.receipts.lease_until(conn, *pub.scope)
            # A credential can expire while grant/receipt preparation waits.
            # Revalidate before commit; refusal rolls back the entire dispatch.
            final_check = getattr(self.repository, 'validate_dispatch', None)
            if final_check is not None:
                final_check(conn, pub)
        # COMMITTED dispatch is the irrevocable admission point. Stop after this
        # point may race an in-flight send; it cannot promise to undo it.
        try:
            self.target.send(pub, artifact, deadline)
        except Exception:
            # Fixed receipt state only; never store raw target error/credentials.
            pass
        # Free the execute lease as UNKNOWN, without claiming a result from a
        # response. A process crash (BaseException) leaves dispatched for expiry.
        with self._transaction() as conn:
            try:
                self.receipts.finish(conn, lease, 'unknown')
            except ActionContractError as exc:
                if str(exc) != 'receipt_lease_stale':
                    raise
        return self.reconcile(principal, environment, operation_id)

    def reconcile(self, principal, environment, operation_id):
        """Trusted readback only, including after grant/author revocation.

        Does not call execution(), artifact(), quality() or send(). Revocation
        and expiry cannot hide an actual effect, nor authorize another dispatch.
        """
        with self._transaction() as conn:
            pub = self._load(conn, principal, environment, operation_id)
            self.repository.authorize_readback(conn, pub)
            row = self._bound_receipt(conn, pub)
            if row['state'] in ('verified', 'failed', 'cancelled', 'prepared'):
                return row
            lease = self.receipts.claim(conn, *pub.scope, self.worker_id, mode='reconcile')
        try:
            observation = self.target.readback(pub)
        except Exception:
            observation = Readback('unknown')
        matched = (type(observation) is Readback and observation.state == 'matched'
                   and observation.request_sha256 == pub.request.arguments_sha256
                   and uuid(observation.evidence_ref))
        with self._transaction() as conn:
            self.repository.authorize_readback(conn, pub)
            self._bound_receipt(conn, pub)
            self.receipts.finish(conn, lease, 'verified' if matched else 'unknown',
                                 evidence_refs=(observation.evidence_ref,) if matched else ())
            return self.receipts.read(conn, *pub.scope)
