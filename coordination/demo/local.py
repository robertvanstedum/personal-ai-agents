"""Private, synthetic browser exercise. This process simulates all five seats."""
import hashlib
import json
import os
import secrets
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import UUID, uuid4

import psycopg2
from psycopg2 import sql
from psycopg2.extensions import make_dsn
from native_coordination import Client, grant_route, install, transaction

os.umask(0o077)
base = Path(__file__).resolve().parent
home = Path(os.environ["REVIEW_LAB_HOME"]).resolve()
home.mkdir(mode=0o700, exist_ok=True)
if home.stat().st_mode & 0o077 or home.stat().st_uid != os.getuid():
    raise SystemExit("Use a private lab directory")
db = home / "data"
config = home / "local.json"
roles = ["owner_demo","chief_demo","planner_demo","reviewer_demo","checker_demo"]
host = "127.0.0.1:4344"
token = secrets.token_urlsafe(32)


def run(*args):
    subprocess.run(args, check=True, cwd=home)


def dsn(role):
    return make_dsn(host=str(home), port=55444, dbname="postgres",
                    user=role, password=settings["keys"][role])


def bootstrap():
    fresh = not config.exists()
    if fresh:
        keys = {name: secrets.token_urlsafe(32) for name in roles+["lab_admin"]}
        config.write_text(json.dumps({"keys":keys, "route":str(uuid4())}))
    settings.update(json.loads(config.read_text()))
    if not (db/"PG_VERSION").exists():
        pw = home/"bootstrap"
        pw.write_text(settings["keys"]["lab_admin"]+"\n")
        try:
            run("initdb","-U","lab_admin","-D",str(db),"--auth=scram-sha-256",
                "--pwfile="+str(pw),"--encoding=UTF8","--locale=C")
        finally:
            pw.unlink(missing_ok=True)
    if not (db/"postmaster.pid").exists():
        run("pg_ctl","-D",str(db),"-l",str(home/"db.log"),"-o",
            "-h '' -k '"+str(home)+"' -p 55444 -c shared_buffers=32MB -c max_connections=20","-w","start")
    admin = dsn("lab_admin")
    with transaction(admin) as cur:
        cur.execute("SELECT to_regnamespace('coordination')")
        installed = bool(cur.fetchone()[0])
    if not installed:
        install(admin)
    with transaction(admin) as cur:
        cur.execute("SELECT 1 FROM coordination.route WHERE id=%s",(settings["route"],))
        ready = cur.fetchone()
        if not ready:
            for name in roles:
                cur.execute("SELECT 1 FROM pg_roles WHERE rolname=%s",(name,))
                if not cur.fetchone():
                    cur.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD %s").format(sql.Identifier(name)),
                                (settings["keys"][name],))
    if not ready:
        grant_route(admin,settings["route"],"private-demo","sample",*roles,
                    datetime.now(timezone.utc)+timedelta(days=90))


def act(data):
    owner,lead,planner,worker,checker = clients
    wid = UUID(data["id"])
    if data.get("read"):
        return owner.read(wid)
    cid = UUID(data["command"])
    action = data["action"]
    revision = data["revision"]
    if type(revision) is not int or revision < 0:
        raise ValueError()
    if action == "request":
        lead.apply(wid,cid,0,"request",route=settings["route"],conversation="sample-"+str(wid),
                   brief=data["text"],ttl="86400")
    elif action == "assign":
        planner.apply(wid,cid,revision,action)
    elif action == "offer":
        planner.apply(wid,cid,revision,action,route=settings["route"],reason=data["text"])
    elif action == "approve":
        owner.apply(wid,cid,revision,action,confirmation=data["text"])
    elif action == "claim":
        worker.apply(wid,cid,revision,action)
    elif action == "return":
        worker.apply(wid,cid,revision,action,answer=data["text"])
    elif action == "verify":
        result = checker.read(wid)
        if not result:
            raise ValueError()
        checker.apply(wid,cid,revision,action,digest=hashlib.sha256(result["answer"].encode()).hexdigest())
    elif action in ("accept","stop"):
        lead.apply(wid,cid,revision,action,reason=data["text"])
    else:
        raise ValueError()
    return owner.read(wid)


class Handler(BaseHTTPRequestHandler):
    def reply(self,status,payload,kind="application/json"):
        self.send_response(status)
        self.send_header("Content-Type",kind+"; charset=utf-8")
        self.send_header("Content-Length",str(len(payload)))
        self.send_header("Cache-Control","no-store")
        self.send_header("Content-Security-Policy","default-src 'none'; style-src 'unsafe-inline'; script-src 'nonce-"+token+"'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        if self.headers.get("Host")!=host or self.path!="/":
            return self.reply(404,b"{}")
        self.reply(200,(base/"index.html").read_text().replace("__NONCE__",token).encode(),"text/html")

    def do_POST(self):
        if (self.headers.get("Host")!=host or self.path!="/case"
                or self.headers.get("Origin")!="http://"+host or self.headers.get("X-Lab")!=token):
            return self.reply(403,b"{}")
        try:
            n = int(self.headers["Content-Length"])
            if not 0<n<=24000:
                raise ValueError()
            data = json.loads(self.rfile.read(n))
            if not isinstance(data,dict):
                raise ValueError()
            self.reply(200,json.dumps(act(data)).encode())
        except (KeyError,ValueError,TypeError,AttributeError,psycopg2.errors.RaiseException):
            self.reply(409,b"{}")
        except psycopg2.Error:
            self.reply(503,b"{}")


settings = {}
if __name__=="__main__":
    if sys.argv[1:] == ["stop"]:
        run("pg_ctl","-D",str(db),"-m","fast","-w","stop")
    else:
        with ThreadingHTTPServer(("127.0.0.1",4344),Handler) as server:
            bootstrap()
            clients = [Client(dsn(role)) for role in roles]
            print("Native coordination ready at http://"+host+"/",flush=True)
            server.serve_forever()
