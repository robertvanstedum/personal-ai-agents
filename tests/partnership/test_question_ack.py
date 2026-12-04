"""Canonical ACK refusal/schema tests; no fake receipt is executable authority."""
from types import SimpleNamespace
import pytest
from services.partnership_tasks.question_ack import AckWriter,validate_writer,complete,KIND
from services.partnership_tasks.journal import Refused
from services.partnership_tasks import contracts
from tests.partnership.synth import service,Flow,cmd


def test_absent_concrete_bridge_refuses():
    with pytest.raises(Refused,match='question_bridge_unavailable'):
        complete(SimpleNamespace(_ack_bridge=None,_ack_writer=None),'Q-any','OB-any')

def test_final_writer_validation_cannot_be_called_without_locked_snapshot():
    with pytest.raises(Refused,match='question_ack_writer_not_locked'):
        validate_writer(object(),'OB-qresume-'+'a'*40)

def test_ack_never_generic_submit(tmp_path):
    svc=service(tmp_path);tid=Flow(svc).promoted_task()
    r=svc.submit(cmd(KIND,'task',tid,dict(question_id='Q-00000000-0000-0000-0000-000000000000',
        operation_id='OB-qresume-'+'a'*40)),'tok-principal')
    assert r['code']=='trusted_question_service_required'

def test_ack_schema_closed_and_no_grant_or_receipt_body():
    doc=dict(schema='minimoi.question_resume_ack/1',operation_id='OB-qresume-'+'a'*40,
        question_id='Q-00000000-0000-0000-0000-000000000000',task_id='TK-example',
        prepare_receipt_digest='sha256:'+'b'*64,target_revision=2,target_fence=1)
    assert not contracts.errors('records','question_resume_ack',doc)
    assert contracts.errors('records','question_resume_ack',dict(doc,children_stopped=True))
    assert contracts.errors('records','question_resume_ack',dict(doc,target_revision=0))


def test_unpinned_binding_never_becomes_writer(tmp_path):
    svc=service(tmp_path)
    q=SimpleNamespace(service=svc,principal='principal',pin=SimpleNamespace(environment='synthetic'))
    w=AckWriter(None,'tok-principal','wrong-id','id','secret','principal',1,'rt','i','s')
    with pytest.raises(Refused,match='question_ack_writer_refused'):w.binding(q,svc._clock(),'personal')
