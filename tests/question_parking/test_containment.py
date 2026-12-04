"""Actual root Operator/ownership store; synthetic engine only, no Docker proof."""
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
import sys
import pytest
sys.path.insert(0,str(Path('/Users/vanstedum/Projects/personal-ai-agents/_working/init0024-foundation-dev/tests/agent_executor_operator')))
from test_operator import rig
from services.agent_executor_operator.question_parking import ParkingObserver


def test_real_terminal_schema_measured_and_no_extra_starts(rig):
    op,intent,permit,_,_=rig
    op.launch(intent,permit()); terminal=op.terminate(intent,'authority')
    observer=ParkingObserver(op); proof=observer.read(intent)
    assert proof.minutes is not None
    assert Decimal(proof.minutes)==Decimal(terminal.ended_ns-terminal.started_ns)/Decimal(60_000_000_000)
    assert observer.validate(proof) is proof
    assert all(c['starts']==1 for c in op.engine.all())
    with pytest.raises(ValueError,match='untrusted'):observer.validate(replace(proof))


def test_running_or_descendant_unknown_cannot_release_slot(rig):
    op,intent,permit,_,_=rig;op.launch(intent,permit());observer=ParkingObserver(op)
    with pytest.raises(ValueError,match='pending'):observer.read(intent)
    op.engine.bad_stop=True;op.terminate(intent,'authority')
    with pytest.raises(ValueError,match='pending'):observer.read(intent)
    assert len(op.store.active())==1


def test_original_terminal_rechecked_and_boot_change_refused(rig):
    op,intent,permit,_,_=rig;op.launch(intent,permit());op.terminate(intent,'authority')
    observer=ParkingObserver(op);proof=observer.read(intent)
    op.clock.boot_id='different-boot'
    with pytest.raises(ValueError,match='boot_changed'):observer.validate(proof)
    with pytest.raises(ValueError,match='pending'):observer.read(intent)
