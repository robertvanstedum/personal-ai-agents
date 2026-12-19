"""Native conversation lanes and canonical stores for service-origin returns.

No fake user message, runtime session or action/tool binding is created.
Current account access is checked by a host-supplied validator on every operation.
"""
from contextlib import contextmanager
from core.canonical_json import digest
import hashlib
import uuid
from contextvars import ContextVar
from core.lead_wake.inbox import StaleWake, Conflict


def source_ids(packet, lead):
    ref=packet['source_ref']
    if ref['store'] != {'mc':'mc-floor','cos':'cos-history'}[lead]:
        raise StaleWake('wrong canonical source')
    parts=ref['id'].split(':')
    if len(parts)!=2 or not all(parts):
        raise StaleWake('invalid canonical source')
    return parts


class Admission:
    def __init__(self, check): self.check=check


class MCHost:
    def __init__(self, *, conversations, floor, ledger, principal, environment, access, run_end=None):
        self.conversations,self.floor,self.ledger=conversations,floor,ledger
        self.principal,self.environment,self.access=principal,environment,access
        self.run_end=run_end   # the relay's signed end receipt for a run: settles a turn whose stream was lost, on proof only
        self._claim=ContextVar("mc_return_claim",default=None)

    def _bound(self,p):
        if (p['lead']!='mc' or p['environment']!=self.environment or p['data_scope']!='personal'
                or p.get('principal',self.principal)!=self.principal or not self.access(self.principal)):
            raise PermissionError('current disclosure unavailable')
        cid,tid=source_ids(p,'mc')
        from minimoi_portal.guild_ui.conversations import ID_RE
        if not ID_RE.fullmatch(cid):raise StaleWake('invalid conversation')
        conv=self.conversations._read(cid,self.principal)
        if not conv or conv['principal']!=self.principal or conv.get('archived'):
            raise PermissionError('conversation unavailable')
        floor=self.floor.for_floor(conv['notes_floor'])
        if floor.get_owner_note(tid,self.principal) is None:
            raise PermissionError('canonical owner source unavailable')
        return floor

    def review_available(self, cid):
        return self.ledger.review_available(self.principal, cid)

    @contextmanager
    def lane(self, op, p, *, on_busy=None):
        cid,tid=source_ids(p,'mc')
        with self.conversations._lock(): self._bound(p)
        if self.run_end is not None and hasattr(self.ledger,'settle_unknown'):
            # A portal restart leaves the origin turn 'unknown' forever; settle it only on the runtime's signed receipt.
            try:self.ledger.settle_unknown(principal=self.principal,conversation_id=cid,note_request_id=tid,run_end=self.run_end)
            except Exception:pass
        # Fresh service admission identity permits reconciliation attempts; the
        # durable inbox claim, not this lane identity, controls one inference.
        key='OB-wake-'+hashlib.sha256((op+uuid.uuid4().hex).encode()).hexdigest()[:40]
        admission=self.ledger.admit_service_review(principal=self.principal,conversation_id=cid,
                          source_note_request_id=tid,operation_id=key)
        if admission.result!='claimed':
            # A missing or uncertain origin also returns busy, without a blocker.
            if on_busy and (admission.result == 'queue_pending' or
                            (admission.result == 'busy' and admission.entry is not None)):
                on_busy(cid)
            yield None
            return
        def check():
            # A healthy ledger lease alone cannot authorize another disclosure.
            with self.conversations._lock():
                self._bound(p)
            if not self.ledger.heartbeat(admission.claim):
                raise RuntimeError('conversation lane lost')
        try:
            with self.ledger.held(admission.claim):
                token=self._claim.set(admission.claim)
                try:yield Admission(check)
                finally:self._claim.reset(token)
        finally:
            # No agent-runtime call was issued. An uncertain gateway review is
            # fenced by its inbox claim and need not pause future owner chat.
            self.ledger.finish(admission.claim,'not_sent',{'reason':'service_review_released'})

    def read(self,p):
        from minimoi_portal.guild_ui.stores import MASTER_CRAFTSMAN
        with self.conversations._lock():
            floor=self._bound(p)
            note=floor.get_note(p['id'])
            if note is None:return False
            if note['text']!=p['text'] or note['who']!=MASTER_CRAFTSMAN.id:
                raise Conflict('canonical note differs')
            return True

    def inline_answer(self, candidate):
        from minimoi_portal.guild_ui.stores import MASTER_CRAFTSMAN
        with self.conversations._lock():
            floor = self._bound(candidate)
            _, tid = source_ids(candidate, 'mc')
            key = 'mc-' + hashlib.sha256(tid.encode('utf-8')).hexdigest()[:40]
            note = floor.get_note(key)
            if note is None or note['who'] != MASTER_CRAFTSMAN.id:
                return None
            return key, note['text']

    def write(self,p):
        from minimoi_portal.guild_ui.stores import MASTER_CRAFTSMAN
        with self.conversations._lock():
            floor=self._bound(p)
            claim=self._claim.get()
            if claim is None:raise RuntimeError('canonical lane required')
            with self.ledger._tx(self.principal) as cur:
                cur.execute("SELECT 1 FROM guild.mc_turn_ledger WHERE id=%s AND principal=%s AND state='claimed' "
                            "AND claim_token=%s AND claim_generation=%s AND conversation_id=%s "
                            "AND kind='lead_review' AND lease_until>clock_timestamp() FOR UPDATE",
                            (claim.ledger_id,self.principal,claim.token,claim.generation,source_ids(p,'mc')[0]))
                if cur.fetchone() is None:raise RuntimeError('canonical lane lost')
                result=floor.add_note(p['id'],p['text'],MASTER_CRAFTSMAN,page='mc',transaction=cur.connection)
                if result.outcome!='kept':raise Conflict('canonical write differs')


class CoSHost:
    def __init__(self, *, history, lane, principal, environment, access, settled):
        if lane is None:raise ValueError('shared CoS lane required')
        self.history,self.execution_lane,self.settled=history,lane,settled
        self._publication = ContextVar("cos_publication", default=None)
        self.principal,self.environment,self.access=principal,environment,access

    def _bound(self,p):
        from core import durable_files as fsio
        cid,tid=source_ids(p,'cos')
        if (p['lead']!='cos' or p['environment']!=self.environment or p['data_scope']!='personal'
                or self.history.environment!=self.environment or p.get('principal',self.principal)!=self.principal or not self.access(self.principal)):
            raise PermissionError('current disclosure unavailable')
        conv=self.history.conversation(cid)
        if (not conv or conv['private'] or conv['read_only'] or conv['environment']!=self.environment
                or conv['data_scope']!='personal'):
            raise PermissionError('conversation unavailable')
        source=self.history._turn_locked(cid,tid)
        if source['status']=='pending':raise RuntimeError('source turn unsettled')
        return cid

    def review_available(self, cid):
        with self.execution_lane.hold(blocking=False, conversation_id=cid, review=True) as held:
            return bool(held)

    @contextmanager
    def lane(self, op, p, *, on_busy=None):
        from domains.cos.history import _fold
        from core import durable_files as fsio
        split = getattr(self.execution_lane, "split", False) is True
        cid, _ = source_ids(p, "cos")
        scope = dict(conversation_id=cid, review=True) if split else {}
        with self.execution_lane.hold(blocking=False, **scope) as acquired:
            if not acquired:
                if on_busy:
                    on_busy(cid)
                yield None
                return
            with self.history._locked():
                self._bound(p)
                turns = self.history.root / "turns"
                paths = [self.history._turns_path(cid)] if split else turns.glob("*.jsonl")
                pending = not self.settled(p["source_ref"]) or any(
                    t["status"] == "pending" for path in paths
                    for t in _fold(fsio.read_stream(path)).values())
            if pending:
                yield None
                return
            if not split:
                def check_current():
                    with self.history._locked():
                        self._bound(p)
                yield Admission(check_current)
                return
            # A review slot is not permission to write. Bind a publication to
            # the exact packet under the live lock, even across copied contexts.
            live = [True]
            expected = digest(p)
            def check():
                if not live[0] or digest(p) != expected:
                    raise RuntimeError("review admission expired or changed")
                with self.history._locked():
                    self._bound(p)
            token = self._publication.set((op, expected, check))
            try:
                yield Admission(check)
            finally:
                live[0] = False
                self._publication.reset(token)

    def inline_answer(self, candidate):
        with self.history._locked():
            cid = self._bound(candidate)
            _, tid = source_ids(candidate, 'cos')
            turn = self.history._turn_locked(cid, tid)
            if turn['status'] not in ('answered', 'recovered'):
                return None
            return cid+':'+tid, turn['reply_text']

    @staticmethod
    def note(p):
        return {'schema':'minimoi.cos.stream_note/1','note_id':p['id'],
                'conversation_id':p['conversation_id'],'kind':'consult',
                'created_at':p['created_at'],'text':p['text']}

    def read(self,p):
        from core import durable_files as fsio
        with self.history._locked():
            cid=self._bound(p)
            for row in fsio.read_stream(self.history._notes_path(cid)):
                if row['note_id']==p['id']:
                    if row!=self.note(p):raise Conflict('canonical note differs')
                    return True
            return False

    def write(self,p):
        from core import durable_files as fsio
        from domains.cos.store import contracts
        if getattr(self.execution_lane, "split", False) is True:
            held = self._publication.get()
            if (not held or p.get("id") != "consult:" + held[0] or digest(p) != held[1]
                    or p.get("conversation_id") != source_ids(p, "cos")[0]):
                raise RuntimeError("bound publication required")
            held[2]()
        note=self.note(p)
        if contracts.errors('conversation','stream_note',note):raise ValueError('invalid canonical note')
        with self.history._locked():
            cid=self._bound(p)
            path=self.history._notes_path(cid)
            for row in fsio.read_stream(path):
                if row['note_id']==p['id']:
                    if row!=note:raise Conflict('canonical note differs')
                    return
            self.history._append_verified(path,note)
