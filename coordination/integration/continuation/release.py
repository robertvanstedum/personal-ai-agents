"""Portal and CoS, hash-guarded staging release and rollback."""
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
parent = root / "operators/native43-twins-20261214"
op = root / "operators/native43-continuation-20261215"
seventh = root / "operators/native43-skills-20261214/portal.json"
sixth = root / "operators/native43-night-20261214/portal.json"
fifth = root / "operators/native43-choice-20261214/portal.json"
fourth = parent / "portal.json"
prior = root / "operators/slice-654f5e5d-partners/overlay.private.json"
second = root / "operators/native43-portal-review-20261214/portal.json"
third = root / "operators/native43-flow-20261214/portal.json"
wrapper = root / "bin/compose.sh"
old = "sha256:3961b23176931c159ff42dde2e304e3fe61f45e1950ab8eea0127b7189260c32"
base = "minimoi-staging/skills43:20261214"
portal = "minimoi-portal"
overlay = op / "portal.json"
image = "minimoi-staging/continuation43:20261215"
lock = (root / "uat/.uat.lock").open("a")
fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
if Path.cwd() != op or sys.flags.optimize:
    raise SystemExit("Require operator directory and active assertions")


def run(*args,input=None):
    return sp.check_output(list(map(str,args)), input=input, stderr=sp.DEVNULL, timeout=180).decode().strip()


def info(service=portal):
    return json.loads(run("docker","inspect",service))[0]


def peers():
    return {x for x in run("docker","ps","--format","{{.Names}} {{.ID}}").splitlines()
            if not x.startswith((portal+" ",cos+" "))}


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
    run(wrapper,"-f",prior,"-f",second,"-f",third,"-f",fourth,"-f",fifth,"-f",sixth,"-f",seventh,*extra,"up","-d","--no-deps","--no-build","--pull","never","--force-recreate","portal","cos-scheduler")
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
    run("docker","exec",cos,"python","-c", """
import os
from domains.cos.history import from_environ, _fold, fsio
history = from_environ(os.environ)
assert history and history.environment == 'dev'
with history._locked():
    for path in (history.root / 'turns').glob('*.jsonl'):
        assert all(turn['status'] != 'pending' for turn in _fold(fsio.read_stream(path)).values())
""")
    run("docker","exec",portal,"python","-c", """
import os, psycopg2
with psycopg2.connect(os.environ['DATABASE_URL'],connect_timeout=3) as db:
    db.set_session(readonly=True)
    with db.cursor() as c:
        c.execute("select count(*) from guild.mc_turn_ledger where lease_until > now() and state='claimed'")
        assert c.fetchone()[0] == 0
""")


cos="minimoi-cos-scheduler"
cosold="sha256:147e916699ed2a51f4ee4c1c3ed1ad77db4e401aa6fe610ded0c292421f87e59"
cosbase="minimoi-staging/continuation-cos-parent:20261215"
cosimage="minimoi-staging/continuation-cos:20261215"
cosbefore=info(cos)
assert env(cosbefore)["COS_STORE_ENVIRONMENT"]=="dev"
assert env(cosbefore)["MINIMOI_ENV"]=="staging" and env(cosbefore)["MINIMOI_ROLE"]=="standby"
shared=parent/"receipt"
shared.mkdir(exist_ok=True)
cosreceipt=shared/receipt.name
def restore():
    cosreceipt.write_bytes((op/"saved.json").read_bytes())
    tmp=receipt.with_suffix(".restore")
    tmp.write_bytes((op/"saved.json").read_bytes())
    tmp.replace(receipt)
    up([])
    assert info(cos)["Image"]==cosold

mode=sys.argv[1]
before=info()
assert env(before)["MINIMOI_ENV"]=="staging" and env(before)["MINIMOI_ROLE"]=="standby"
assert env(before)["BASE_URL"]=="https://dev.minimoi.ai"
if mode=="rollback":
    assert before["Image"]==(op/"candidate.id").read_text()
    saved=json.loads((op/"before.private.json").read_text())
    assert signature(saved)==signature(before)
    assert env(before)==dict(env(saved),MINIMOI_CARD_READS="1",MINIMOI_FLOW_SOURCE=source)
    prior_doc=json.loads(run(wrapper,"-f",prior,"-f",second,"-f",third,"-f",fourth,"-f",fifth,"-f",sixth,"-f",seventh,"config","--format","json"))
    import hashlib
    assert hashlib.sha256(json.dumps(prior_doc,sort_keys=True).encode()).hexdigest()==(op/"baseline.sha256").read_text()
    idle()
    assert cosbefore["Image"]==(op/"cos.id").read_text()
    restore()
    verify(saved,old,False)
    sys.exit()
assert before["Image"]==old and before["Config"]["Labels"]["com.docker.compose.project"]=="minimoi-staging"
assert run("docker","image","inspect",base,"-f","{{.Id}}")==old
acceptance()
assert cosbefore["Image"]==cosold
if mode=="prepare":
    run("docker","tag",cosold,cosbase)
    sp.run(["sha256sum","-c","files.sha256"],cwd="staging",check=True)
    run("docker","build","--network","none","--pull=false","--build-arg","FLOW_SOURCE="+source,"-t",image,"staging")
    run("docker","build","--network","none","--pull=false","--build-arg","FLOW_SOURCE="+source,"-t",cosimage,"-f","staging/Dockerfile.cos","staging")
    run("docker","run","--rm","--network","none","--entrypoint","python",cosimage,"-c",
        "from domains.cos import confer_service, flow_context, work_files, vault_context; from core.mc_tools import staging_receipt; assert not staging_receipt.read()")
    (op/"cos.id").write_text(run("docker","image","inspect",cosimage,"-f","{{.Id}}"))
    for candidate in (image, cosimage):
        print(run("docker","run","-i","--rm","--network","none","--entrypoint","python",
                  "-e","BASE_URL=https://dev.minimoi.ai","-e","MINIMOI_ROLE=standby","-e","MINIMOI_ENV=staging",
                  "-e","COS_STORE_ENVIRONMENT=dev","-e","MINIMOI_MC_TOOLS_ENV=dev",
                  candidate,"-",input=Path("staging/check.py").read_bytes()))
    report=run("docker","run","-i","--rm","--network","none","--memory","512m",
              "-e","BASE_URL=https://dev.minimoi.ai","-e","MINIMOI_ROLE=standby","-e","MINIMOI_ENV=staging",
              "-e","MINIMOI_MC_TOOLS_ENV=dev","-e","DISABLE_TELEGRAM_POLL=1","-e","PORTAL_SECRET_KEY=offline-synthetic-test-only-123456789",
              "--entrypoint","python",image,"-",input=Path("staging/probe.py").read_bytes())
    assert "PASS exact portal image" in report
    print(report)
    target=run("docker","image","inspect",image,"-f","{{.Id}}")
    (op/"candidate.id").write_text(target)
    overlay.write_text(json.dumps({"services":{"portal":{"image":target,"pull_policy":"never"},
        "cos-scheduler":{"image":(op/"cos.id").read_text(),"pull_policy":"never",
        "volumes":[str(shared)+":/app/runtime/release:ro"]}}}))
target=(op/"candidate.id").read_text()
extra=["-f",overlay]
def config(extras):
    return json.loads(run(wrapper,"-f",prior,"-f",second,"-f",third,"-f",fourth,"-f",fifth,"-f",sixth,"-f",seventh,*extras,"config","--format","json"))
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
cs=baseline["services"]["cos-scheduler"]
assert cs["image"]==cosold
ce=dict(i.split("=",1) for i in json.loads(run("docker","image","inspect",cosold))[0]["Config"]["Env"])
ce.update(cs["environment"])
assert ce==env(cosbefore),"CoS environment drift"
cs.update(image=(op/"cos.id").read_text(),pull_policy="never")
vol=changed["services"]["cos-scheduler"]["volumes"][-1]
assert vol["source"]==str(shared) and vol["read_only"] and vol["target"]=="/app/runtime/release"
assert vol in cs["volumes"]
assert baseline==changed
print("PASS exact running environment, mount set and portal and CoS Compose change",target,flush=True)
if mode=="prepare":
    sys.exit()
assert mode=="apply"
(op/"baseline.sha256").write_text(fingerprint)
(op/"before.private.json").write_text(json.dumps(before))
others=peers()
assert info()["Id"]==before["Id"]
assert json.loads(receipt.read_text())["image"]==old
(op/"saved.json").write_bytes(receipt.read_bytes())
assert info(cos)["Id"]==cosbefore["Id"]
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
    cosreceipt.write_bytes(receipt.read_bytes())
    for container in (portal, cos):
        print(run("docker","exec","-i",container,"python","-",input=Path("staging/check.py").read_bytes()))
    cg=info(cos)
    assert cg["Image"]==(op/"cos.id").read_text() and cg["State"]["Running"]
    assert env(cg)==dict(env(cosbefore),MINIMOI_FLOW_SOURCE=source,MINIMOI_COS_FLOW="1")
    mounts, *other=signature(cg)
    assert (str(shared),"/app/runtime/release",False) in mounts
    assert (mounts,*other)==signature(cosbefore)
    print(run("docker","exec",cos,"python","-c",
        "from domains.cos.flow_context import _release; from core.mc_tools import staging_receipt as r; assert r.read()['commit'] in _release(); assert 'SPEC.md' in r.guidance('spec'); print('PASS CoS receipt and spec')"))
    print(run("docker","exec",portal,"python","-c",
              "from core.mc_tools import staging_receipt,card_reads; assert card_reads.enabled(); assert staging_receipt.guidance('Inspect release files').count('SHA-256 matched')==9; print(staging_receipt.read()['commit'])"))
except BaseException:
    print("Restoring previous portal and CoS",flush=True)
    restore()
    verify(before,old,False)
    raise
print("PASS preserved peers, ports, runtime settings, mounts and owner-only exhibit")
