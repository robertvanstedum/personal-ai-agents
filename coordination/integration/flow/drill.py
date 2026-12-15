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


def submit(role, action, revision, command=None, expected=200, **kwargs):
    payload = dict(action=action, revision=revision, command=command or str(uuid4()), **kwargs)
    if revision:
        payload["case"] = case
    result = sessions[role].post(base + paths[role], json=payload, timeout=10,
                                 headers={"X-CSRF-Token":tokens[role], "X-Record-Mode":"on_record"})
    assert result.status_code == expected, (role, action, result.status_code)
    return result.json()


import hashlib
import time
assert not sys.flags.optimize and sys.argv[1:] == ["synthetic"]


def current(role):
    return next(row for row in view(role) if row["id"] == case)


brief = "Count distinct synthetic receipts: A B A"
offers = [r for r in view("lead") if r.get("brief")==brief and r["phase"]=="offered"]
if offers:
    assert len(offers)==1
    case = offers[0]["id"]
else:
    case = submit("lead", "request", 0, brief=brief)["id"]
    print("Started",case,flush=True)
    submit("coordinator","assign",1)
    submit("coordinator","offer",2,reason="Bounded duplicate check.")
code = current("approver")["approval"]
assert code.startswith("K-") and all(code not in json.dumps(view(role)) for role in paths if role!="approver")
submit("approver","approve",3,confirmation="Yes "+code)
time.sleep(3)
assert current("lead")["revision"] == 4
claim = str(uuid4())
submit("reviewer","claim",4,command=claim)  # discard acknowledgement
assert submit("reviewer","claim",4,command=claim)["replay"]
submit("reviewer","claim",4,expected=409)
request = current("reviewer")["brief"]
assert request == brief
answer = f'{len(set(request.split(": ")[1].split()))} distinct receipts for {case}.'
submit("reviewer","return",5,answer=answer)
received = current("verifier")
assert received["answer"] == f"2 distinct receipts for {case}."
digest = hashlib.sha256(received["answer"].encode()).hexdigest()
submit("verifier","verify",6,digest="0"*64,expected=409)
submit("verifier","verify",6,digest=digest)
assert current("lead")["answer"] == answer
cmd = str(uuid4())
for replay in (False,True):
    assert submit("lead","accept",7,reason="Duplicate excluded.",command=cmd)["replay"] == replay
record = current("lead")
assert record["phase"] == "accepted" and record["delivery"] == "kept"
assert len(record["evidence"]) == 8 and "answer" not in current("coordinator")
notes = History(root / "cos","dev").turns(origin)["notes"]
assert sum(note["text"] == "Verified review from Trial reviewer.\n\n" + answer for note in notes) == 1
for session in sessions.values():
    assert session.get(base + "/logout",allow_redirects=False,timeout=8).status_code == 302
print("PASS delayed claim, lost response replay, stale claim refused, bad digest refused, 8 events, 1 CoS note",case)
