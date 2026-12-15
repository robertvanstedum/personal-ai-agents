"""Run inside the isolated staging trial. Only the fixed synthetic case is eligible."""
from pathlib import Path
import json, requests
from domains.cos.history import History
p=Path("/state")
co=json.loads((p/"settings.json").read_text())["cos"]
s=requests.Session()
base="http://127.0.0.1:5043"
assert s.post(base+"/login", data=dict(username="trial-lead",password=json.loads((p/"passwords.json").read_text())["lead"]),allow_redirects=False,timeout=8).status_code==302
r=s.get(base+"/app/cos/native-reviews/"+co,headers={"Accept":"application/json"},timeout=8)
s.get(base+"/logout",timeout=8)
case=next(c for c in r.json()["cases"] if c["id"]=="a39eb16d-c71f-5fd3-af23-0b1a01f4dcf8")
assert case["delivery"]=="kept" and case["phase"]=="accepted" and case["brief"]=="Which catalogue records can be indexed?"
answer="Index public catalogue metadata. Exclude private notes."
assert sum(n["text"]=="Verified review from Trial reviewer.\n\n"+answer for n in History(p/"cos","dev").turns(co)["notes"])==1
e=case["evidence"]
assert [v["action"] for v in e]=="request assign offer approve claim return verify accept".split()
assert all(v["reason"] in ("unknown","The reviewer covers catalogue access.","The scope excludes private records.") for v in e)
print(json.dumps(dict(case=case["id"],brief=case["brief"],answer=answer,events=e,delivery=case["delivery"]),indent=2))
