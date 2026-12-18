"""No live operations. A refresh is a hint, never an authority."""
from types import SimpleNamespace
from threading import Event

import pytest

from core.lead_wake.inbox import Inbox
from core.lead_wake.planning_host import PlanningHost
from core.lead_wake.planning_wait import Request
from scripts.operations.planning_refresh_notice import emit


def test_notice_refuses_skips_redirects_and_malformed_files(tmp_path):
    tree = tmp_path / 'tree'
    tree.mkdir()
    directory = tmp_path / 'wake-notice'
    directory.mkdir()
    status = tree / 'PLANNING_STATUS.txt'
    for s in ('status=skipped', 'status=ok', 'status=ok commit=none', 'x'*4096):
        status.write_text(s)
        assert not emit(tmp_path)
        assert not list(directory.iterdir())
    status.unlink()
    status.symlink_to(tree/'missing')
    with pytest.raises(OSError):
        emit(tmp_path)
    assert not list(directory.iterdir())


@pytest.mark.parametrize('lead', ['mc','cos'])
@pytest.mark.parametrize('cancelled', [True, False])
def test_recover_after_lost_receipt_only_while_authorized(tmp_path,lead,cancelled):
    req = Request('owner','dev',lead,'chat','task','turn','INIT-2026-0001',
                  'README.md','sha256:'+'a'*64)
    runtime = SimpleNamespace(environment='dev',principal='owner',lead=lead,
                              inbox=Inbox(tmp_path/'i.db',None),host=object())
    access = [True]
    calls = []
    recovered = Event()
    checked = Event()

    def allowed(r):
        checked.set()
        return access[0] and r == req

    def read(*a,**kw):
        assert access[0]
        return dict(initiative_id=req.initiative,document=req.document,content='test',
                    repository_commit='b'*40,revision=req.revision)

    def publish(wait,r,*a):
        calls.append(r)
        recovered.set()

    def review(*a,**kw):
        calls.append('duplicate inference')

    def resolve(op):
        assert cancelled
        return dict(lead=lead, principal='owner',environment='dev',data_scope='personal',
                    task_id='task',conversation_id='chat',id='consult:'+op,text='already saved',
                    source_ref=dict(store='mc-floor' if lead=='mc' else 'cos-history',id='chat:turn'))

    def read_saved(packet):
        calls.append('read existing')
        recovered.set()
        return True

    runtime.host = SimpleNamespace(read=read_saved)

    def create():
        return PlanningHost(runtime,directory=tmp_path,client=SimpleNamespace(planning_initiatives=read),
                            allowed=allowed,gate=SimpleNamespace(actor=lead,review=review,publish=publish),
                            source=None,review=None,result=resolve,publication=None,ask_number=lambda _:1)
    initial=create()
    initial.driver.register(req)
    assert initial.wait.observe(req)
    assert initial.wait.claim(req)
    if cancelled:
        initial.wait.cancel(req)
    access[0]=False
    checked.clear()
    resumed=create()
    resumed.worker.start()
    try:
        assert checked.wait(3)
        assert not calls
        pulse=tmp_path/'refresh'
        pulse.write_bytes(b'invalid')
        assert not resumed.after_pass()
        pulse.unlink()
        pulse.symlink_to(tmp_path/'i.db')
        assert not resumed.after_pass()
    finally:
        resumed.driver.close()
        resumed.worker.join(3)
    assert not calls
    access[0]=True
    final=create()
    final.worker.start()
    try:
        assert recovered.wait(3)
    finally:
        final.driver.close()
        final.worker.join(3)
    assert calls==(['read existing'] if cancelled else [req])
    assert final.wait.status(req)==('saved' if cancelled else 'completion_unknown')
    runtime.environment='prod'
    with pytest.raises(PermissionError):
        create()
