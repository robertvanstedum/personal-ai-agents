"""Planning Studio readiness at the existing authorized read boundary.

The host supplies a current binding check and an authenticated Planning reader.
This records readiness only. A review still needs admission, budget and Stop checks.
No stored document content, helper result digests or polling loop.
"""
from dataclasses import dataclass, asdict
import re
import json
import logging
from contextlib import nullcontext
from core.canonical_json import digest


class BeginUnknown(ConnectionError):
    """The work service may have committed the execution fence."""


@dataclass(frozen=True)
class Request:
    principal: str
    environment: str
    lead: str
    conversation: str
    work: str
    request: str
    initiative: str
    document: str
    revision: str
    commit: str = ''

    def __post_init__(self):
        if self.lead not in ('mc', 'cos') or self.environment not in ('dev','synthetic'):
            raise ValueError('staging lead required')
        for key, value in asdict(self).items():
            if key != 'commit' and (not isinstance(value,str) or not value.strip()):
                raise ValueError(key)
        if not re.fullmatch(r'sha256:[a-f0-9]{64}', self.revision):
            raise ValueError('exact revision required')
        if self.commit != '' and not re.fullmatch('[0-9a-f]{40}',self.commit):
            raise ValueError('exact commit required')

    @property
    def identity(self):
        return digest([self.principal,self.environment,self.lead,self.request])


class PlanningWait:
    def __init__(self, inbox, allowed, read, *, on_busy=None):
        self.on_busy = on_busy
        self.inbox, self.allowed, self.read = inbox, allowed, read
        with inbox._db() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS planning_receipts(
                id TEXT PRIMARY KEY, result_digest TEXT NOT NULL)''')
            db.execute('''CREATE TABLE IF NOT EXISTS planning_claims(
                id TEXT PRIMARY KEY, observed_commit TEXT NOT NULL)''')
            db.execute("CREATE TABLE IF NOT EXISTS planning_unsent(id TEXT PRIMARY KEY, operation TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS planning_work(id TEXT PRIMARY KEY, operation TEXT NOT NULL)")
            db.execute("""CREATE TABLE IF NOT EXISTS planning_waits(
                id TEXT PRIMARY KEY, binding TEXT NOT NULL,
                state TEXT NOT NULL CHECK(state IN ('waiting','ready','cancelled')),
                observed_commit TEXT, request_json TEXT NOT NULL)""")

    def _lane(self, host, op, packet):
        if self.on_busy is None:
            return host.lane(op, packet)
        return host.lane(op, packet, on_busy=self.on_busy)

    def register(self, req):
        if self.allowed(req) is not True:
            raise PermissionError('request unavailable')
        with self.inbox._db() as db:
            db.execute('BEGIN IMMEDIATE')
            db.execute("INSERT OR IGNORE INTO planning_waits VALUES(?,?,'waiting',NULL,?)",
                       (req.identity,digest(asdict(req)),json.dumps(asdict(req),sort_keys=True)))
            self._state(db,req)
        return self.status(req)

    def _state(self, db, req):
        row = db.execute('SELECT binding,state FROM planning_waits WHERE id=?',(req.identity,)).fetchone()
        if not row or row[0] != digest(asdict(req)):
            raise ValueError('unregistered or changed request')
        return row[1]

    def recover(self, principal, environment, lead, *, unresolved=False):
        """Recover only references that remain authorized. Recheck before taking work."""
        with self.inbox._db() as db:
            if unresolved:
                rows = db.execute("""SELECT w.id,w.binding,w.state,w.request_json
                    FROM planning_waits w JOIN planning_claims c ON c.id=w.id
                    LEFT JOIN planning_receipts r ON r.id=w.id WHERE r.id IS NULL""").fetchall()
            else:
                rows = db.execute("""SELECT id,binding,state,request_json FROM planning_waits
                    WHERE state!='cancelled' AND id NOT IN (SELECT id FROM planning_claims)""").fetchall()
        for key, binding, state, encoded in rows:
            try:
                req = Request(**json.loads(encoded))
                if req.identity != key or binding != digest(asdict(req)):
                    raise ValueError('damaged wait record')
            except (TypeError, ValueError, UnicodeError, RecursionError):
                logging.getLogger(__name__).error('Skipped damaged planning wait during recovery')
                continue
            if (req.principal,req.environment,req.lead) != (principal,environment,lead):
                continue
            if self.allowed(req) is True:
                if unresolved:
                    state = self.status(req)
                    if state not in ('completion_unknown','cancelled_after_claim'):
                        continue
                yield req,state

    def cancel(self, req):
        if self.allowed(req) is not True:
            raise PermissionError('request unavailable')
        with self.inbox._db() as db:
            db.execute('BEGIN IMMEDIATE')
            self._state(db,req)
            db.execute("UPDATE planning_waits SET state='cancelled' WHERE id=?",(req.identity,))

    def observe(self, req):
        """Recheck the authoritative document after an event. Never trust event content."""
        with self.inbox._db() as db:
            if self._state(db,req) != 'waiting':
                return False
        if self.allowed(req) is not True:
            return False
        sha = self._verified_commit(req)
        if not sha or self.allowed(req) is not True:
            return False
        with self.inbox._db() as db:
            db.execute('BEGIN IMMEDIATE')
            if self._state(db,req) != 'waiting':
                return False
            db.execute("UPDATE planning_waits SET state='ready',observed_commit=? WHERE id=?",(sha,req.identity))
            return True

    def _verified_commit(self,req):
        doc = self.read(req.lead, {'initiative_id':req.initiative,'document':req.document})
        if not isinstance(doc,dict):
            return False
        sha = doc.get('repository_commit')
        if (doc.get('initiative_id') != req.initiative or doc.get('document') != req.document
                or doc.get('revision') != req.revision or not isinstance(doc.get('content'),str)
                or not isinstance(sha,str) or not re.fullmatch('[0-9a-f]{40}',sha)
                or (req.commit and req.commit != sha)):
            return False
        return sha

    def claim(self, req):
        """Single durable claim after admission. A lost acknowledgement never repeats the claim."""
        with self.inbox._db() as db:
            if self._state(db,req) != 'ready' or self._claimed(db,req):
                return False
        if self.allowed(req) is not True:
            return False
        sha = self._verified_commit(req)
        if not sha or self.allowed(req) is not True:
            return False
        if not self._take(req,sha):
            return False
        granted = False
        try:
            granted = self.allowed(req) is True and self.status(req) == 'completion_unknown'
            return granted
        finally:
            if not granted:
                self._release_unsent(req,sha)

    def _release_unsent(self,req,sha):
        with self.inbox._db() as db:
            db.execute('BEGIN IMMEDIATE')
            self._state(db,req)
            db.execute('DELETE FROM planning_claims WHERE id=? AND observed_commit=?',
                       (req.identity,sha))

            if not self._claimed(db,req):
                db.execute('DELETE FROM planning_work WHERE id=?',(req.identity,))
                db.execute('DELETE FROM planning_unsent WHERE id=?',(req.identity,))

    def _take(self,req,sha,work_op=None):
        with self.inbox._db() as db:
            db.execute('BEGIN IMMEDIATE')
            if self._state(db,req) != 'ready' or self._claimed(db,req):
                return False
            db.execute('INSERT INTO planning_claims VALUES(?,?)',(req.identity,sha))
            if work_op:
                db.execute('INSERT INTO planning_work VALUES(?,?)',(req.identity,work_op))
                db.execute('INSERT INTO planning_unsent VALUES(?,?)',(req.identity,work_op))
            return True

    @staticmethod
    def _claimed(db,req):
        return db.execute('SELECT 1 FROM planning_claims WHERE id=?',(req.identity,)).fetchone() is not None

    def on_change(self, principal, environment, lead, initiative, document):
        """A notification is a hint. Resolve every match through the authenticated reader."""
        changed=[]
        for req,state in self.recover(principal,environment,lead):
            if state=='waiting' and (req.initiative,req.document)==(initiative,document) and self.observe(req):
                changed.append(req.identity)
        return changed

    def status(self, req):
        """Expose a lost acknowledgement without making the work runnable again."""
        if self.allowed(req) is not True:
            raise PermissionError('request unavailable')
        with self.inbox._db() as db:
            db.execute('BEGIN')
            state = self._state(db, req)
            if db.execute('SELECT 1 FROM planning_receipts WHERE id=?',(req.identity,)).fetchone():
                return 'saved'
            if self._claimed(db, req):
                return 'cancelled_after_claim' if state == 'cancelled' else 'completion_unknown'
            return state

    def start_review(self, req, runtime, resolve_source, run, *, begin_work=None, reserve_work=None, work_op=None, ticket=None):
        """Reserve on the authenticated host's shared ledger before review."""
        if (runtime.principal,runtime.environment,runtime.lead)!=(req.principal,req.environment,req.lead):
            raise PermissionError('wrong runtime')
        if runtime.inbox.path != self.inbox.path:
            raise PermissionError('wrong wake journal')

        def prepare_helper(source,sha):
            task = runtime.reader.get('task',req.work)
            if (not task or task.get('task_id') != req.work or not task.get('charter_ref')
                    or source.get('charter_ref') != task['charter_ref']):
                raise PermissionError('unbound task budget')
            found=runtime.charters.chartered(task['charter_ref'])
            if not found:
                raise PermissionError('missing charter')
            charter,kind=found
            if req.lead not in charter.leads or source['data_scope'] not in charter.scopes:
                raise PermissionError('charter scope changed')
            # The same logical request cannot obtain fresh money on a retry
            # merely because an unrelated repository commit advanced.
            identity=['planning-review',asdict(req)]
            if ticket is not None:
                if not work_op or not reserve_work or not begin_work:
                    raise PermissionError('missing work authorization')
                identity.append(ticket)
            key='OB-wake-'+digest(identity).split(':')[-1][:40]
            return lambda: runtime.reserve(key,task,charter,kind)

        return self._with_admission(req,runtime.host,resolve_source,run,prepare_helper=prepare_helper,begin_work=begin_work,reserve_work=reserve_work,work_op=work_op)

    def _with_admission(self, req, host, resolve_source, run, *, prepare_helper=None, begin_work=None, reserve_work=None, work_op=None):
        """Use the existing host admission around a single read-only review.

        resolve_source is the trusted work reader, never a model-supplied packet.
        The caller still owns atomic budget/Stop checks at actual inference start.
        A clean return still requires reconcile() against a canonical saved reply.
        """
        if self.status(req) != 'ready':
            return False
        # Refresh outside the conversational slot. A document read must not hold a lane.
        sha = self._verified_commit(req)
        if not sha or self.allowed(req) is not True:
            return False
        source = resolve_source(req)
        self._check_source(req,source)
        with self._lane(host, self.publication_id(req,sha), source) as admission:
            if not admission:
                return False
            admission.check()
            if self.allowed(req) is not True:
                return False
            if not self._take(req,sha,work_op):
                return False
            # Only this claimant can prove that execution was never entered.
            # A crash or any exception inside run must retain the durable fence.
            entered = False
            uncertain = False
            release_work = release_unsent = None
            try:
                admission.check()
                if self.allowed(req) is not True or self.status(req) != 'completion_unknown':
                    return False
                reserve = prepare_helper(source,sha) if prepare_helper else None
                if reserve_work is not None:
                    release_work = reserve_work()
                if reserve is not None:
                    release_unsent = reserve()
                    # Unknown costs stay reserved. Never start a call if Stop or
                    # revocation arrived while the ledger lock was held.
                    admission.check()
                    if self.status(req) != 'completion_unknown':
                        return False
                try:
                    if begin_work is not None and begin_work(req,sha,admission) is not True:
                        return False
                except BeginUnknown:
                    uncertain = True
                    raise
                entered = True
                run(req,sha,admission)
            finally:
                if not entered:
                    if release_unsent is not None:
                        release_unsent()
                    if not uncertain:
                        if release_work is not None:
                            release_work()
                        self._release_unsent(req,sha)
            return True

    @staticmethod
    def _check_source(req,source):
        expected = dict(lead=req.lead, principal=req.principal,
                        environment=req.environment, data_scope='personal',
                        task_id=req.work, conversation_id=req.conversation)
        if not isinstance(source, dict) or any(source.get(k)!=v for k,v in expected.items()):
            raise PermissionError('review source mismatch')
        ref = source.get('source_ref')
        store = {'mc':'mc-floor','cos':'cos-history'}[req.lead]
        if not isinstance(ref,dict) or ref.get('store')!=store or ref.get('id')!=req.conversation+':'+req.request:
            raise PermissionError('review source mismatch')

    @staticmethod
    def publication_id(req,sha):
        return 'OB-publish-'+digest(['planning-review',asdict(req),sha]).split(':')[-1][:40]

    def reconcile(self,req,host,resolve_result):
        """Resolve from a trusted saved-result reader. Never dispatch or infer from a queue."""
        if self.status(req) not in ('completion_unknown','saved','cancelled_after_claim'):
            return False
        with self.inbox._db() as db:
            db.execute('BEGIN')
            self._state(db,req)
            row = db.execute('SELECT observed_commit FROM planning_claims WHERE id=?',
                             (req.identity,)).fetchone()
            if not row:
                return False
            sha = row[0]
        op = self.publication_id(req,sha)
        packet = resolve_result(op)
        if packet is None:
            return False
        self._check_source(req,packet)
        if (packet.get('id') != 'consult:'+op or not isinstance(packet.get('text'),str)
                or not packet['text'].strip() or self.allowed(req) is not True):
            return False
        if host.read(packet) is not True or self.allowed(req) is not True:
            return False
        receipt = digest([op,packet['text']])
        with self.inbox._db() as db:
            db.execute('BEGIN IMMEDIATE')
            if self._state(db,req) not in ('ready','cancelled') or not self._same_claim(db,req,sha):
                return False
            db.execute('INSERT OR IGNORE INTO planning_receipts VALUES(?,?)',(req.identity,receipt))
            return db.execute('SELECT result_digest FROM planning_receipts WHERE id=?',
                              (req.identity,)).fetchone()==(receipt,)

    @staticmethod
    def _same_claim(db,req,sha):
        return db.execute('SELECT observed_commit FROM planning_claims WHERE id=?',
                          (req.identity,)).fetchone()==(sha,)

    def publish_saved(self, req, host, resolve_result, *, publication=None):
        """Second admission after the review produced an immutable outbox result.

        Only the trusted resolver supplies the bound publication. Missing results,
        a busy lane and stopped work never trigger another inference.
        """
        if self.status(req) != 'completion_unknown':
            return False
        with self.inbox._db() as db:
            row = db.execute('SELECT observed_commit FROM planning_claims WHERE id=?',
                             (req.identity,)).fetchone()
        if not row:
            return False
        op = self.publication_id(req,row[0])
        packet = resolve_result(op)
        if packet is None:
            return False
        self._check_source(req,packet)
        if (packet.get('id') != 'consult:'+op or not isinstance(packet.get('text'),str)
                or not packet['text'].strip()):
            return False
        # A lost ACK can be settled by reading alone, even after a later edit.
        if host.read(packet):
            return self.reconcile(req,host,resolve_result)
        if self.allowed(req) is not True or self._verified_commit(req) != row[0]:
            return False
        expected = digest(packet)
        with self._lane(host, op, packet) as held:
            if not held or self.status(req) != 'completion_unknown':
                return False
            current = resolve_result(op)
            if not current or digest(current)!=expected or digest(packet)!=expected:
                return False
            # Serialize cancellation against the canonical append. No remote
            # reads here. A crash after append is settled by read-only reconcile.
            with self.inbox._db() as db:
                db.execute('BEGIN IMMEDIATE')
                if (self._state(db,req) != 'ready' or not self._same_claim(db,req,row[0])
                        or db.execute('SELECT 1 FROM planning_receipts WHERE id=?',
                                      (req.identity,)).fetchone()):
                    return False
                held.check()
                if digest(packet)!=expected or self.allowed(req) is not True:
                    return False
                bound=db.execute('SELECT operation FROM planning_work WHERE id=?',(req.identity,)).fetchone()
                if bool(bound) != (publication is not None):
                    return False
                with (publication(req,bound[0],packet['text']) if bound else nullcontext(True)) as granted:
                    if granted is not True:
                        return False
                    if bound:
                        # Consume the one write permit durably. An absent permit is
                        # unknown, never proof of failure or permission to retry.
                        if db.execute('DELETE FROM planning_unsent WHERE id=? AND operation=?',
                                      (req.identity,bound[0])).rowcount!=1:
                            return False
                        db.commit()
                        db.execute('BEGIN IMMEDIATE')
                        if (self._state(db,req)!='ready' or not self._same_claim(db,req,row[0])
                                or self.allowed(req) is not True
                                or db.execute('SELECT 1 FROM planning_receipts WHERE id=?',
                                              (req.identity,)).fetchone()):
                            return False
                    held.check()
                    if digest(packet)!=expected:
                        return False
                    host.write(packet)
                if host.read(packet) is not True:
                    raise RuntimeError('canonical write unconfirmed')
                db.execute('INSERT INTO planning_receipts VALUES(?,?)',
                           (req.identity,digest([op,packet['text']])))
                return True
