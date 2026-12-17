import pytest
from coordination.integration.skills.check import installed, sample
from core.partner_work.helper_check import inspect_return


@pytest.mark.parametrize("lead,helper", [("cos", "ea"), ("mc", "apprentice"), ("other", "reader")])
def test_role_neutral(lead, helper):
    task, row, client = sample(lead, helper)
    def run():
        return inspect_return(client, task, lead=lead, helper=helper, environment="dev", scope="personal")
    assert run()["evidence_check"]["helper"] == helper
    assert not run()["accepted"]
    authors = task["artifact_sets"][0]["authored_by"]
    authors.append("unrelated")
    assert run()["result"] is None
    authors.pop()
    task["acceptances"] = [{"status":"current", "artifact_set_digest":task["artifact_sets"][0]["digest"]}]
    assert run()["accepted"]
    for obj, key in ((task, "lead"), (task, "holder"), (task, "environment"), (task, "data_scope"),
                     (row, "source_event_id"), (row, "producer"), (row, "data_scope"), (row, "environment"),
                     (row["source"], "id"), (row["provenance"], "actor_seat"), (row, "content"),
                     (task["artifact_sets"][0], "digest"), (task["charter_ref"], "digest")):
        value = obj[key]
        obj[key] = "replaced"
        assert run()["result"] is None and not run()["accepted"]
        obj[key] = value
    assert run()["accepted"]


@pytest.mark.parametrize("cos", ["1", "0"])
def test_installed(monkeypatch, cos):
    for key, value in dict(MINIMOI_COS_FLOW=cos, MINIMOI_ENV="staging", MINIMOI_ROLE="standby",
                           BASE_URL="https://dev.minimoi.ai", MINIMOI_MC_TOOLS_ENV="dev",
                           COS_STORE_ENVIRONMENT="dev", MINIMOI_CARD_READS="1").items():
        monkeypatch.setenv(key, value)
    installed()


def test_mc_outage_before_verdict(monkeypatch):
    from types import SimpleNamespace
    from contextlib import nullcontext
    from core.mc_tools.tasks_adapter import TasksAdapter
    from services.partnership_tasks.client import TaskServiceUnavailable
    host = SimpleNamespace(_tx=nullcontext, _bind=lambda *args: None)
    def unavailable(_):
        raise TaskServiceUnavailable("unavailable")
    adapter = SimpleNamespace(platform=object(), _chartered_task=unavailable)
    assert TasksAdapter.helper_review(adapter, host, {"task_id":"TK-test"}, None)["status"] == "unknown"
