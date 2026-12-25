from tests.partnership.test_helper_ask import rig
from tests.partnership.test_lead_return_runtime import setup


def test_return_to_lead_once(rig, tmp_path, monkeypatch):
    rt, wake, calls = setup(rig, tmp_path)
    monkeypatch.setenv("MINIMOI_ENV", "staging")
    monkeypatch.setenv("MINIMOI_ROLE", "standby")
    monkeypatch.setenv("BASE_URL", "https://dev.minimoi.ai")
    assert rt.pass_once() == [(wake["operation_id"], "committed")]
    rt.pass_once()
    assert len(calls) == 1
    assert calls[0]["evidence_check"]["helper"] == "apprentice"
    assert calls[0]["resume"]["comparison"] == "first_round"
    assert not calls[0]["resume"]["coverage"]["independent_verification"]
