import json
import pytest
from core.canonical_json import digest
from core.partner_work.helper_check import inspect_return
from coordination.integration.skills.check import sample


@pytest.mark.parametrize("lead,helper", [("cos", "ea"), ("mc", "apprentice")])
def test_resume(lead, helper):
    task, old, reader = sample(lead, helper)
    def read():
        return inspect_return(reader, task, lead=lead, helper=helper, environment="dev", scope="personal")
    assert read()["resume"]["comparison"] == "first_round"
    first = task["artifact_sets"][0]
    task["reviews"] = [dict(reviewer=lead, reviewed_set_digest=first["digest"], verdict="approve")]
    assert "Reconcile" in read()["resume"]["next_step"]
    task["acceptances"] = [dict(status="current", artifact_set_digest=first["digest"])]
    assert read()["resume"]["accepted"]
    content = json.loads(old["content"])
    content.update(round=2, outcome={"records":[{"title":"Current"}], "searched":{"files":4}})
    sid = "SE-h-" + digest([task["task_id"], 2])[7:39]
    new = dict(old, source_event_id=sid, content=json.dumps(content),
               source=dict(store="helper-result", id=task["task_id"]+":2", position=2))
    refs = [dict(first["artifacts"][0], id=sid, digest=digest(new["content"]))]
    task["artifact_sets"].append(dict(first, artifacts=refs, digest=digest(refs)))
    fetch = reader.get
    reader.get = lambda k, i: new if i == sid else fetch(k, i)
    info = read()
    assert info["resume"]["changed_fields"] == ["records", "searched", "not_searched"]
    assert not info["accepted"] and info["resume"]["current_verdict"] == "unknown"
    assert "conversations" not in json.dumps(info)
    reader.get = lambda k, i: new if i == sid else None
    assert read()["resume"]["comparison"] == "unavailable"
    assert read()["result"] == new["content"]
    new["content"] = "tampered"
    assert read()["status"] == "unconfirmed"


def test_references_and_host_gaps():
    from core.partner_work.brief import brief
    task, _, _ = sample("cos", "ea")
    out = brief(task, {"references":["guide.md"]}, False, {"references":["prior.md"]})
    assert out["coverage"]["gaps"] == []
    assert out["changed_fields"] == ["references"]
    out = brief(task, {"hosts_silent":["laptop"],"hosts_reporting":["server"]}, False)
    assert "hosts_silent" in out["coverage"]["gaps"]
