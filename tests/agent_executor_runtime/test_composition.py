"""Concrete composition seams; physical components are explicitly synthetic here."""
from types import SimpleNamespace
from pathlib import Path
import pytest
from services.agent_executor_runtime import factory
from services.agent_executor_operator.core import Operator
from services.agent_executor_operator.store import Store
from services.agent_executor_operator.profile import Profile
from services.agent_executor_runtime.closure import RuntimeClosure
from services.agent_executor_runtime.authority import LaunchAuthority
from core.mc_delegation_runner import container_backend as contracts


def test_watchdog_uses_same_original_store_profile_and_cannot_authorize(tmp_path,monkeypatch):
    profile=Profile('principal','repo','a'*40,'sha256:'+'1'*64,'sha256:'+'2'*64,
        'sha256:'+'3'*64,'sha256:'+'4'*64,'sha256:'+'5'*64,'checkout','worker','relay')
    store=Store(tmp_path/'physical');clock=object();engine=object()
    physical=factory.Physical(store,clock,engine,profile,RuntimeClosure(str(tmp_path),profile,'host','operator'))
    monkeypatch.setattr(factory,'physical',lambda config:physical) # SYNTHETIC physical seam only.
    config=SimpleNamespace(document={'operator_id':'operator'})
    first=factory.compose_watchdog(config);second=factory.compose_watchdog(config)
    assert type(first) is Operator and first.store is store and first.engine is engine and first.clock is clock
    assert first.profiles==(profile,) and first.operator_id=='operator'
    assert first.session!=second.session and not first.qualification(profile,None)
    authority=object.__new__(LaunchAuthority) # Synthetic construction; no authorization asserted.
    authority.ownership=store;authority.clock=clock;authority.profile=profile;authority.closure=physical.closure
    authority.host_id='host';authority.runner_id='host:runner'
    host=SimpleNamespace(host_id='host',runner_id='host:runner',principal='principal',environment='dev')
    assert not authority.binds(contracts.Backend(first,'operator',profile.digest),host)
    first.qualification=authority.qualified
    assert authority.binds(contracts.Backend(first,'operator',profile.digest),host)
    assert not authority.binds(contracts.Backend(first,'other-operator',profile.digest),host)


def test_watchdog_unit_is_independent_and_templates_are_inert():
    root=Path(factory.__file__).parent/'units'
    files=[p for p in root.glob('*.service') if 'reviewer' not in p.name];assert len(files)==4
    watchdog=next(p.read_text() for p in files if 'watchdog' in p.name)
    controller=next(p.read_text() for p in files if 'controller' in p.name)
    assert 'PartOf=' not in watchdog and 'BindsTo=' not in watchdog
    assert 'agent_executor_runtime watchdog' in watchdog
    assert 'agent_executor_runtime controller' in controller
    assert 'agent_executor_runtime admissions' in next(p.read_text() for p in files if 'admissions' in p.name)
    assert 'minimoi-executor-watchdog.service' in controller
    assert 'User=root' in watchdog and 'User=root' in controller
