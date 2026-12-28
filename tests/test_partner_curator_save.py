"""The owner asks Chief of Staff to save a link to Curator. Her real plugin, the real listener, the signed call and Curator's
real receiver and Library file. Only the network name between the two services is stood in for."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
from uuid import uuid4

from flask import Flask
import pytest
from werkzeug.serving import make_server
import yaml

from core import library_intake_transport as transport
from domains.cos.binding import BindingStore
from domains.cos.curator_save import CosCuratorSave, from_environ
from domains.cos.history import History
from domains.cos.store.writer import StoreWriter
from domains.cos.tool_listener import create_app as tools_app
from domains.curator import preferences_store
from domains.curator.library_intake_http import install_configured
from domains.curator.partner_saves import partner_saves, saves

ROOT = Path(__file__).resolve().parents[1]
SECRET = "synthetic-only-0123456789abcdef0123456789"
ENV = {"MINIMOI_LIBRARY_INTAKE": "1", "MINIMOI_LIBRARY_INTAKE_ENV": "dev", "MINIMOI_LIBRARY_INTAKE_OWNER": "robert",
       "PORTAL_SECRET_KEY": SECRET}
LINK = "https://example.com/talks/one?x=1&y=2"
TOKEN = "t" * 40
USER = "cos-confer:" + "0" * 32
needs_node = pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")


class Rig:
    """The two services, joined by the call that production sends."""

    def __init__(self, tmp_path, monkeypatch, **chat):
        monkeypatch.setattr(preferences_store, "writer_domain", lambda: "Linux:11111111-1111-1111-1111-111111111111")
        self.tmp, self.path, self.calls, self.lose = tmp_path, tmp_path / "curator" / "curator_preferences.json", 0, 0
        self.path.parent.mkdir()
        curator = Flask("curator")
        install_configured(curator, environ=ENV, preferences_path=self.path, history_path=self.path.parent / "curator_history.json")
        curator.register_blueprint(partner_saves(self.path))
        self.curator = curator.test_client()
        self.bindings = BindingStore(tmp_path / "b" / "b.sqlite3", "dev")
        self.bindings.start_epoch("e1")
        self.bindings.register_instance("a" * 32)
        self.history = History(tmp_path / "h", "dev")
        self.cid = self.history.create("Chat", **chat)["conversation_id"]
        tool = CosCuratorSave(profile=transport.configured(ENV), history=self.history, send=self.send)
        self.app = tools_app(bindings=self.bindings, writer=StoreWriter(tmp_path / "s", "dev"), wait_s=0, curator_save=tool,
                             token_sha256=hashlib.sha256(TOKEN.encode()).hexdigest())
        self.server = make_server("127.0.0.1", 0, self.app, threaded=True)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.key = tmp_path / "token"
        self.key.write_text(TOKEN)
        self.key.chmod(0o600)
        self.n = 0

    def send(self, profile, value):
        rig = self

        class Session:
            __enter__ = lambda s: s
            __exit__ = lambda s, *a: None

            def post(s, url, *, data, headers, **_):
                assert url == "http://curator:8766/internal/library-intake"
                rig.calls += 1
                got = rig.curator.post(transport.PATH, data=data, headers=headers, base_url="http://curator:8766")
                if rig.lose:
                    rig.lose -= 1
                    raise ConnectionError("the answer was lost")
                return type("R", (), dict(status_code=got.status_code, headers=got.headers, __enter__=lambda r: r,
                                          __exit__=lambda r, *a: None, iter_content=lambda r, chunk_size: iter([got.data])))()
        return transport.send(profile, value, session_factory=Session)

    def say(self, text, reply=None):
        """The owner's message. With a reply it is finished; without one it is the live turn."""
        self.n += 1
        turn, _ = self.history.begin({"schema": "minimoi.cos.send/1", "conversation_id": self.cid,
                                      "turn_id": "t-" + f"{self.n:032x}", "text": text, "channel": "web"})
        if reply is not None:
            self.history.answer(self.cid, turn["turn_id"], reply)
            return None
        self.live = "turn-" + uuid4().hex               # as real ones: a draft mark on a turn id lasts as long as the process
        self.bindings.record(self.live, principal="71", origin="owner", scope="owner", audience="o", agent_entry="cos-agent-a",
                             session_user=USER, lifetime_s=600, source_ref={"conversation_id": self.cid, "turn_id": turn["turn_id"]})
        self.run = "chatcmpl_" + str(uuid4())
        assert self.bindings.attach_run(self.live, self.run)
        return turn

    def ask(self, call="call-1", *, on=True, **arguments):
        config = {"enabled": True, "endpoint": f"http://127.0.0.1:{self.server.server_port}/internal/cos/v1", "tokenFile": str(self.key),
                  "agents": ["cos-agent-a", "cos-meeting"], "acceptCredentialReadableBy": ["cos-agent-a"], "curatorEnabled": on}
        said = dict(config=config, instance="a" * 32, session="agent:cos-agent-a:openai-user:" + USER, agent="cos-agent-a", run=self.run, call=call,
                    arguments=dict(operation="save", **arguments) if arguments else None)
        done = subprocess.run(["node", str(ROOT / "tests/partner_curator_plugin_call.mjs")], input=json.dumps(said), text=True,
                              capture_output=True, timeout=30, check=True)
        return json.loads(done.stdout)

    def library(self):
        if not self.path.exists():
            return []
        return [row for day in json.loads(self.path.read_text())["feedback_history"].values() for row in day["saved"]]

    def page(self, form=None, user="robert", tier="owner"):
        headers = {"X-Minimoi-Username": user, "X-Minimoi-User-Tier": tier}
        return self.curator.post("/partner-saves", data=form, headers=headers) if form else self.curator.get("/partner-saves", headers=headers)


@pytest.fixture
def rig(tmp_path, monkeypatch):
    made = Rig(tmp_path, monkeypatch)
    yield made
    made.server.shutdown()


@needs_node
def test_a_link_she_found_earlier_is_saved_with_his_reason_and_he_can_take_it_back(rig):
    rig.say("Find me that talk about small teams", f"Here it is: {LINK}.")
    rig.say("Great, pass it to curator to save for us. I want it for the Monday planning")
    out = rig.ask(url=LINK, title="Small teams", reason_quote="I want it for the  Monday planning")
    assert out["offered"] and (out["status"], out["code"]) == ("done", "ok"), out
    assert out["message"].startswith("Saved to Curator's Library.") and out["data"]["link_from"] == "chat"
    row, = rig.library()
    assert (row["url"], row["title"], row["your_words"]) == (LINK, "Small teams", "I want it for the  Monday planning")
    page = rig.page().text
    assert "Saved by Chief of Staff" in page and "Small teams" in page and "The link leaves the Library" in page
    token = re.search('name="token" value="([^"]+)"', page)[1]
    assert rig.page(dict(token=token)).status_code == 400 and rig.library()
    assert "Taken back" in rig.page(dict(token=token, confirm="yes")).text and rig.library() == []
    assert rig.page(dict(token=token, confirm="yes")).status_code == 409
    # The same call again never brings it back.
    again = rig.ask("call-2", url=LINK, title="Small teams", reason_quote="I want it for the  Monday planning")
    assert again["status"] == "unknown" and rig.library() == []


@needs_node
def test_a_lost_answer_and_a_repeated_call_make_one_save(rig):
    rig.say(f"Save {LINK} to my curator library")
    rig.lose = 1
    first = rig.ask(url=LINK)
    again = rig.ask("call-2", url=LINK)
    assert first["status"] == again["status"] == "done" and first["data"]["link_from"] == "owner" and rig.calls == 3
    assert len(rig.library()) == len(saves(rig.path)) == 1
    rig.lose = 2
    rig.say(f"And save {LINK}2 please")
    lost = rig.ask("call-3", url=LINK + "2")
    assert lost["status"] == "unknown" and "not known" in lost["message"]


@needs_node
def test_taking_back_a_second_save_leaves_the_first_one(rig):
    rig.say(f"Save {LINK} to curator, for work")
    assert rig.ask(url=LINK, reason_quote="for work")["status"] == "done"
    rig.say(f"Save {LINK} again, it is also for Anna")
    out = rig.ask("call-2", url=LINK, reason_quote="also for Anna")
    assert out["message"].startswith("This link was already in Curator's Library.") and len(rig.library()) == 1
    newest, first = saves(rig.path)
    assert not newest["only"] and not first["only"]
    token = re.search('name="token" value="([^"]+)"', rig.page().text)[1]
    rig.page(dict(token=token, confirm="yes"))
    row, = rig.library()
    assert [c["text"] for c in row["owner_intake"]["comments"]] == ["for work"] and saves(rig.path)[0]["only"]


@needs_node
def test_a_link_from_her_own_search_is_saved_and_she_is_told_to_show_it(rig):
    rig.say("Find that talk and put it in my curator")
    out = rig.ask(url=LINK)
    assert out["status"] == "done" and out["data"]["link_from"] == "search" and "show it to him" in out["message"]


@needs_node
@pytest.mark.parametrize("args,code", [
    (dict(url=LINK, reason_quote="because it is brilliant"), "reason_not_his_words"),
    (dict(url="https://user:pass@example.com/"), "url_invalid"), (dict(url="file:///etc/passwd"), "url_invalid"),
    (dict(url="https://"), "url_invalid"), (dict(url=LINK, title="two\nlines"), "title_invalid"),
    (dict(url=LINK, tags=["x"]), "arguments_invalid"), (dict(title="no link"), "arguments_invalid")])
def test_what_does_not_fit_is_refused_and_says_nothing_was_saved(rig, args, code):
    rig.say(f"Save {LINK} to curator")
    out = rig.ask(**args)
    assert (out["status"], out["code"]) == ("refused", code) and "Nothing was saved." in out["message"]
    assert not rig.calls and not rig.path.exists()


@needs_node
def test_private_chats_never_reach_curator_and_the_tool_is_absent_while_off(tmp_path, monkeypatch):
    rig = Rig(tmp_path, monkeypatch, private=True)
    rig.say(f"Save {LINK} to curator")
    assert rig.ask(url=LINK)["code"] == "private_chat" and not rig.calls
    assert rig.ask(on=False) == {"offered": False}
    rig.server.shutdown()


def test_only_his_own_chat_turn_may_save(rig):
    from domains.cos.binding import Binding
    from contextlib import nullcontext
    turn = rig.say(f"Save {LINK} to curator")
    tool = CosCuratorSave(profile=transport.configured(ENV), history=rig.history, send=rig.send)
    where = {"conversation_id": rig.cid, "turn_id": turn["turn_id"]}
    for origin, scope, entry in (("meeting", "meeting", "cos-meeting"), ("service:mc", "owner", "cos-agent-a"),
                                 ("service:telegram", "owner", "cos-agent-a")):
        binding = Binding("x", "dev", "71", origin, scope, "o", None, "r", entry, source_ref=where)
        assert tool.serve(binding, "save", dict(url=LINK), live=nullcontext)["code"] == "scope_denied"
    assert not rig.calls


def test_a_test_chat_may_save_on_staging_and_never_into_productions_library(tmp_path, monkeypatch):
    from contextlib import nullcontext
    from domains.cos.binding import Binding
    rig = Rig(tmp_path, monkeypatch, uat=True)
    turn = rig.say(f"Save {LINK} to curator")
    binding = Binding("x", "dev", "71", "owner", "owner", "o", None, "r", "cos-agent-a",
                      source_ref={"conversation_id": rig.cid, "turn_id": turn["turn_id"]})
    production = transport.configured({**ENV, "MINIMOI_LIBRARY_INTAKE_ENV": "production"})
    for profile, status in ((production, "refused"), (transport.configured(ENV), "done")):
        tool = CosCuratorSave(profile=profile, history=rig.history, send=rig.send)
        assert tool.serve(binding, "save", dict(url=LINK), live=nullcontext)["status"] == status
    rig.server.shutdown()


def test_nobody_but_the_owner_sees_or_uses_the_undo_page(rig):
    for user, tier in (("someone", "admin"), ("robert", "guest"), ("", "owner")):
        assert rig.page(user=user, tier=tier).status_code == 404
        assert rig.page(dict(token="x", confirm="yes"), user=user, tier=tier).status_code == 404
    assert rig.page(dict(token="x", confirm="yes")).status_code == 403


def test_off_without_its_switch_and_a_bad_key_never_stops_her():
    assert from_environ({}, history=object()) is None
    assert from_environ({**ENV, "PORTAL_SECRET_KEY": "short"}, history=object()) is None
    assert from_environ(ENV, history=None) is None
    assert from_environ(ENV, history=object()).profile.environment == "dev"


def test_curator_itself_serves_the_page_and_starts_with_a_bad_key(tmp_path):
    code = ("from domains.curator.curator_server import app; c=app.test_client();"
            "h={'X-Minimoi-Username':'robert','X-Minimoi-User-Tier':'owner'};"
            "print('ANSWER', c.get('/partner-saves',headers=h).status_code, c.get('/partner-saves').status_code,"
            "c.post('/internal/library-intake',base_url='http://curator:8766').status_code, c.get('/api/library').status_code)")
    for secret, intake in ((SECRET, 413), ("short", 404)):
        env = {**os.environ, **ENV, "PORTAL_SECRET_KEY": secret, "CURATOR_DATA_DIR": str(tmp_path), "PYTHONPATH": str(ROOT)}
        said = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
        assert f"ANSWER 200 404 {intake} 200" in said.stdout, said.stdout[-500:] + said.stderr[-1500:]


# ── the switch ──
def test_the_layer_switches_on_the_same_receiver_for_three_services_and_her_tool():
    layer = yaml.safe_load((ROOT / "docker-compose.partner-curator.yml").read_text())["services"]
    assert set(layer) == {"curator", "portal", "cos-scheduler", "cos-agent-a"}
    assert layer["curator"] == layer["portal"] == layer["cos-scheduler"]
    assert layer["cos-agent-a"] == {"environment": {"COS_PARTNER_CURATOR": "1"}}
    named = {**layer["curator"]["environment"], "MINIMOI_LIBRARY_INTAKE_ENV": "production"}
    assert transport.configured({**named, "PORTAL_SECRET_KEY": SECRET}).origin == "https://minimoi.ai"
    for path in ("scripts/operations/deploy_scoped_release.sh", "scripts/deploy.sh"):
        script = (ROOT / path).read_text()
        kept = 'if [[ -f "$PARTNER_CURATOR_LAYER" ]]; then\n  COMPOSE+=(-f "$PARTNER_CURATOR_LAYER")\nfi'
        assert script.index("PARTNER_CURATOR_LAYER=/opt/minimoi/docker-compose.partner-curator.yml") < script.index(kept)
        assert script.index(kept) < script.index('"${COMPOSE[@]}" config -q')


@needs_node
@pytest.mark.parametrize("value,on", [(None, None), ("0", None), ("1", True)])
def test_her_agent_gets_the_tool_only_when_named(tmp_path, value, on):
    script = (ROOT / "docker/cos-agent-a/apply-config.sh").read_text()
    step = script[script.index('if [ "${COS_PARTNER_CURATOR'):script.index('if [ "${MINIMOI_DEPTH_PROOF')]
    config = tmp_path / "openclaw.json"
    shutil.copy(ROOT / "docker/cos-agent-a/openclaw.json", config)
    env = {k: v for k, v in os.environ.items() if k != "COS_PARTNER_CURATOR"}
    subprocess.run(["sh", "-euc", f'dest="{config}"\n{step}'], check=True, env={**env, **({"COS_PARTNER_CURATOR": value} if value else {})})
    assert json.loads(config.read_text())["plugins"]["entries"]["cos-bound"]["config"].get("curatorEnabled") is on


def test_curators_key_file_fits_the_portals_secret_and_shows_no_value(tmp_path, capsys):
    from scripts.operations.curator_library_key import NAME, main
    out = tmp_path / "curator.env"
    assert main([str(out)], {"PORTAL_SECRET_KEY": SECRET}) == 0 and out.stat().st_mode & 0o777 == 0o600
    name, value = out.read_text().strip().split("=")
    held = {**{k: v for k, v in ENV.items() if k != "PORTAL_SECRET_KEY"}, name: value}
    assert name == NAME and transport.configured(held).key == transport.configured(ENV).key
    assert main([str(out)], {"PORTAL_SECRET_KEY": SECRET}) == 0 and main([str(out)], {"PORTAL_SECRET_KEY": "x" * 40}) == 1
    said = capsys.readouterr().out
    assert value not in said and SECRET not in said


def test_the_undo_works_through_the_portal(tmp_path, monkeypatch):
    """The owner opens Curator inside the portal, which rewrites links and says who he is, whatever the browser claims."""
    from domains.curator.library_intake import LibraryIntake
    from minimoi_portal import proxy
    rig = Rig(tmp_path, monkeypatch)
    LibraryIntake(rig.path, history_path=rig.path.parent / "curator_history.json").capture(
        principal="robert", on_record=True, operation_id="one", url=LINK, saved_by="cos")
    backend = Flask("curator-behind")
    backend.register_blueprint(partner_saves(rig.path))
    backend.add_url_rule("/library", "library", lambda: (ROOT / "domains/curator/templates/curator_library.html").read_text())
    server = make_server("127.0.0.1", 0, backend, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    who = dict(username="robert", tier="owner", auth_id=71)
    portal = Flask("portal")
    portal.add_url_rule("/app/curator/<path:path>", "curator", methods=["GET", "POST"], view_func=lambda path:
                        proxy.proxy_to(f"http://127.0.0.1:{server.server_port}", path, "/app/curator", user=who))
    browser = portal.test_client()
    page = browser.get("/app/curator/partner-saves").text
    assert 'href="/app/curator/curator_library.html"' in page and "Saved by Chief of Staff" in page
    token = re.search('name="token"[^>]* value="([^"]+)"', page)[1]
    who.update(username="someone", tier="guest")
    claimed = {"X-Minimoi-Username": "robert", "X-Minimoi-User-Tier": "owner"}
    assert browser.post("/app/curator/partner-saves", data=dict(token=token, confirm="yes"), headers=claimed).status_code == 404
    who.update(username="robert", tier="owner")
    assert "Taken back" in browser.post("/app/curator/partner-saves", data=dict(token=token, confirm="yes")).text
    assert rig.library() == []
    listed = browser.get("/app/curator/library").text
    assert re.search('href="/app/curator/partner-saves"[^>]*id="partner-saves-link"', listed) and 'href="/partner-saves"' not in listed
    server.shutdown()
    rig.server.shutdown()


# ── after a restart ──
def _boot(monkeypatch, name):
    monkeypatch.setattr(preferences_store, "writer_domain", lambda: name)


def test_a_restarted_server_saves_and_shows_the_page_again(tmp_path, monkeypatch, caplog):
    rig = Rig(tmp_path, monkeypatch)
    rig.server.shutdown()
    value = lambda n: transport.payload(transport.configured(ENV), "cos/c", f"n{n}", f"{LINK}&n={n}", "", partner="cos")  # noqa: E731
    first, second, third = ("Linux:%s" % (str(n) * 8 + "-1111-1111-1111-111111111111") for n in (2, 3, 4))
    for n, boot in enumerate((first, second, third)):
        _boot(monkeypatch, boot)
        assert rig.send(transport.configured(ENV), value(n))["result"] == "saved" and rig.page().status_code == 200
    moves = json.loads((rig.path.parent / ".curator-preferences-restarts.json").read_text())
    assert [(m["from"], m["to"]) for m in moves] == [(first, second), (second, third)] and len(rig.library()) == 3
    before = rig.path.read_bytes()
    for boot in (first, "Darwin:22222222-1111-1111-1111-111111111111"):    # a boot left behind, and a Mac on the same folder
        _boot(monkeypatch, boot)
        with pytest.raises(transport.IntakeTransportUnconfirmed):
            rig.send(transport.configured(ENV), value(9))
        page = rig.page()
        assert page.status_code == 503 and "could not open its Library" in page.text and "No partner has saved" not in page.text
    assert rig.path.read_bytes() == before and "library intake not confirmed (preferences_writer_domain_changed)" in caplog.text


def test_a_restart_cut_short_is_finished_and_a_damaged_marker_is_refused(tmp_path, monkeypatch):
    path = tmp_path / "curator_preferences.json"
    marker, one, two = path.with_name(".curator-preferences-writer.json"), "Linux:1-a", "Linux:2-b"
    _boot(monkeypatch, one)
    with preferences_store.locked(path):
        pass
    _boot(monkeypatch, two)
    publish = preferences_store._publish

    def cut(target, raw):
        if target == marker:
            raise OSError("cut")
        publish(target, raw)
    monkeypatch.setattr(preferences_store, "_publish", cut)
    with pytest.raises(OSError):
        with preferences_store.locked(path):
            pass
    assert json.loads(marker.read_text()) == {"writer_domain": one}
    monkeypatch.setattr(preferences_store, "_publish", publish)
    with preferences_store.locked(path):
        pass
    assert json.loads(marker.read_text()) == {"writer_domain": two} and marker.stat().st_mode & 0o777 == 0o600
    for held in (b"{}", b"nothing", b'{"writer_domain": 7}'):
        marker.write_bytes(held)
        with pytest.raises(preferences_store.PreferencesRefused):
            with preferences_store.locked(path):
                pass


@pytest.mark.parametrize("mark", ["'", '"'])
def test_a_quoted_secret_gives_the_key_the_portal_uses(tmp_path, mark):
    from scripts.operations.curator_library_key import main
    for name, secret in (("plain", SECRET), ("quoted", mark + SECRET + mark)):
        assert main([str(tmp_path / name)], {"PORTAL_SECRET_KEY": secret}) == 0
    assert (tmp_path / "plain").read_text() == (tmp_path / "quoted").read_text()
    with pytest.raises(SystemExit):
        main([str(tmp_path / "odd")], {"PORTAL_SECRET_KEY": mark + SECRET + "$x" + mark})
    assert not (tmp_path / "odd").exists()
