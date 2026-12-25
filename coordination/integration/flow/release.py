"""Portal-only, hash-guarded staging release and rollback."""
import fcntl
import json
import os
from pathlib import Path
import subprocess as sp
import sys
import time
import http.client

os.umask(0o077)
root = Path("/opt/minimoi-staging")
op = root / "operators/native43-flow-20261214"
prior = root / "operators/slice-654f5e5d-partners/overlay.private.json"
second = root / "operators/native43-portal-review-20261214/portal.json"
wrapper = root / "bin/compose.sh"
old = "sha256:485f1018bbb2f30830ea6d9099822f6199cac125bc7d69d8953dc0ce895e2626"
base = "minimoi-staging/handoff-exhibit:20261214"
portal = "minimoi-portal"
overlay = op / "portal.json"
image = "minimoi-staging/flow43:20261214"
lock = (root / "uat/.uat.lock").open("a")
fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
if Path.cwd() != op or sys.flags.optimize:
    raise SystemExit("Require operator directory and active assertions")


def run(*args,input=None):
    return sp.check_output(list(map(str,args)), input=input, stderr=sp.DEVNULL, timeout=180).decode().strip()


def info():
    return json.loads(run("docker","inspect",portal))[0]


def peers():
    return {x for x in run("docker","ps","--format","{{.Names}} {{.ID}}").splitlines()
            if not x.startswith(portal+" ")}


def env(obj):
    return dict(x.split("=",1) for x in obj["Config"]["Env"])


def signature(obj):
    return (sorted((i["Source"],i["Destination"],i["RW"]) for i in obj["Mounts"]),
            [obj["HostConfig"][key] for key in ("PortBindings","NetworkMode","RestartPolicy",
             "Privileged","ReadonlyRootfs","CapAdd","CapDrop","Memory","NanoCpus")],
            [obj["Config"][key] for key in ("Entrypoint","Cmd","User","WorkingDir")])


def probe_http(path, token=None, cookie=None, method="GET"):
    conn=http.client.HTTPConnection("127.0.0.1",5001,timeout=8)
    headers={"Host":"dev.minimoi.ai"}
    if token:
        headers["X-MiniMoi-UAT-Token"]=token
    if cookie:
        headers["Cookie"]=cookie
    try:
        conn.request(method,path,headers=headers)
        r=conn.getresponse()
        return r.status,r.read(),r.headers
    finally:
        conn.close()


def acceptance(enabled=True):
    assert probe_http("/health")[0]==200
    assert probe_http("/app/handoffs")[0] ==302
    token=run("aws","ssm","get-parameter","--name","/minimoi/staging/uat_signin_token","--with-decryption",
              "--query","Parameter.Value","--output","text")
    code,_,headers=probe_http("/uat/sign-in",token=token,method="POST")
    assert code==200, ("staging sign-in",code)
    cookie=headers["Set-Cookie"].split(";",1)[0]
    try:
        code,page,_=probe_http("/dashboard",cookie=cookie)
        assert code==200 and (b"/app/handoffs" in page)==enabled
        if enabled:
            code,page,headers=probe_http("/app/handoffs",cookie=cookie)
            assert code==200 and page.count(b"Audit reference")==8 and b"a39eb16d-c71f" in page
            assert "no-store" in headers["Cache-Control"]
            assert probe_http("/app/handoffs",cookie=cookie,method="POST")[0]==405
            for asset in ("css","js"):
                assert probe_http("/static/handoff."+asset,cookie=cookie)[0]==200
    finally:
        assert probe_http("/logout",cookie=cookie)[0]==302
    print("PASS staging owner acceptance, exhibit enabled",enabled,flush=True)


def up(extra):
    run(wrapper,"-f",prior,"-f",second,*extra,"up","-d","--no-deps","--no-build","--pull","never","--force-recreate","portal")
    for _ in range(40):
        try:
            if probe_http("/health")[0]==200:
                return
        except (OSError,http.client.HTTPException):
            pass
        time.sleep(1)
    raise RuntimeError("portal readiness failed")


def verify(before,target,enabled):
    got=info()
    assert got["Image"]==target and signature(got)==signature(before)
    expected=env(before)
    if enabled:
        expected.update(MINIMOI_CARD_READS="1", MINIMOI_FLOW_SOURCE=source)
    assert env(got)==expected
    acceptance()


import re
source = Path("staging/source").read_text().strip()
assert re.fullmatch("[a-f0-9]{40}",source)
receipt = root / "release-status/coordination-43.json"


def idle():
    run("docker","exec",portal,"python","-c", """
import os, psycopg2
with psycopg2.connect(os.environ['DATABASE_URL'],connect_timeout=3) as db:
    db.set_session(readonly=True)
    with db.cursor() as c:
        c.execute("select count(*) from guild.mc_turn_ledger where lease_until > now() and state='claimed'")
        assert c.fetchone()[0] == 0
""")


mode=sys.argv[1]
before=info()
assert env(before)["MINIMOI_ENV"]=="staging" and env(before)["MINIMOI_ROLE"]=="standby"
assert env(before)["BASE_URL"]=="https://dev.minimoi.ai"
if mode=="rollback":
    assert before["Image"]==(op/"candidate.id").read_text()
    saved=json.loads((op/"before.private.json").read_text())
    assert signature(saved)==signature(before)
    assert env(before)==dict(env(saved),MINIMOI_CARD_READS="1",MINIMOI_FLOW_SOURCE=source)
    prior_doc=json.loads(run(wrapper,"-f",prior,"-f",second,"config","--format","json"))
    import hashlib
    assert hashlib.sha256(json.dumps(prior_doc,sort_keys=True).encode()).hexdigest()==(op/"baseline.sha256").read_text()
    idle()
    up([])
    receipt.unlink(missing_ok=True)
    verify(saved,old,False)
    sys.exit()
assert before["Image"]==old and before["Config"]["Labels"]["com.docker.compose.project"]=="minimoi-staging"
assert run("docker","image","inspect",base,"-f","{{.Id}}")==old
acceptance()
if mode=="prepare":
    sp.run(["sha256sum","-c","files.sha256"],cwd="staging",check=True)
    run("docker","build","--network","none","--pull=false","--build-arg","FLOW_SOURCE="+source,"-t",image,"staging")
    report=run("docker","run","-i","--rm","--network","none","--memory","512m",
              "-e","BASE_URL=https://dev.minimoi.ai","-e","MINIMOI_ROLE=standby","-e","MINIMOI_ENV=staging",
              "-e","MINIMOI_MC_TOOLS_ENV=dev","-e","DISABLE_TELEGRAM_POLL=1","-e","PORTAL_SECRET_KEY=offline-synthetic-test-only-123456789",
              "--entrypoint","python",image,"-",input=Path("staging/probe.py").read_bytes())
    assert "PASS exact portal image" in report
    print(report)
    target=run("docker","image","inspect",image,"-f","{{.Id}}")
    (op/"candidate.id").write_text(target)
    overlay.write_text(json.dumps({"services":{"portal":{"image":target,"pull_policy":"never"}}}))
target=(op/"candidate.id").read_text()
extra=["-f",overlay]
def config(extras):
    return json.loads(run(wrapper,"-f",prior,"-f",second,*extras,"config","--format","json"))
baseline=config([])
changed=config(extra)
import hashlib
fingerprint=hashlib.sha256(json.dumps(baseline,sort_keys=True).encode()).hexdigest()
spec=baseline["services"]["portal"]
defaults=json.loads(run("docker","image","inspect",old))[0]["Config"]["Env"]
effective=dict(i.split("=",1) for i in defaults)
effective.update(spec["environment"])
assert effective==env(before), "portal environment drift"
assert spec["image"]==old and all(env(before).get(k)==v for k,v in spec["environment"].items())
mounts={(i["Source"] if i["Type"]=="bind" else i["Name"],i["Destination"],i["RW"]) for i in before["Mounts"]}
assert mounts=={(baseline["volumes"][m["source"]]["name"] if m["type"]=="volume" else m["source"],
                 m["target"],not m.get("read_only",False)) for m in spec["volumes"]}
spec.update(image=target,pull_policy="never")
assert baseline==changed
print("PASS exact running environment, mount set and portal-only Compose change",target,flush=True)
if mode=="prepare":
    sys.exit()
assert mode=="apply"
(op/"baseline.sha256").write_text(fingerprint)
(op/"before.private.json").write_text(json.dumps(before))
others=peers()
assert info()["Id"]==before["Id"]
assert not receipt.exists()
assert env(before)["MINIMOI_MC_TOOLS_ENV"]=="dev"
idle()
try:
    up(extra)
    verify(before,target,True)
    assert others==peers()
    tmp=receipt.with_suffix(".tmp")
    with tmp.open("x") as f:
        json.dump(dict(commit=source, branch="codex/staging-native43-20261214", image=target,
                       component="portal",state="verified",environment="staging",
                       at=time.strftime("%Y-%m-%dT%H:%M:%SZ",time.gmtime())), f)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(receipt)
    print(run("docker","exec",portal,"python","-c",
              "from core.mc_tools import staging_receipt,card_reads; assert card_reads.enabled(); print(staging_receipt.read()['commit'])"))
except BaseException:
    receipt.unlink(missing_ok=True)
    print("Restoring prior staging portal",flush=True)
    up([])
    verify(before,old,False)
    raise
print("PASS preserved peers, ports, runtime settings, mounts and owner-only exhibit")
