"""Offline iCloud conflict, recovery and freshness. No live Apple account."""
from dataclasses import replace
import os
import sqlite3
import subprocess
import sys

import pytest
from cryptography.fernet import Fernet

from core.shared_files.continuity import Continuity, Context, Device
from core.shared_files.providers import digest

mc, cos = Context('MC', 'fixture'), Context('CoS', 'fixture')
allow = lambda c, s, op: c in (mc, cos)


def unexpected(*args):
    raise AssertionError('unexpected device write')


@pytest.fixture(params=['Planning', 'Professional'])
def trial(request, tmp_path):
    space = request.param
    job = Continuity(tmp_path / 'journal', Fernet.generate_key(), mc.owner, allow)
    job.initialize()
    head = job.current(mc, space)
    return job, space, Device('fixture-' + space, head.path, head.data)


@pytest.fixture(params=['Planning', 'Professional'])
def timed(request, tmp_path, monkeypatch):
    now = {'t': 1_700_000_000.0}
    monkeypatch.setattr('core.shared_files.broker.time', lambda: now['t'])
    space = request.param
    job = Continuity(tmp_path / 'journal', Fernet.generate_key(), mc.owner, allow)
    job.initialize()
    head = job.current(mc, space)
    return job, space, Device('fixture-' + space, head.path, head.data), now


def versions(job):
    with job._db() as db:
        broker, bridges = job._latest(db)
        return broker, bridges


def test_disconnected_edits_preserve_both_and_ancestry(trial):
    job, space, device = trial
    origin = job.current(mc, space)
    cloud = job.edit(cos, space, origin.ref, b'cloud edit')
    status = job.tick(mc, space, replace(device, data=b'device edit'), unexpected)
    assert status == 'Conflict'
    broker, bridges = versions(job)
    conflicts = [v for v in broker.versions.values() if v.kind == 'Conflict']
    assert [v.data for v in conflicts] == [b'device edit']
    assert conflicts[0].parent == origin.ref
    assert broker.versions[origin.ref].data == origin.data
    assert job.current(mc, space).data == b'cloud edit'
    assert job.current(cos, space).ref == cloud.ref
    assert bridges[space].base == origin.ref or broker.heads[origin.file, False] == cloud.ref
    assert job.tick(mc, space, replace(device, data=b'device edit'), unexpected) == 'Owner reconciliation pending'
    assert [v.data for v in versions(job)[0].versions.values() if v.kind == 'Conflict'] == [b'device edit']


def test_restart_between_write_and_ack(trial, tmp_path):
    job, space, device = trial
    origin = job.current(mc, space)
    head = job.edit(cos, space, origin.ref, b'from cloud')
    apple = tmp_path / 'apple'
    apple.write_bytes(device.data)
    code = """
import os, sys
from pathlib import Path
from core.shared_files.continuity import Continuity, Context, Device
p, space, name = sys.argv[1:]
p = Path(p)
job = Continuity(p/'journal', sys.stdin.buffer.read(), 'fixture', lambda *a: True)
def crash(expected, data):
    assert (p/'apple').read_bytes() == expected.data
    (p/'apple').write_bytes(data)
    os._exit(37)
job.tick(Context('MC','fixture'), space, Device('fixture-'+space, name, (p/'apple').read_bytes()), crash)
"""
    result = subprocess.run(
        [sys.executable, '-B', '-c', code, str(tmp_path), space, device.name],
        input=job.key, timeout=15)
    assert result.returncode == 37 and apple.read_bytes() == head.data
    restarted = Continuity(job.path, job.key, mc.owner, allow)
    device = replace(device, data=apple.read_bytes())
    assert restarted.tick(mc, space, device, unexpected) == 'Verified'
    assert restarted.current(cos, space).data == head.data
    assert restarted.tick(mc, space, replace(device, data=b'from device'), unexpected) == 'Verified'
    assert restarted.current(mc, space).data == b'from device'


@pytest.mark.parametrize('change,status', [
    (dict(data=None), 'Placeholder'),
    (dict(name='renamed.md'), 'Owner reconciliation pending'),
    (dict(deleted=True), 'Owner reconciliation pending'),
])
def test_placeholder_rename_deletion_quarantine(trial, change, status):
    job, space, device = trial
    origin = job.current(mc, space)
    assert job.tick(mc, space, replace(device, **change), unexpected) == status
    assert job.current(mc, space) == origin
    if 'deleted' in change or 'name' in change:
        broker, _ = versions(job)
        assert origin.file in broker.pending
        assert job.current(cos, space).data == origin.data


def test_revoked_scope_hides_current(trial):
    job, space, device = trial
    origin = job.current(mc, space)
    job.authorize = lambda c, s, op: False
    with pytest.raises(PermissionError):
        job.current(mc, space)
    with pytest.raises(PermissionError):
        job.freshness(cos, space)
    with pytest.raises(PermissionError):
        job.tick(mc, space, replace(device, data=b'forbidden'), unexpected)
    job.authorize = allow
    assert job.current(mc, space) == origin
    if space == 'Professional':
        with pytest.raises(PermissionError):
            job.current(replace(mc, private=False), space)


def test_freshness_299_301_and_outage(timed, tmp_path):
    job, space, device, now = timed
    for lead in (mc, cos):
        view = job.freshness(lead, space)
        assert view['fresh'] is True and view['age_seconds'] == 0 and view['online'] is True
        assert 'digest' in view and job.current(lead, space).data == device.data
        assert view['source'] == device.identity and view['revision']
    now['t'] += 299
    for lead in (mc, cos):
        view = job.freshness(lead, space)
        assert view['fresh'] is True and view['age_seconds'] == 299
        assert view['digest'] == digest(job.current(lead, space).data)
    now['t'] += 2
    for lead in (mc, cos):
        view = job.freshness(lead, space)
        assert view['fresh'] is False and view['age_seconds'] == 301
        assert 'digest' not in view
        with pytest.raises(ValueError, match='unverified'):
            job.current(lead, space)
    now['t'] = 1_700_000_000.0
    job.note_access(mc, space, online=True, at=now['t'])
    assert job.current(mc, space).data == device.data
    job.note_access(mc, space, online=False)
    for lead in (mc, cos):
        assert job.freshness(lead, space)['online'] is False
        assert job.freshness(lead, space)['fresh'] is False
        with pytest.raises(ValueError, match='unverified'):
            job.current(lead, space)
    archive = tmp_path / 'archive'
    key = Fernet.generate_key()
    job.backup(archive, key)
    restored = Continuity(tmp_path / 'restored', Fernet.generate_key(), mc.owner, allow)
    restored.initialize(archive, key)
    with pytest.raises(ValueError, match='unverified'):
        restored.current(mc, space)
    assert restored.freshness(cos, space)['online'] is False
    assert 'digest' not in restored.freshness(cos, space)
