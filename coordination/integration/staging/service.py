"""Single-host staging fixture. No host authentication or personal data mounts."""
import json
import os
import secrets
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import psycopg2
from psycopg2 import sql
from werkzeug.security import generate_password_hash

from domains.cos.history import History
from minimoi_portal.guild_ui.conversations import ConversationStore
from native_coordination import grant_route, install

ROOT = Path("/state")
ROLES = ("approver", "lead", "coordinator", "reviewer", "verifier")
DSN = "host=/socket dbname=postgres connect_timeout=3"


def provision():
    if any(ROOT.iterdir()):
        raise RuntimeError("Refusing to overwrite an existing trial")
    admin = DSN + " user=postgres password=" + Path("/bootstrap").read_text().strip()
    route = uuid4()
    (ROOT / "cos").mkdir()
    (ROOT / "auth").mkdir()
    (ROOT / "queue.json").write_text('{"items":[]}')
    cos = History(ROOT / "cos", "dev").create("Catalogue access review")["conversation_id"]
    mc = ConversationStore(ROOT, base_floor="shop").create("trial-owner", key="catalogue-review")[0]["id"]
    config = dict(route=str(route), mc_owner="trial-owner", mc_thread=mc,
                  ttl=3600, delay=0, session_seconds=1800, seats={})
    users, passwords, connections = [], {}, {}
    with psycopg2.connect(admin) as conn, conn.cursor() as cur:
        for role in ROLES:
            user = "trial-owner" if role == "approver" else "trial-" + role
            tier = "owner" if role == "approver" else "family"
            passwords[role] = secrets.token_urlsafe(24)
            users.append(dict(username=user, tier=tier, password_hash=generate_password_hash(passwords[role])))
            secret = secrets.token_hex(32)
            login = "review_" + role
            cur.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD %s").format(sql.Identifier(login)), (secret,))
            key = "TRIAL_" + role.upper()
            connections[key] = DSN + " user=" + login + " password=" + secret
            config["seats"][role] = dict(username=user, tier=tier, label="Trial " + role, dsn_env=key)
    install(admin)
    expiry = datetime.now(timezone.utc) + timedelta(days=7)
    grant_route(admin, route, "native43-staging", "synthetic", *["review_" + r for r in ROLES], expiry)
    for key in ("review", "portal"):
        (ROOT / key).write_text("trial:" + secrets.token_hex(32))
    for name, value in {"config":config, "auth/users":{"users":users}, "passwords":passwords,
                        "settings":dict(cos=cos, expires=expiry.isoformat(), dsns=connections,
                                        session=secrets.token_hex(32))}.items():
        (ROOT / (name + ".json")).write_text(json.dumps(value))
    print("Provisioned synthetic route until", expiry.isoformat())


def host_login():
    """Provision an application identity with no native coordination grants."""
    admin = DSN + " user=postgres password=" + Path("/bootstrap").read_text().strip()
    secret = secrets.token_hex(32)
    with psycopg2.connect(admin) as conn, conn.cursor() as cur:
        cur.execute("CREATE ROLE trial_application LOGIN PASSWORD %s", (secret,))
        cur.execute("SELECT has_schema_privilege('trial_application', 'coordination','USAGE')")
        if cur.fetchone()[0]:
            raise RuntimeError("Unexpected host privilege")
        with (ROOT / "application").open("x") as stream:
            stream.write(DSN + " user=trial_application password=" + secret)


def serve():
    from minimoi_portal import auth
    from apscheduler.schedulers.background import BackgroundScheduler
    from werkzeug.serving import make_server
    from threading import Thread
    settings = json.loads((ROOT / "settings.json").read_text())
    os.environ.update(settings["dsns"])
    os.environ.update(
        DATABASE_URL=(ROOT / "application").read_text(), MINIMOI_ENV="dev", MINIMOI_NATIVE_REVIEW="1", MINIMOI_NATIVE_REVIEW_OWNER_ID="trial-owner",
        MINIMOI_NATIVE_REVIEW_COS_THREAD=settings["cos"], MINIMOI_NATIVE_REVIEW_KEY_FILE="/state/review",
        MINIMOI_NATIVE_REVIEW_COS_NONCE_FILE="/state/review-nonces.db",
        MINIMOI_NATIVE_REVIEW_HOST_DB="/state/host.db", MINIMOI_NATIVE_REVIEW_CONFIG="/state/config.json",
        COS_CONVERSATIONS_DIR="/state/cos", COS_STORE_ENVIRONMENT="dev", COS_OWNER_ASSERTION_ENV="dev",
        COS_OWNER_ASSERTION_KEY_FILE="/state/portal", COS_OWNER_ASSERTION_NONCE_FILE="/state/portal-nonces.db",
        PORTAL_COS_OWNER_KEY_FILE="/state/portal", PORTAL_COS_OWNER_ENV="dev", GUILD_QUEUE_PATH="/state/queue.json",
        MINIMOI_GUILD_NEXT="1", PORTAL_SECRET_KEY=settings["session"], BASE_URL="http://127.0.0.1:5043",
        COS_BACKEND="http://127.0.0.1:8769", MINIMOI_COS_WRITE_GUARD="1", DISABLE_TELEGRAM_POLL="1")
    auth.AUTH_DIR = ROOT / "auth"
    BackgroundScheduler.start = lambda *a, **kw: None
    from domains.cos.chief_of_staff import app as cos
    bridge = make_server("127.0.0.1", 8769, cos, threaded=True)
    Thread(target=bridge.serve_forever, daemon=True).start()
    from minimoi_portal.app import app
    if not app.extensions.get("native_review"):
        raise RuntimeError("Native host missing")
    make_server("127.0.0.1", 5043, app, threaded=True).serve_forever()


if __name__ == "__main__":
    os.umask(0o077)
    if sys.argv[1:] == ["provision"]:
        provision()
    elif sys.argv[1:] == ["host-login"]:
        host_login()
    elif not sys.argv[1:]:
        serve()
    else:
        raise SystemExit("unexpected command")
