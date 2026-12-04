"""Activation fail-closed checks; no database, files from the host or provider."""
import json
import sys
import pytest
from services.agent_coordinator import job_start_main


def test_disabled_config_never_reads_dsn_or_constructs_resolver(tmp_path,monkeypatch,capsys):
    config=tmp_path/'disabled.json'
    config.write_text(json.dumps({'enabled':False,'dsn_file':'/must-not-open','resolver':{}}))
    monkeypatch.setattr(sys,'argv',['job-start','--config',str(config)])
    def forbidden(*a,**kw):
        raise AssertionError('disabled runtime accessed its execution configuration')
    monkeypatch.setattr(job_start_main,'LocalJobResolver',forbidden)
    monkeypatch.setattr(job_start_main,'Connect',forbidden)
    assert job_start_main.main()==0
    assert capsys.readouterr().out=='job-start coordinator disabled\n'


def test_initial_registration_requires_old_writer_drain_gate(tmp_path,monkeypatch):
    config=tmp_path/'unqualified.json'
    config.write_text(json.dumps({'enabled':True,'old_inline_starts_drained':False}))
    monkeypatch.setattr(sys,'argv',['job-start','--config',str(config)])
    with pytest.raises(ValueError,match='old inline starts must be drained'):
        job_start_main.main()
