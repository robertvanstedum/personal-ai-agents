"""Loopback-only demonstration with synthetic owner sessions and no upstream APIs."""
from pathlib import Path
import secrets
import io

from bs4 import BeautifulSoup
from flask import Flask, request, session, abort, send_file, render_template_string
from jinja2 import Environment, FileSystemLoader, PrefixLoader, ChoiceLoader
from werkzeug.serving import make_server, WSGIRequestHandler
from .broker import Broker, Context

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
PATHS = {"MC": "/guild-next/guild/build", "CoS": "/app/cos/ui/confer"}


def conversation(lead):
    env = Environment(autoescape=True, loader=ChoiceLoader([
        FileSystemLoader(ROOT), PrefixLoader({"founders_ui": FileSystemLoader(ROOT/"core/founders_ui/templates")})
    ]))
    page = "domains/cos/templates/cos_ui.html" if lead == "CoS" else "minimoi_portal/guild_ui/templates/guild_floor/_mc_conversation.html"
    html = env.get_template(page).render(synthetic_files=True, page_id="floor",
        state=dict(mc_state="live", notes=dict(state="ok")), page_json=dict(attach=dict(doc_ext=[".pdf"])))
    dom = BeautifulSoup(html, "html.parser")
    # No upstream APIs or third-party assets in this loopback adapter.
    for asset in dom.select("script, style, link, img, iframe"):
        asset.decompose()
    composer = dom.select_one(".input-row, [data-mc-composer]")
    composer.name = "form"
    composer["id"] = "message"
    thread = dom.select_one("#chat-log, [data-mc-thread]")
    thread.clear()
    thread.append(BeautifulSoup('<div id="answer">Ask about autonomous work or find a document.</div><div id="receipts"></div>', "html.parser"))
    return (dom.body or dom).decode_contents()


def application(broker, password):
    app = Flask(__name__, static_folder=None)
    app.secret_key = secrets.token_bytes(32)
    app.config.update(SESSION_COOKIE_SAMESITE="Strict", MAX_CONTENT_LENGTH=1500000)

    @app.before_request
    def auth():
        if request.host.split(":")[0] != "127.0.0.1":
            abort(403)
        if request.method == "POST" and request.headers.get("Origin") != request.host_url.rstrip("/"):
            abort(403)
        if request.path != "/" and not session.get("owner"):
            abort(403)

    @app.after_request
    def headers(response):
        response.headers.update({"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                                 "Referrer-Policy": "same-origin", "X-Frame-Options": "DENY"})
        return response

    @app.route("/", methods=["GET", "POST"])
    def login():
        if request.method == "POST":
            if not secrets.compare_digest(request.form.get("code", ""), password):
                abort(403)
            session["owner"] = True
            return '<a href="/guild-next/guild/build">Open MC</a>'
        return '<form method="post">Synthetic demo code <input name="code" type="password"><button>Enter</button></form>'

    @app.get("/panel.js")
    def script():
        return send_file(HERE/"panel.js")

    @app.route("/<path:route>", methods=["GET", "POST"])
    def lead(route):
        actor = next((a for a, path in PATHS.items() if "/"+route == path), None)
        if not actor:
            abort(404)
        chat = request.args.get("chat", "first")
        if chat not in ("first", "second", "shared"):
            abort(404)
        ctx = Context(actor, owner=broker.owner, private=chat != "shared", chat=chat)
        if request.method == "GET" and "download" not in request.args:
            return render_template_string((HERE/"panel.html").read_text(), lead=actor,
                                          conversation=conversation(actor), paths=PATHS, chat=chat)
        with broker.lock:
            try:
                if request.method == "GET":
                    v = broker.read(ctx, request.args["download"])
                    return send_file(io.BytesIO(v.data), as_attachment=True, download_name=Path(v.path).name)
                body = request.get_json()
                action = body.get("action")
                if action == "ask":
                    answer, refs = broker.discussion(ctx, body.get("previous"))
                    return dict(answer=answer, rows=[broker.describe(ctx, ref) for ref in refs])
                if action == "save":
                    target = broker.read(ctx, body["base"]).path if body.get("base") else body["name"]
                    if not target.endswith((".txt", ".md")):
                        abort(400)
                    v = broker.save(ctx, body["op"], body["text"].encode(), body.get("base"),
                                    body.get("space"), body.get("name"))
                    return broker.describe(ctx, v.ref)
                if action == "open":
                    return broker.describe(ctx, body["ref"], True)
                if action == "search":
                    return dict(rows=broker.search(ctx, **body.get("filters", {})), receipts=broker.receipts(ctx),
                                checked=broker.checked, stale=broker.stale,
                                spaces=[s for s in broker.spaces if broker.allowed(ctx, s)])
                abort(400)
            except PermissionError:
                abort(403)
            except ValueError as error:
                return dict(error=str(error)), 409
    return app


class Quiet(WSGIRequestHandler):
    def log(self, *args):
        pass


if __name__ == "__main__":
    code = secrets.token_urlsafe(16)
    server = make_server("127.0.0.1", 0, application(Broker(owner="fixture"), code), request_handler=Quiet)
    print(f"http://127.0.0.1:{server.server_port}/   Synthetic demo code {code}", flush=True)
    server.serve_forever()
