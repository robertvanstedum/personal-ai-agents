"""Synthetic return on the installed path. Never read real assignments."""
from types import SimpleNamespace
import json
import os

from core.canonical_json import digest
from core.partner_work.helper_check import inspect_return


def sample(lead, helper):
    task_id = "TK-synthetic-return"
    sid = "SE-h-" + digest([task_id, 1])[7:39]
    charter = dict(seat=helper, version=2, digest=digest("fixture"), type_id="recall-search")
    data = dict(drafted_by=helper, charter=charter, round=1, type_id="recall-search",
                outcome=dict(records=[], not_searched=["conversations"]))
    body = json.dumps(data)
    refs = [dict(store="task_service", id=sid, edition="1", digest=digest(body))]
    task = dict(task_id=task_id, state="in_review", environment="dev", data_scope="personal",
                lead=lead, holder=helper, charter_ref=charter, acceptances=[],
                artifact_sets=[dict(authored_by=[helper], submitted_by=helper, digest=digest(refs), artifacts=refs)])
    row = dict(content=body, source_event_id=sid, producer=helper, environment="dev",
               data_scope="personal", correction_of=None, provenance=dict(actor_seat=helper),
               source=dict(store="helper-result", id=task_id+":1", position=1))
    src = {("task", task_id): task, ("source_event", sid): row}
    client = SimpleNamespace(get=lambda kind, key: src.get((kind, key)))
    return task, row, client


def installed():
    if os.getenv("MINIMOI_COS_FLOW") == "1":
        from domains.cos.task_tools import CosTaskTools
        task, row, client = sample("cos", "ea")
        tools = CosTaskTools(platform=None, cos=client, history=None, environment="dev",
                             charter=SimpleNamespace(seat="ea"))
        def read():
            return tools._helper(None, "helper_result", {"task_id": task["task_id"]})["body"]
    else:
        from core.mc_tools.tasks_adapter import TasksAdapter
        task, row, client = sample("mc", "apprentice")
        adapter = SimpleNamespace(client=client, env="dev", scope="personal")
        def read():
            return TasksAdapter._helper_answer(adapter, task)["data"]
    result = read()
    assert result["evidence_check"]["limitations"] == ["not_searched"]
    assert result["resume"]["comparison"] == "first_round"
    assert not result["accepted"] and result == read()
    row["content"] = "different"
    assert not read().get("result")
    print("PASS checked return, replay and withheld damaged bytes", task["lead"])


if __name__ == "__main__":
    installed()
