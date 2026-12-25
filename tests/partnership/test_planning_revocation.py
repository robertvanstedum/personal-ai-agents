from contextlib import contextmanager
from core.lead_wake.hosts import Admission
from services.helper_seats.spend import CapReached
from tests.partnership.test_helper_ask import rig
from tests.partnership.test_lead_return_runtime import setup


def test_budget_replay(rig,tmp_path):
    rt,wake,calls=setup(rig,tmp_path)
    op=wake['operation_id']
    def capped(*_):
        raise CapReached('day')
    rt.reserve=capped
    assert rt.pass_once()==[(op,'budget_blocked')]
    packet=wake['packet']
    receipt=rt.inbox.deliver(op,wake['bundle_digest'],task_id=packet['task_id'],
                            kind=packet['kind'],attempt=2)
    assert receipt and rt.inbox.status(op)=='budget_blocked'
    assert not rt.inbox.pending() and not rt.pass_once() and not calls


def test_access_lost_after_reservation(rig,tmp_path):
    rt,wake,calls=setup(rig,tmp_path)
    active=[True]
    def check():
        if not active[0]:
            raise PermissionError('access lost')
    @contextmanager
    def lane(*_):
        yield Admission(check)
    rt.host.lane=lane
    reserve=rt.reserve
    def revoke(*args):
        refund=reserve(*args)
        active[0]=False
        return refund
    rt.reserve=revoke
    result=rt.pass_once()
    assert not calls
    assert result==[(wake['operation_id'],'superseded')]
    assert rt.ledger_for(None).spent_today()==0
    active[0]=True
    assert not rt.pass_once() and not calls


def test_revoked_during_inference_holds_commit_until_reauthorized(rig,tmp_path):
    rt,wake,calls=setup(rig,tmp_path)
    allowed=[True]
    def check():
        if not allowed[0]:
            raise PermissionError('access lost')
    @contextmanager
    def lane(*_):
        yield Admission(check)
    rt.host.lane=lane
    review=rt.reviewer
    def revoke(*args):
        result=review(*args)
        allowed[0]=False
        return result
    rt.reviewer=revoke
    op=wake['operation_id']
    assert rt.pass_once()==[(op,'unavailable')]
    assert rt.publication(op) is None
    assert rt.pass_once()==[(op,'unavailable')]
    assert len(calls)==1
    allowed[0]=True
    assert rt.pass_once()==[(op,'committed')]
    assert len(calls)==1


def test_lost_provider_ack_keeps_estimate_until_verified(rig,tmp_path):
    def fail(*args):
        raise ConnectionError('unknown execution')
    rt,wake,_=setup(rig,tmp_path,reviewer=fail)
    op=wake['operation_id']
    assert rt.pass_once()==[(op,'uncertain')]
    assert rt.ledger_for(None).spent_today()==rt.review_bound
    with rt.inbox._db() as db:
        claim=db.execute('select claim_id from reviews where operation_id=?',(op,)).fetchone()[0]
    result=dict(verdict='approve',reasons='reviewed',answer='verified response')
    rt.inbox.save_review(op,claim,result)
    assert rt.inbox.review(op)==result
    assert rt.ledger_for(None).spent_today()==rt.review_bound
