from dataclasses import replace
from threading import Thread, Event
import pytest
from core.lead_wake.inbox import Inbox
from core.lead_wake.planning_wait import PlanningWait, Request
from core.lead_wake.wake_driver import WakeDriver


@pytest.mark.parametrize('lead', ['mc','cos'])
@pytest.mark.parametrize('mode', ['already_visible','restart','change'])
def test_background(tmp_path, lead, mode):
    req = Request('owner','dev',lead,'A','W','R','INIT-2026-0001','README.md','sha256:'+'a'*64)
    visible, checked, busy, done = (Event() for _ in range(4))
    seen = []
    def read(*_):
        available = visible.is_set()
        checked.set()
        if available:
            return dict(repository_commit='b'*40,revision=req.revision,document=req.document,
                        initiative_id=req.initiative,content='sample')
    def reopen():
        return PlanningWait(Inbox(tmp_path/'wake.db',None),lambda r: True,read)
    def review(r):
        if not busy.is_set():
            busy.set()
            return False
        if wait.claim(r):
            seen.append(r)
            done.set()
    wait = reopen()
    driver = WakeDriver(wait,'owner','dev',lead,review)
    with pytest.raises(PermissionError):
        driver.register(replace(req,principal='other'))
    if mode == 'restart':
        driver.register(req)
        driver.close()
        wait = reopen()
        driver = WakeDriver(wait,'owner','dev',lead,review)
    if mode != 'change':
        visible.set()
    t = Thread(target=driver.run,daemon=True)
    t.start()
    try:
        if mode != 'restart':
            driver.register(req)
        if mode == 'change':
            assert checked.wait(3)
            visible.set()
            driver.source_changed()
        assert busy.wait(3)
        driver.capacity_available()
        assert done.wait(3)
        driver.source_changed()
        assert wait.status(req) == 'completion_unknown'
        assert list(wait.recover(*driver.scope)) == []
    finally:
        driver.close()
        t.join(3)
    assert not t.is_alive()
    assert seen == [req]


def test_cos_foreground_while_driver_holds_review(tmp_path):
    from core.lead_wake.lane import Lane
    from tests.partnership.test_lead_return_publication import rig, send
    r = rig(tmp_path)
    lane = Lane(tmp_path/'lanes', environment='dev', lead='cos', split=True)
    host = r.dest.host
    host.execution_lane = lane
    b = r.history.create('Independent')['conversation_id']
    req = Request('robert','dev','cos',r.p['conversation_id'],r.p['task_id'],
                  r.p['source_turn_id'],'INIT-2026-0001','README.md','sha256:'+'a'*64)
    visible, waiting, reviewing, finish = (Event() for _ in range(4))
    def read(*_):
        if not visible.is_set():
            waiting.set()
            return None
        return dict(repository_commit='b'*40,revision=req.revision,document=req.document,
                    initiative_id=req.initiative,content='sample')
    wait = PlanningWait(r.inbox,lambda _:r.allowed[0],read)
    def run(*_):
        reviewing.set()
        finish.wait(5)
        raise ConnectionError('lost confirmation')
    driver = WakeDriver(wait,'robert','dev','cos',
                        lambda item: wait._with_admission(item,host,lambda _:r.p,run))
    def answer(tid):
        with lane.hold(blocking=False,conversation_id=b) as held:
            assert held
            r.history.begin(send(b,tid))
            r.history.answer(b,tid,'Saved in B')
    driver.register(req)
    t = Thread(target=driver.run,daemon=True)
    t.start()
    try:
        assert waiting.wait(3)
        answer('t-000000000002')
        visible.set()
        driver.source_changed()
        assert reviewing.wait(3)
        answer('t-000000000003')
    finally:
        finish.set()
        driver.close()
        t.join(3)
    assert not t.is_alive()
    saved = r.history.turns(b)['items']
    assert [i['turn_id'] for i in saved] == ['t-000000000002','t-000000000003']
    assert all(i['status']=='answered' and i['reply_text']=='Saved in B' for i in saved)
    assert wait.status(req)=='completion_unknown'
