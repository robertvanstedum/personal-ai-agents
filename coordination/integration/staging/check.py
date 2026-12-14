"""Exercise only the dedicated five-seat AWS staging service."""
import json
import re
import sys
from pathlib import Path
from uuid import uuid4

import requests
from domains.cos.history import History

root = Path("/state")
base = "http://127.0.0.1:5043"
config = json.loads((root / "config.json").read_text())
origin = json.loads((root / "settings.json").read_text())["cos"]
passwords = json.loads((root / "passwords.json").read_text())
cos = "/app/cos/native-reviews/" + origin
desk = "/app/native-reviews"
paths = dict(lead=cos, approver=cos, coordinator="/guild-next/native-reviews/" + config["mc_thread"],
             reviewer=desk, verifier=desk)
sessions, tokens = {}, {}
for role, path in paths.items():
    client = sessions[role] = requests.Session()
    login = client.post(base + "/login", data={"username":config["seats"][role]["username"],
                                               "password":passwords[role]}, allow_redirects=False, timeout=8)
    assert login.status_code == 302, (role, login.status_code)
    page = client.get(base + path, timeout=8)
    assert page.status_code == 200, (role, page.status_code)
    tokens[role] = re.search(r'data-csrf="([^"]+)"', page.text).group(1)


def view(role):
    result = sessions[role].get(base + paths[role], headers={"Accept":"application/json"}, timeout=8)
    result.raise_for_status()
    return result.json()["cases"]


def submit(role, action, revision, **kwargs):
    payload = dict(action=action, revision=revision, command=str(uuid4()), **kwargs)
    if revision:
        payload["case"] = case
    result = sessions[role].post(base + paths[role], json=payload, timeout=10,
                                 headers={"X-CSRF-Token":tokens[role], "X-Record-Mode":"on_record"})
    assert result.status_code == 200, (role, action, result.status_code)
    return result.json()


answer = "Index public catalogue metadata. Exclude private notes."
if sys.argv[1:] == ["create"]:
    assert not view("lead"), "Only a fresh staging route may run this exercise"
    case = submit("lead", "request", 0, brief="Which catalogue records can be indexed?")["id"]
    submit("coordinator", "assign", 1)
    submit("coordinator", "offer", 2, reason="The reviewer covers catalogue access.")
    code = view("approver")[0]["approval"]
    assert code.startswith("K-")
    for seat in ("lead", "coordinator", "reviewer", "verifier"):
        assert code not in json.dumps(view(seat))
    submit("approver", "approve", 3, confirmation="Yes " + code)
    submit("reviewer", "claim", 4)
    submit("reviewer", "return", 5, answer=answer)
    received = view("verifier")[0]
    assert received["answer"] == answer
    submit("verifier", "verify", 6, digest=received["digest"])
    submit("lead", "accept", 7, reason="The scope excludes private records.")
record = view("lead")[-1]
assert record["phase"] == "accepted" and record["delivery"] == "kept"
assert len(record["evidence"]) == 8 and "answer" not in view("coordinator")[-1]
notes = History(root / "cos", "dev").turns(origin)["notes"]
assert sum(note["text"] == "Verified review from Trial reviewer.\n\n" + answer for note in notes) == 1
for session in sessions.values():
    assert session.get(base + "/logout", allow_redirects=False, timeout=8).status_code == 302
print("PASS 5 logins, 8 events, 1 original CoS note, 5 logouts", record["id"])
