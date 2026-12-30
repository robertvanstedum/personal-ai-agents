"""#841: Chief of Staff's Vault on demand. Nothing is searched before the agent; ``cos_vault`` serves only the owner's own
chats on the CoS page; the reply's citations are checked against what this turn's searches returned."""
import hashlib
import logging
import sys
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from core.memory_ask import context as renderer
from core.memory_ask.consumer import Retrieved
from domains.cos import vault_context as V
from domains.cos.binding import BindingStore, TurnBinder
from domains.cos.history import DEFAULT_CONVERSATION_ID, History, backend_session
from domains.cos.store.writer import StoreWriter
from domains.cos.tool_listener import create_app

CONFIG = {"MINIMOI_VAULT_ASK_URL": "http://vault-ask:8771", "MINIMOI_VAULT_ASK_TOKEN": "private-token"}
TOKEN = "t" * 40
INST = "a" * 32
USER = "cos-confer:" + "0" * 32
PATH = "/internal/cos/v1/tools/cos_vault"


def hit(file="a/one.md", lines=(1, 3), passage="Earlier decision"):
    return {"file": file, "lines": list(lines), "passage": passage, "speaker": "human", "provenance": "original"}


def found(keyword=(), meaning=(), adjacent=None):
    return Retrieved("ok", "", renderer.build({"keyword": list(keyword), "meaning": list(meaning),
                                               "adjacent": adjacent or {"none": "not_retained"}}, max_chars=6000, max_bytes=12000))


class Vault:
    """The Ask consumer's stand-in: answers in order, and records what it was asked."""

    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []

    def __call__(self, query, **kw):
        self.asked.append((query, kw.get("private")))
        answer = self.answers.pop(0) if self.answers else found([hit()])
        if isinstance(answer, Exception):
            raise answer
        return answer() if callable(answer) else answer


class Rig:
    """The real listener, binding store and history, with the agent played by a function that calls the tool."""

    def __init__(self, tmp_path, vault=None, wait_s=5.0):
        self.bindings = BindingStore(tmp_path / "b" / "bindings.sqlite3", "dev")
        self.bindings.start_epoch("e1")
        self.history = History(tmp_path / "cos", "dev")
        self.evidence = V.TurnEvidence()
        self.vault = vault or Vault()
        tool = V.CosVault(evidence=self.evidence, history=self.history, retrieve=self.vault, wait_s=wait_s)
        self.meeting_open, self.checked = True, []
        self.client = create_app(bindings=self.bindings, writer=StoreWriter(tmp_path / "store", "dev"), wait_s=0, vault=tool,
                                 meeting_open=lambda b: self.checked.append((b.turn_id, b.claim_id, b.room_generation))
                                 or self.meeting_open,
                                 token_sha256=hashlib.sha256(TOKEN.encode()).hexdigest()).test_client()
        self.client.post("/internal/cos/v1/instance", json={"instance": INST}, headers={"Authorization": "Bearer " + TOKEN})
        self.binder, self.n = TurnBinder(self.bindings), 0

    def turn(self, agent, *, chat=None, origin="owner", scope=None, record_mode=None, **binding):
        """One turn through the real citation boundary. ``agent(call)`` writes the reply; ``call(query)`` is cos_vault."""
        self.n += 1
        turn_id, run = f"turn-{self.n}", f"chatcmpl_{self.n:08x}-0000-0000-0000-000000000000"
        entry = "cos-agent-a" if scope is None else "cos-meeting"
        bound = dict({"origin": origin, "principal": "robert"}, **binding)
        if chat:
            bound["history"] = {"conversation_id": chat, "turn_id": "x"}
        context = {"system_prompt": "S", "binding": bound if origin else None, "confer": {
            "conversation_id": backend_session(chat) if chat else "owner", "receipt_id": turn_id}}
        if scope:
            context["meeting_scope"] = scope
        if record_mode:
            context["record_mode"] = record_mode

        def call(query="voice in October 2026", call_id="c1", **args):
            return self.client.post(PATH, json={"arguments": {"operation": "search", "query": query, **args}}, headers={
                "Authorization": "Bearer " + TOKEN, "X-CoS-Session": f"agent:{entry}:openai-user:{USER}",
                "X-CoS-Agent": entry, "X-CoS-Run": run, "X-CoS-Tool-Call": call_id, "X-CoS-Instance": INST}).json

        def call_backend(prompt, ctx, policy):
            assert (prompt, ctx["system_prompt"]) == ("Owner's words", "S")          # nothing was added before the agent
            if self.binder.begin(turn_id=turn_id, session_user=USER, agent_entry=entry, meeting_scope=scope,
                                 conversation_id=ctx["confer"]["conversation_id"], binding=ctx["binding"]):
                assert self.binder.attach(turn_id, run)
            try:
                return agent(call)
            finally:
                self.bindings.end(turn_id)
        return V.call_with_citations(SimpleNamespace(call_backend=call_backend), "Owner's words", context, {},
                                     evidence=self.evidence)


@pytest.fixture
def rig(tmp_path):
    return Rig(tmp_path)


def ask(out, **kw):
    """An agent that searches once and keeps the tool's answer."""
    def agent(call):
        out.append(call(**kw))
        return "ok"
    return agent


# ── nothing before the agent ──

MEETING = {"origin": "meeting", "principal": "robert", "audience": "r", "claim_id": "c", "room_generation": "g"}
TURNS = {"typed": ("html_text", {"origin": "owner", "principal": "robert"}, None),
         "direct voice": ("html_voice", {"origin": "owner", "principal": "robert", "read_only": True}, None),
         "managed voice": ("html_voice", None, None),
         "telegram": ("telegram_text", {"origin": "service:telegram", "principal": "robert"}, None),
         "relayed": ("api_text", {"origin": "service:mc", "principal": "robert"}, None),
         "meeting": ("guildhall", MEETING, "owner_private"), "closed room": ("guildhall", None, "closed")}


@pytest.fixture
def cos(monkeypatch, tmp_path):
    """The CoS app with its scheduler stubbed, as in test_cos_prompt_order.py."""
    for name in ("apscheduler", "apscheduler.schedulers", "apscheduler.schedulers.background", "apscheduler.triggers",
                 "apscheduler.triggers.cron", "apscheduler.triggers.interval"):
        monkeypatch.setitem(sys.modules, name, MagicMock())
    for key, value in {"DATABASE_URL": "postgresql://u:p@127.0.0.1:1/none", "DISABLE_TELEGRAM_POLL": "1",
                       "COS_BACKEND_TYPE": "grok", "MINIMOI_LIMITS_DIR": str(tmp_path / "limits"),
                       "COS_REMINDERS_DIR": str(tmp_path / "reminders")}.items():
        monkeypatch.setenv(key, value)
    sys.modules.pop("domains.cos.chief_of_staff", None)
    import domains.cos.chief_of_staff as module
    yield module
    sys.modules.pop("domains.cos.chief_of_staff", None)


@pytest.mark.parametrize("kind", TURNS)
def test_no_turn_asks_the_vault_before_the_agent(kind, monkeypatch, cos):
    from core.memory_ask import consumer
    for key, value in CONFIG.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(consumer, "retrieve", lambda *a, **k: pytest.fail("searched before the agent"))
    monkeypatch.setattr(consumer, "default_post", lambda *a, **k: pytest.fail("asked before the agent"))
    monkeypatch.setattr(cos, "_build_confer_context", lambda: {"recent_memory": "", "system_prompt": "S"})
    seen = []
    monkeypatch.setattr(cos, "_backend", SimpleNamespace(
        call_backend=lambda p, c, t: seen.append((p, c["system_prompt"])) or "Good morning.", backend_label="b", model_label="m"))
    channel, binding, scope = TURNS[kind]
    result = cos._process_confer_turn("Good morning!", channel=channel, conversation_id="cosc-" + "a" * 24, binding=binding,
                                      meeting_scope=scope, meeting_context="earlier words" if scope else None)
    assert result.reply == "Good morning." and seen[0][0] == "Good morning!" and "VAULT" not in seen[0][1]


# ── which turns may search ──

def test_a_typed_turn_and_a_spoken_lookup_may_search(rig):
    chat, out = rig.history.create("Plans")["conversation_id"], []
    rig.turn(ask(out), chat=chat)
    rig.turn(ask(out), chat=chat, read_only=True)
    assert [(o["status"], o["code"], o["data"]) for o in out] == [("done", "ok", {"passages": 1})] * 2
    assert "Earlier decision" in out[0]["message"] and V.SYNTHESIS_RULE in out[0]["message"] and V.HISTORY in out[0]["message"]
    assert rig.vault.asked == [("voice in October 2026", False)] * 2


@pytest.mark.parametrize("turn,code", [
    ({"origin": "service:telegram"}, "vault_not_here"), ({"origin": "service:mc"}, "vault_not_here"),
    ({"origin": "owner"}, "vault_not_here"),                                              # no source_ref
    ({"origin": None}, "run_unattached"),
    ({**MEETING, "scope": "closed"}, "run_unattached"),                                   # someone else is in the room
])
def test_other_turns_are_refused(rig, turn, code):
    out = []
    rig.turn(ask(out), **turn)
    assert (out[0]["status"], out[0]["code"]) == ("refused", code) and rig.vault.asked == []


def test_a_meeting_of_the_owner_and_both_partners_may_search_and_its_reply_is_checked(rig):
    """8 and 9 December: in a meeting, Chief of Staff retold a search from memory and could not look anything up."""
    out = []

    def agent(call):
        out.extend(call(call_id=c) for c in ("c1", "c2", "c3"))
        return "[VAULT_SYNTHESIS]This claim has no source.[/VAULT_SYNTHESIS]"
    reply = rig.turn(agent, scope="owner_private", **MEETING)
    assert [o["code"] for o in out] == ["ok", "ok", "quota_exceeded"] and "Earlier decision" in out[0]["message"]
    assert rig.vault.asked == [("voice in October 2026", False)] * 2
    assert "VAULT_SYNTHESIS" not in reply and "[unsupported" in reply


def test_passages_stay_out_of_a_meeting_that_changed_during_the_search(rig):
    """An invitation is seen when the search returns, not a second later (Grok's review)."""
    out = []

    def joined():
        rig.meeting_open = False
        return found([hit()])
    rig.vault.answers = [joined]
    rig.turn(ask(out), scope="owner_private", **MEETING)
    assert (out[0]["status"], out[0]["code"], out[0]["data"]) == ("refused", "meeting_changed", {})
    assert "Earlier decision" not in str(out[0]) and len(rig.vault.asked) == 1 and rig.checked == [("turn-1", "c", "g")]


def test_telegram_is_refused_even_if_it_named_a_chat(rig):
    out = []
    rig.turn(ask(out), origin="service:telegram", chat=rig.history.create("Plans")["conversation_id"])
    assert out[0]["code"] == "vault_not_here" and rig.vault.asked == []


def test_a_uat_chat_and_an_off_record_turn_are_refused(rig):
    out = []
    rig.turn(ask(out), chat=rig.history.create("Check", uat=True)["conversation_id"])
    rig.turn(ask(out), chat=rig.history.create("Plans")["conversation_id"], record_mode="off_record")
    assert [o["code"] for o in out] == ["vault_not_here"] * 2 and rig.vault.asked == []


def test_a_third_search_is_refused_and_a_repeated_call_is_not_searched_again(rig):
    out = []

    def agent(call):
        out.extend(call(call_id=c) for c in ("c1", "c1", "c2", "c3"))
        return "ok"
    rig.turn(agent, chat=rig.history.create("Plans")["conversation_id"])
    assert [o["code"] for o in out] == ["ok", "ok", "ok", "quota_exceeded"] and out[0] == out[1]
    assert len(rig.vault.asked) == 2


@pytest.mark.parametrize("args", [{"query": "x" * 201}, {"query": "  "}, {"query": 5}, {"private": False}, {"k": 50}])
def test_the_model_sends_a_short_query_and_nothing_else(rig, args):
    out = []
    rig.turn(ask(out, **args), chat=rig.history.create("Plans")["conversation_id"])
    assert out[0]["code"] == "arguments_invalid" and rig.vault.asked == []


# ── private ──

def test_the_first_chat_is_judged_by_its_own_record_not_its_session_name(rig):
    rig.history.create("other")
    rig.history._ensure_conversation(DEFAULT_CONVERSATION_ID, "Chief of Staff", private=True)
    assert backend_session(DEFAULT_CONVERSATION_ID) == "owner"
    rig.turn(ask([]), chat=DEFAULT_CONVERSATION_ID)
    assert rig.vault.asked == [("voice in October 2026", True)]


def test_a_private_or_unreadable_chat_asks_privately(rig, monkeypatch):
    private = rig.history.create("Private", private=True)["conversation_id"]
    rig.turn(ask([]), chat=private)
    rig.turn(ask([]), chat="cosc-" + "f" * 24)                                            # no record
    monkeypatch.setattr(rig.history, "conversation", lambda _: (_ for _ in ()).throw(OSError("unreadable")))
    rig.turn(ask([]), chat=private)
    assert [private for _, private in rig.vault.asked] == [True, True, True]


# ── citations ──

ONE, TWO, NEAR_ONE, NEAR_TWO = "a/one.md", "b/two.md", "c/near-one.md", "d/near-two.md"


def test_both_searches_support_a_citation_with_their_adjacent_passages(tmp_path):
    rig = Rig(tmp_path, Vault(found([hit(ONE)], adjacent=hit(NEAR_ONE)), found(meaning=[hit(TWO)], adjacent=hit(NEAR_TWO))))

    def agent(call):
        call(call_id="c1"), call(call_id="c2")
        return ("Everything is healthy today.\n[VAULT_SYNTHESIS]The first choice was made early (a/one.md:2). "
                "Both talks agreed on that (a/one.md:1-3, b/two.md:3). "
                "Two nearby talks mention it too (c/near-one.md:1 and d/near-two.md:2). "
                "A fourth talk said otherwise (a/one.md:99). This claim has no source.[/VAULT_SYNTHESIS]")
    reply = rig.turn(agent, chat=rig.history.create("Plans")["conversation_id"])
    lines = reply.split("\n")
    assert lines[0] == "Everything is healthy today."                                     # outside the marks: not checked
    assert ["[unsupported" in line for line in lines[1:]] == [False, False, False, True, True]
    assert "citation is not a passage" in lines[4] and "VAULT_SYNTHESIS" not in reply


@pytest.mark.parametrize("second", [RuntimeError("secret private-token"), Retrieved("unavailable", "unavailable"), found()])
def test_a_failed_or_empty_second_search_keeps_the_first(tmp_path, second):
    rig, out = Rig(tmp_path, Vault(found([hit(ONE)]), second)), []

    def agent(call):
        out.extend((call(call_id="c1"), call(call_id="c2")))
        return "[VAULT_SYNTHESIS]The first choice was made early (a/one.md:2).[/VAULT_SYNTHESIS]"
    assert "[unsupported" not in rig.turn(agent, chat=rig.history.create("Plans")["conversation_id"])
    assert out[1]["code"] in ("vault_unavailable", "no_passages") and "private-token" not in str(out)


def test_evidence_lasts_one_turn_and_a_later_turn_only_loses_its_marks(rig):
    chat, words = rig.history.create("Plans")["conversation_id"], "The first choice was made early (a/one.md:2)."
    rig.turn(ask([]), chat=chat)
    assert rig.turn(lambda call: f"[VAULT_SYNTHESIS]{words}[/VAULT_SYNTHESIS]", chat=chat) == words
    assert rig.evidence._turns == {}


def test_an_agent_failure_is_passed_on_and_drops_the_evidence(rig):
    def agent(call):
        call()
        raise RuntimeError("agent failed")
    with pytest.raises(RuntimeError, match="agent failed"):
        rig.turn(agent, chat=rig.history.create("Plans")["conversation_id"])
    assert rig.evidence._turns == {}


# ── failure and time ──

def test_an_unreadable_vault_is_never_an_empty_one(tmp_path):
    kinds = {"bad_config": "vault_unavailable", "rate_limited": "vault_rate_limited", "timeout": "vault_timeout",
             "connection_failed": "vault_connection_failed", "unauthorized": "vault_unauthorized",
             "index_missing": "vault_index_unavailable", "unavailable": "vault_unavailable"}
    rig, out = Rig(tmp_path, Vault(*(Retrieved("unavailable", code) for code in kinds))), []
    chat = rig.history.create("Plans")["conversation_id"]
    for _ in kinds:
        rig.turn(ask(out), chat=chat)
    assert [(o["status"], o["code"]) for o in out] == [("refused", code) for code in kinds.values()]
    assert all(o["message"].endswith(V.UNAVAILABLE) for o in out)


def test_a_slow_vault_is_called_slow_and_never_refused():
    """8 Dec 2026 (#863): two searches ran and were answered too late; one code for everything let them be reported as refused."""
    code, why = V.KINDS["timeout"]
    assert code == "vault_timeout" and "did not answer within 15 seconds" in why and "not a refusal" in why


def test_the_time_limits_agree():
    from pathlib import Path

    from core.mc_tools import vault_search
    from core.memory_ask import consumer
    plugin = (Path(__file__).parents[2] / "docker/cos-agent-a/plugins/cos-bound/index.mjs").read_text()
    assert V.WAIT_S == consumer.TIMEOUT_S == vault_search.TIMEOUT_S == 15             # both partners wait as long
    assert "AbortSignal.timeout(30000)" in plugin                                     # and the agent waits longer than the tool


def test_a_blocked_search_is_given_up_and_its_late_result_dropped(tmp_path):
    release, finished = threading.Event(), threading.Event()

    def blocked():
        release.wait(10)
        finished.set()
        return found([hit(ONE)])
    rig, out = Rig(tmp_path, Vault(blocked), wait_s=0.05), []

    def agent(call):
        out.append(call())
        release.set()
        assert finished.wait(5)
        return "[VAULT_SYNTHESIS]The first choice was made early (a/one.md:2).[/VAULT_SYNTHESIS]"
    reply = rig.turn(agent, chat=rig.history.create("Plans")["conversation_id"])
    assert out[0]["code"] == "vault_timeout" and "VAULT_SYNTHESIS" not in reply


def test_a_search_that_outlives_its_turn_is_dropped():
    evidence, release = V.TurnEvidence(), threading.Event()
    tool = V.CosVault(evidence=evidence, history=SimpleNamespace(conversation=lambda _: {"private": False}),
                      retrieve=lambda *a, **k: release.wait(5) and found([hit()]))
    binding = SimpleNamespace(turn_id="t", origin="owner", scope="owner", source_ref={"conversation_id": "cosc-" + "a" * 24})
    evidence.open("t")
    out = []
    waiting = threading.Thread(target=lambda: out.append(tool.serve(binding, "search", {"query": "x"}, call_id="c")))
    waiting.start()
    while not evidence._turns.get("t"):
        pass
    assert evidence.close("t") == []
    release.set()
    waiting.join(5)
    assert out[0]["code"] == "turn_ended"


def test_the_log_line_holds_the_turn_the_code_and_the_time_only(rig, caplog):
    with caplog.at_level(logging.INFO):
        rig.turn(ask([], query="a very private topic"), chat=rig.history.create("Plans")["conversation_id"])
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("cos_vault ")]
    assert len(lines) == 1 and lines[0].startswith("cos_vault turn=turn-1 code=ok ms=")
    assert "private topic" not in caplog.text and "Earlier decision" not in caplog.text


# ── connected or not ──

def test_the_tool_needs_the_url_the_token_and_history(tmp_path):
    history = object()
    make = lambda env, h=history: V.from_environ(env, evidence=V.TurnEvidence(), history=h)
    assert make(CONFIG) is not None and make(CONFIG, None) is None and make({}) is None
    assert all(make({**CONFIG, key: ""}) is None for key in CONFIG)
    b = BindingStore(tmp_path / "b" / "x.sqlite3", "dev")
    app = create_app(bindings=b, writer=StoreWriter(tmp_path / "s", "dev"), token_sha256=hashlib.sha256(TOKEN.encode()).hexdigest())
    out = app.test_client().post(PATH, json={"arguments": {"operation": "search", "query": "x"}},
                                 headers={"Authorization": "Bearer " + TOKEN}).json
    assert out["code"] == "tool_unavailable"


def test_the_synthesis_rule_asks_for_full_paths_and_a_citation_per_sentence():
    assert "including its directory prefix" in V.SYNTHESIS_RULE and "every claim sentence" in V.SYNTHESIS_RULE
    assert "never the claim in one sentence" in V.SYNTHESIS_RULE and "b.md:51-54" in V.SYNTHESIS_RULE


def test_her_instructions_give_the_order_with_the_vault_last():
    from pathlib import Path
    words = (Path(__file__).parents[2] / "docker/cos-agent-a/COS_AGENTS.md").read_text()
    section = words.split("## Where to look, in order", 1)[1].split("\n## ", 1)[0]
    places = ["1. This conversation", "2. Actions and the Board", "3. Your memory", "4. One search in the folder", "5. The Vault"]
    assert [section.index(p) for p in places] == sorted(section.index(p) for p in places)
    assert "small talk alone needs no lookup" in section and "not an empty source" in section
    assert 'In a meeting, "Meeting participation"' in section and "## Meeting participation" in words
