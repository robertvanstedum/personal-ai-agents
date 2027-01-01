"""The owner asks Master Craftsman to save a link to Curator. His real plugin, listener, tool service, production policy,
receipts and conversation on PostgreSQL, then the signed call and Curator's real receiver and Library file."""
from contextlib import closing
import json
import os
from pathlib import Path
import shutil
import subprocess
import threading
from types import SimpleNamespace
from uuid import uuid4

import pytest
from werkzeug.serving import make_server

from core import library_intake_transport as transport
from core.mc_tools import binding, policy
from core.mc_tools.service import ToolService
from minimoi_portal.guild_ui.mc_curator import from_environ
from services.mc_tools.listener import create_app
from test_partner_curator_save import ENV as INTAKE, LINK, Rig, needs_node
from test_tutor_api import postgres  # noqa: F401
from test_tutor_runtime import AUTH, DIGEST, ledger  # noqa: F401

ROOT = Path(__file__).resolve().parents[1]
OWNER, ENV, TOOL = "robert", "staging", "minimoi_curator_save"
PROD = json.loads((ROOT / "services/mc_operations/policy/mc-policy.prod.json").read_text())


class Shop:
    """Master Craftsman's listener beside Curator, and the owner's conversation with him."""

    def __init__(self, tmp_path, monkeypatch, connect, **chat):
        from minimoi_portal.guild_ui.conversations import ConversationStore
        from minimoi_portal.guild_ui.stores import Author, FloorStores
        self.rig, self.connect, self.author = Rig(tmp_path, monkeypatch), connect, Author(OWNER, "owner", "Owner")
        self.rig.server.shutdown()
        with closing(connect()) as conn:
            dsn = f"host={conn.get_dsn_parameters()['host']} port=5432 dbname={conn.get_dsn_parameters()['dbname']} user=fixture"
        floor = FloorStores(lambda: dsn, floor="shop")
        chats = ConversationStore(str(tmp_path / "chats"), base_floor="shop")
        conv, _ = chats.create(OWNER, key=uuid4().hex, **chat)
        self.id, self.notes, self.chats = conv["id"], floor.for_floor(conv["notes_floor"]), chats
        host = SimpleNamespace(floor=floor, store=SimpleNamespace(folder=str(tmp_path / "chats"), path=str(tmp_path / "chats/queue")))
        self.tool = from_environ(INTAKE, host, OWNER)
        self.tool.conversations, self.tool.send = chats, self.rig.send
        for name, doc in (("policy", PROD), ("authority", dict(
                schema=policy.AUTHORITY_SCHEMA, revision=PROD["revision"], digest=policy.digest_of(PROD),
                approved_by="fixture", approved_at="synthetic", ref="offline"))):
            (tmp_path / name).write_text(json.dumps(doc))
        installed = policy.PolicySource(str(tmp_path / "policy"), str(tmp_path / "authority"))
        self.service = ToolService(connect, principal=OWNER, environment=ENV, policy=installed, isolated_runtime=True)
        self.service.curator_tool = self.tool
        self.server = make_server("127.0.0.1", 0, create_app(self.service, token_sha256=DIGEST), threaded=True)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.instance = uuid4().hex
        app = create_app(self.service, token_sha256=DIGEST).test_client()
        assert app.post("/internal/mc/v1/instance", json={"instance": self.instance}, headers=AUTH).status_code == 200
        with closing(connect()) as conn, conn:
            binding.start_portal_epoch(conn, environment=ENV, epoch=str(uuid4()))
            binding.activate_policy(conn, environment=ENV, policy_version=installed.current()[0].version)

    def say(self, text, reply=None):
        from minimoi_portal.guild_ui.stores import MASTER_CRAFTSMAN
        key = "t-" + uuid4().hex
        assert self.notes.add_note(key, text, self.author).outcome == "kept"
        if reply:
            assert self.notes.add_note("reply/" + key, reply, MASTER_CRAFTSMAN).outcome == "kept"
        return key

    def ask(self, text):
        """The owner's message as a live turn. Returns Master Craftsman's tool for that turn."""
        key, run, user = self.say(text), "chatcmpl_" + str(uuid4()), "guild-mc:" + "0" * 32
        with closing(self.connect()) as conn, conn, conn.cursor() as cur:
            cur.execute("SELECT epoch::text FROM guild.mc_tool_portal_epoch WHERE environment=%s", (ENV,))
            epoch, = cur.fetchone()
            cur.execute("UPDATE guild.mc_turn_ledger SET state='answered', claim_token=NULL, lease_until=NULL")
            cur.execute("""INSERT INTO guild.mc_turn_ledger (principal, conversation_id, note_request_id, turn_request_id, kind,
                state, claim_token, claim_generation, lease_until) VALUES (%s,%s,%s,%s,'typed','claimed','fixture',1,
                now() + interval '120 seconds') RETURNING id""", (OWNER, self.id, key, "note-" + key))
            self.turn, = cur.fetchone()
            assert binding.record(conn, ledger_id=self.turn, claim_generation=1, principal=OWNER, conversation_id=self.id,
                                  note_request_id=key, session_user=user, runtime_agent="mc-chat", environment=ENV, portal_epoch=epoch)
            assert binding.attach_run(conn, ledger_id=self.turn, claim_generation=1, run_id=run, environment=ENV)

        def use(**arguments):
            told = dict(seat="mc", port=self.server.server_port, token=AUTH["Authorization"].removeprefix("Bearer "), agent="mc-chat",
                        session=f"agent:mc-chat:openai-user:{user}", run=run, instance=self.instance, tool=TOOL,
                        call="call-" + uuid4().hex, arguments=arguments)
            done = subprocess.run(["node", str(ROOT / "tests/partner_tutor_plugin_call.mjs")], input=json.dumps(told),
                                  capture_output=True, text=True, timeout=60)
            assert done.returncode == 0, done.stderr[-2000:]
            return json.loads(done.stdout)
        return use

    def stop(self):
        with closing(self.connect()) as conn, conn:
            binding.revoke(conn, ledger_id=self.turn, claim_generation=1)

    def receipts(self):
        with closing(self.connect()) as conn, conn.cursor() as cur:
            cur.execute("""SELECT r.state, e.outcome FROM guild.mc_action_receipts r LEFT JOIN guild.mc_tool_evidence e
                ON e.operation_id=r.operation_id WHERE r.environment=%s AND r.created_at >= %s ORDER BY r.created_at""", (ENV, self.began))
            return cur.fetchall()


@pytest.fixture
def shop(tmp_path, monkeypatch, ledger):  # noqa: F811
    made = Shop(tmp_path, monkeypatch, ledger)
    with closing(ledger()) as conn, conn.cursor() as cur:
        cur.execute("SELECT clock_timestamp()")
        made.began, = cur.fetchone()
    yield made
    made.server.shutdown()


@needs_node
def test_he_asks_in_his_own_words_and_takes_it_back(shop):
    use = shop.ask(f"can you put this in curator for me? {LINK} I want it for the talk in May")
    said = use(url=LINK, title="A talk", reason_quote="I want it for the talk in May")
    assert said["status"] == "done" and said["message"].startswith("Saved to Curator's Library.") and "not read" in said["message"]
    assert said["data"]["link_from"] == "owner"
    page = shop.rig.page().text
    assert "Saved by Master Craftsman" in page and "I want it for the talk in May" in page and LINK.split("?")[0] in page
    state, evidence = shop.receipts()[0]
    assert state == "verified" and evidence == {"result": "saved", "article_id": said["data"]["article_id"]}
    token = page.split('name="token" value="')[1].split('"')[0]
    assert "Taken back" in shop.rig.page(dict(token=token, confirm="yes")).text and shop.rig.library() == []


@needs_node
def test_the_link_he_was_just_given_and_one_he_found(shop):
    shop.say("find me a talk on this", f"Here is one: {LINK}")
    use = shop.ask("Good. Pass that to curator to save for us")
    assert use(url=LINK)["data"]["link_from"] == "chat"
    found = use(url="https://example.com/other", title="Other")
    assert found["data"]["link_from"] == "search" and "show it to him" in found["message"]


@needs_node
def test_a_reason_he_never_wrote_is_refused_and_a_stray_field_never_leaves(shop):
    shop.say("hello", "This would help your work")
    use = shop.ask(f"save {LINK} to curator")
    for reason in ("It is about strategy", "This would help your work"):
        said = use(url=LINK, reason_quote=reason)
        assert (said["status"], said["code"]) == ("refused", "reason_not_his_words") and "Nothing was saved" in said["message"]
    assert use(url=LINK, topic="x")["refused_by"] == "plugin" and not shop.rig.calls


@needs_node
def test_the_same_call_again_is_one_save_and_a_lost_answer_is_found_again(shop):
    use = shop.ask(f"save {LINK} to curator")
    shop.rig.lose = 2
    assert use(url=LINK)["status"] == "unknown" and [r[0] for r in shop.receipts()] == ["unknown"]
    first, second = use(url=LINK), use(url=LINK)
    assert first["status"] == second["status"] == "done" and first["data"]["operation_id"] == second["data"]["operation_id"]
    assert len(shop.rig.library()) == 1 and [r[0] for r in shop.receipts()] == ["verified"]


@needs_node
def test_five_in_one_message_and_not_a_sixth(shop):
    use = shop.ask("save all six to curator")
    said = [use(url=f"https://example.com/{n}")["status"] for n in range(6)]
    assert said == ["done"] * 5 + ["refused"] and len(shop.rig.library()) == 5


@needs_node
def test_a_stopped_turn_saves_nothing_and_a_stop_during_the_call_leaves_a_finished_receipt(shop):
    use = shop.ask(f"save {LINK} to curator")
    shop.stop()
    assert use(url=LINK)["status"] == "refused" and not shop.rig.calls
    use, send = shop.ask(f"save {LINK} to curator"), shop.rig.send

    def stopped_meanwhile(profile, value):
        receipt = send(profile, value)
        shop.stop()
        return receipt
    shop.tool.send = stopped_meanwhile
    use(url=LINK)
    assert len(shop.rig.library()) == 1 and [r[0] for r in shop.receipts()] == ["verified"]


@needs_node
@pytest.mark.parametrize("uat,archived", [(True, False), (False, True)])
def test_a_test_chat_only_on_staging_and_never_a_closed_one(tmp_path, monkeypatch, ledger, uat, archived):  # noqa: F811
    shop = Shop(tmp_path, monkeypatch, ledger, uat=uat)
    use = shop.ask(f"save {LINK} to curator")
    if archived:
        shop.chats.set_archived(shop.id, OWNER, True)
        assert use(url=LINK)["code"] == "scope_denied"
    else:
        shop.tool.profile = transport.configured({**INTAKE, "MINIMOI_LIBRARY_INTAKE_ENV": "production"})
        assert use(url=LINK)["code"] == "test_chat"
        shop.tool.profile = transport.configured(INTAKE)
        assert use(url=LINK)["status"] == "done"
    shop.server.shutdown()


def test_off_without_the_switch_or_with_a_bad_key():
    host = SimpleNamespace(floor=None, store=SimpleNamespace(folder="/x", path="/x/queue"))
    assert from_environ({}, host, OWNER) is None and from_environ({**INTAKE, "PORTAL_SECRET_KEY": "short"}, host, OWNER) is None
    assert from_environ(INTAKE, host, "someone") is None


def test_productions_policy_holds_exactly_the_rule_the_owner_approved():
    """His words, 28 December: only Master Craftsman, only in the owner's own turn, nothing sent outside, a link with its title
    and his reason, without asking each time, at most five in one turn, each with a receipt."""
    assert PROD["rules"][-2] == dict(
        capability="library.link.save", version=1, actors=["mc"], origins=["owner_turn"], tier=2, approval="standing",
        source_requirement="current_owner_turn", handler="curator_save_v1", verify="library_receipt_v1", undo=None,
        egress="none", max_operations_per_turn=5)
    before = dict(PROD, revision="mc-prod-20261227-tutors-actions", rules=PROD["rules"][:-2])
    assert policy.digest_of(before) == "8ef696f5b1a7a41594ed78d4e78935dcf82e29c1f7c9e490f04fb8ba2f4a9e95"            # the file he approved on 27 December, unchanged


def test_productions_policy_adds_only_the_file_lookup_he_allowed():
    """His words, 1 January 2027: "Yes, allow reading". Only Master Craftsman, only in the owner's own turn, reading only, nothing
    sent outside. At most ten in one turn: "Yes, raise it", the same day. Every rule he approved before is unchanged."""
    assert PROD["rules"][-1] == dict(
        capability="planning.harbor.lookup", version=1, actors=["mc"], origins=["owner_turn"], tier=1, approval="none",
        source_requirement="current_owner_turn", handler="shared_lookup_v1", verify=None, undo=None, egress="none",
        max_operations_per_turn=10)
    assert PROD["revision"] == "mc-prod-20270101-working-files" and len(PROD["rules"]) == 70
    before = dict(PROD, revision="mc-prod-20261228-curator", rules=PROD["rules"][:-1])
    assert policy.digest_of(before) == "9213840f5927730e67efccf6b38a34e9422713cf2d1e770b812f64b3f18beace"            # in force in production since 28 December


@needs_node
@pytest.mark.parametrize("value,live,on", [(None, None, None), ("1", None, True), (None, True, False), ("0", True, False)])
def test_his_agent_gets_the_tool_only_when_named_and_loses_it_again(value, live, on):
    script = (ROOT / "docker/mc-agent-container/start.sh").read_text()
    step = script[script.index("const tutors=process.env"):script.index("policy.refuseUnrecordedWorkshop(L);")]
    image = json.loads((ROOT / "docker/mc-agent-container/openclaw.json").read_text())
    kept = {} if live is None else {"plugins": {"entries": {"minimoi-tools": {"config": {"curatorEnabled": live}}}}}
    env = {k: v for k, v in os.environ.items() if k not in ("MC_PARTNER_CURATOR", "MC_PARTNER_TUTOR")}
    made = json.loads(subprocess.run(["node", "-e", f"const I={json.dumps(image)},L={json.dumps(kept)};{step}console.log(JSON.stringify(I))"],
                                     check=True, capture_output=True, text=True,
                                     env={**env, **({"MC_PARTNER_CURATOR": value} if value else {})}).stdout)
    assert made["plugins"]["entries"]["minimoi-tools"]["config"].pop("curatorEnabled", None) is on and made == image
    assert "MC_PARTNER_CURATOR=${MC_PARTNER_CURATOR:-0}" in (ROOT / "docker-compose.mc.prod.yml").read_text()


def test_staging_can_be_given_the_same_rules_and_nothing_wider(tmp_path):
    """Staging has its own policy file. The script adds the very rows production has, and only with the owner's approval named."""
    from scripts.staging import mc_policy_add as script
    new = ["tutor_read_v1", "tutor_save_v1", "curator_save_v1"]
    old = dict(PROD, revision="mc-staging-test", rules=[r for r in PROD["rules"] if r["handler"] not in new])
    paths = [tmp_path / "policy.json", tmp_path / "authority.json"]
    for path, doc in zip(paths, (old, dict(digest=script.digest_of(old)))):
        path.write_text(json.dumps(doc))
    example = ROOT / "services/mc_operations/policy/mc-policy.example.json"
    with pytest.raises(SystemExit, match="owner-approved-change"):
        script.add(*paths, example, new, "mc-staging-test-2", "his words")
    assert json.loads(paths[0].read_text()) == old
    assert script.add(*paths, example, new, "mc-staging-test-2", "his words", owner_approved_change=True)["added"] == new
    made = json.loads(paths[0].read_text())
    assert made["rules"][:-3] == old["rules"]
    assert {r["handler"]: r for r in made["rules"]} == {r["handler"]: r for r in PROD["rules"]}
    compiled = policy.compile_policy(paths[0].read_bytes(), paths[1].read_bytes())
    assert (compiled.rule_for(TOOL).tier, compiled.rule_for(TOOL).egress) == (2, "none")
