from concurrent.futures import ThreadPoolExecutor
from threading import Event
import pytest
from core.lead_wake.lane import Lane, serialize_cos, configured_cos_lane


def test_normal_turn_and_review_use_the_same_lock(tmp_path,monkeypatch):
    monkeypatch.setenv('COS_LEAD_WAKE','1')
    monkeypatch.setenv('COS_EXECUTION_LANE_DIR',str(tmp_path))
    monkeypatch.setenv('COS_STORE_ENVIRONMENT','synthetic')
    entered,finish=Event(),Event()
    @serialize_cos
    def owner():
        entered.set()
        assert finish.wait(3)
    with ThreadPoolExecutor(max_workers=1) as pool:
        pending=pool.submit(owner)
        assert entered.wait(3)
        with Lane(tmp_path,environment='synthetic',lead='cos').hold(blocking=False) as held:
            assert held is False
        finish.set();pending.result()
    with configured_cos_lane().hold(blocking=False) as held:
        assert held is True


def test_review_blocks_normal_turn_until_release(tmp_path,monkeypatch):
    monkeypatch.setenv('COS_LEAD_WAKE','1')
    monkeypatch.setenv('COS_EXECUTION_LANE_DIR',str(tmp_path))
    monkeypatch.setenv('COS_STORE_ENVIRONMENT','synthetic')
    entered,trying=Event(),Event()
    @serialize_cos
    def owner():entered.set()
    def attempt():trying.set();owner()
    with ThreadPoolExecutor(max_workers=1) as pool:
        with configured_cos_lane().hold(blocking=False) as held:
            assert held
            pending=pool.submit(attempt)
            assert trying.wait(3)
            assert not entered.is_set()
        pending.result(timeout=3)
    assert entered.is_set()


def test_enabled_without_persistent_config_fails_closed():
    with pytest.raises(RuntimeError):configured_cos_lane({'COS_LEAD_WAKE':'1'})
    assert configured_cos_lane({}) is None


def test_owner_slot_rejects_wrong_session_and_releases_on_error(tmp_path, monkeypatch):
    from contextvars import copy_context
    from threading import Lock
    from core.lead_wake import lane
    trial = Lane(tmp_path, environment="dev", lead="cos", split=True)
    monkeypatch.setattr(lane, "configured_cos_lane", lambda: trial)

    @serialize_cos
    def owner(**kwargs):
        raise AssertionError("must not reach another conversation")

    process = Lock()
    with pytest.raises(RuntimeError, match="identity changed"):
        with lane.owner_execution(process, {"conversation_id": "A"}, "owner"):
            stale = copy_context()
            owner(channel="html_text", conversation_id="B")
    with pytest.raises(RuntimeError, match="identity changed"):
        stale.run(owner, channel="html_text", conversation_id="owner")
    assert not process.locked()
    with Lane(tmp_path, environment="dev", lead="cos").hold(blocking=False) as held:
        assert held


def test_partial_open_failure_releases_earlier_locks(tmp_path, monkeypatch):
    from core.lead_wake import lane
    trial = Lane(tmp_path, environment="dev", lead="cos", split=True)
    calls = []
    real = lane.os.open

    def fail_second(path, *args):
        calls.append(path)
        if len(calls) == 2:
            raise OSError("unavailable")
        return real(path, *args)

    with monkeypatch.context() as patch:
        patch.setattr(lane.os, "open", fail_second)
        with pytest.raises(OSError, match="unavailable"):
            with trial.hold(blocking=False, conversation_id="A"):
                pytest.fail("must fail closed")
    with Lane(tmp_path, environment="dev", lead="cos").hold(blocking=False) as held:
        assert held


def test_admission_factories_require_consistent_staging(tmp_path, monkeypatch):
    from minimoi_portal.guild_ui.services import _turn_ledger
    from core.lead_wake.admission import configured_split
    env = dict(MINIMOI_SPLIT_ADMISSION="1", MINIMOI_ROLE="standby", MINIMOI_ENV="staging",
               PARTNERSHIP_ENVIRONMENT="dev", MC_HELPER_RETURN="1", COS_HELPER_RETURN="1",
               COS_LEAD_WAKE="1", COS_EXECUTION_LANE_DIR=str(tmp_path), COS_STORE_ENVIRONMENT="dev",
               MINIMOI_MC_TOOLS_ENV="dev")
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    assert _turn_ledger(lambda: None, None).split
    lane = configured_cos_lane(env)
    with lane.hold(blocking=False, conversation_id="a", review=True) as held:
        assert held
        peer = configured_cos_lane(env)
        with peer.hold(blocking=False, conversation_id="a") as same:
            assert not same
        with peer.hold(blocking=False, conversation_id="b") as other:
            assert other
    for key in ("MINIMOI_SPLIT_ADMISSION", "MINIMOI_ROLE", "MINIMOI_ENV", "PARTNERSHIP_ENVIRONMENT"):
        for lead in ("mc", "cos"):
            with pytest.raises(RuntimeError):
                configured_split({**env, key: "prod"}, lead)
    for key in ("COS_HELPER_RETURN", "COS_STORE_ENVIRONMENT", "COS_LEAD_WAKE"):
        with pytest.raises(RuntimeError):
            configured_cos_lane({**env, key: "0"})
    monkeypatch.setenv("MINIMOI_MC_TOOLS_ENV", "prod")
    with pytest.raises(RuntimeError):
        _turn_ledger(lambda: None, None)
    monkeypatch.delenv("MINIMOI_SPLIT_ADMISSION")
    assert not _turn_ledger(lambda: None, None).split
    assert not configured_cos_lane().split
