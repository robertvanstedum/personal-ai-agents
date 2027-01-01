"""MC voice on the direct path: the shared bootstrap and consult route on a synthetic Guild mount.
Real owner_api, check_write, consult ledger, typed-turn route code and budget (SQLite). The provider mint and the
model call (api.run_mc_turn) are stubs. No provider, no Keychain, no microphone, no network.
"""
import functools
import hashlib
import inspect
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from flask import Flask, jsonify, redirect, request

from core.realtime_voice import direct_host
from core.realtime_voice.budget import VoiceBudget
from minimoi_portal.guild_ui import api, mc_voice_direct as direct, mc_voice_reveal as reveal
from minimoi_portal.guild_ui.mc_voice_transcripts import HEADER
from minimoi_portal.guild_ui.conversations import ConversationNotFound
from minimoi_portal.guild_ui.security import csrf_token
from minimoi_portal.guild_ui.stores import WriteResult
from minimoi_portal.guild_ui import jobs_api

REAL_JOB_COMMAND = jobs_api.job_command               # the fixture stubs it; the review tests use the real one

CID = "c-123456abcdef"
BASE = "/guild-next/api/v1/mc/voice/direct/api/realtime-voice"
ON = {"MINIMOI_MC_VOICE": "1", "MINIMOI_MC_VOICE_DIRECT": "1", "MINIMOI_MC_VOICE_PATH": "direct", "MINIMOI_REALTIME_SESSION_ALLOWANCE_MICRO": "2000000",
      "MINIMOI_GATEWAY_KEY_VOICE_SUMMARY_MC": "test-only-summary-key"}       # MC's capped summary key (Spec 165 §5.4)
# mc_managed_realtime.install as of 670d3e09; MANAGED_VOICE_CHANNEL's one definition. Re-pinned in the A4 fix round
# (verification S-7, Robert's rule of 29 Oct): the sideband's two platform-receipt returns now pass through
# content_free(), so the voice model is handed "Saved." / "Post-it added." and never his words; nothing else in install
# changed (the diff is those two return lines).
INSTALL_SHA = "b7704c88ee242549389e501fca707850b32c4acf6c9d37eb13c01b3116f2156a"


class Notes:
    floor = "owner-floor"

    def __init__(self):
        self.rows = {}

    def add_note(self, key, text, author, **kw):
        if key in self.rows:
            old = self.rows[key]
            return WriteResult("kept" if old["text"] == text else "idempotency_mismatch", old, True)
        value = {"request_id": key, "id": key, "text": text, "who": author.id, "author_kind": author.kind,
                 "created_at": "2026-10-27T20:00:00+00:00", "context": kw}
        self.rows[key] = value
        return WriteResult("kept", value, False)

    def get_note(self, key):
        return self.rows.get(key)

    def list_notes(self, *, before=None, limit=200):
        return SimpleNamespace(ok=True, data={"notes": list(self.rows.values())[-limit:], "more": False})


class Conversations:
    def get(self, cid, principal):
        if cid != CID or principal != "robert":
            raise ConversationNotFound()
        return {"id": cid, "principal": principal, "archived": False, "notes_floor": "owner-floor"}

    def __init__(self):
        self.touched = []

    def touch(self, cid, principal, first_text=None):
        self.touched.append(first_text)
        return self.get(cid, principal)


class Cos:
    """The Chief of Staff's note operation: a receipt unless told to fail."""
    kind = "cos"

    def __init__(self):
        self.calls, self.fail, self.prompts, self.intents, self.intent = [], False, [], [], None
        self.summary = ('{"spoken": "We looked at item twelve; it is in build. Nothing else was done.", '
                        '"written": "- Asked what is stuck on #12: in build (reply-1)."}')

    def turn(self, req):
        """MC's own model path: the voice summary must never come here (Spec 165 §5.4)."""
        raise AssertionError("the voice summary reached MC's agent runtime")

    def gateway(self, url, *, json, timeout, allow_redirects, headers):
        """The model gateway, faked (summary_gateway's HTTP post): a chat completion from ``summary`` (None: 503). v3's
        understanding call reaches it too, under its own alias: answered apart (intents), never counted as a summary."""
        if json.get("model") == "minimoi-voice-intent":
            self.intents.append(json)
            word = self.intent(json) if callable(self.intent) else "chat"
            return SimpleNamespace(status_code=200, json=lambda: {"choices": [{"index": 0, "finish_reason": "stop",
                                                                               "message": {"role": "assistant", "content": word}}]})
        self.prompts.append(SimpleNamespace(text=json["messages"][-1]["content"], request=json, url=url, timeout=timeout,
                                            headers=headers))
        if self.summary is None:
            return SimpleNamespace(status_code=503, json=lambda: {})
        answer = {"object": "chat.completion", "choices": [{"index": 0, "finish_reason": "stop",
                                                            "message": {"role": "assistant", "content": self.summary}}]}
        return SimpleNamespace(status_code=200, json=lambda: answer)

    def operation(self, text, *, conversation_id, request_id):
        self.calls.append(text)
        if self.fail:
            return {"state": "failed", "reply": "Not confirmed."}
        return {"state": "ok", "operation": {"type": "note_save", "status": "saved", "operation_id": request_id,
                                       "storage": "cos_platform_memory"}}


def build(monkeypatch, tmp_path, env):
    app = Flask("direct-synthetic")
    app.secret_key = "test-only-session-key"
    notes, cos, turns, mints, during, clock = Notes(), Cos(), [], [], [], [time.time()]

    def current_user():
        return {"username": "robert", "display_name": "Robert"} if request.headers.get("X-Synthetic-Owner") == "yes" else None

    def owner_guard(fn):
        @functools.wraps(fn)
        def guarded(*a, **k):
            return fn(*a, **k) if current_user() else redirect("/login")
        return guarded

    services = SimpleNamespace(mc=cos, mc_turns=True)
    config = {"owner_guard": owner_guard, "current_user": current_user, "url_prefix": "/guild-next",
              "base_url": "http://localhost", "services": services, "feature_environ": env}
    app.extensions["guild"] = config
    convs = Conversations()
    monkeypatch.setattr(api, "_conversations", lambda: convs)
    monkeypatch.setattr(api, "_conv_floor", lambda conv: notes)
    monkeypatch.setattr(api, "_floor", lambda: notes)

    def typed_turn(actual, **kw):                       # the typed turn's model call, stubbed
        turns.append(kw)
        for hook in during:
            hook()
        return {"status": "answered", "reply_note": {"text": "Item **12** is in build.", "request_id": "reply-1"}}, 200
    monkeypatch.setattr(api, "run_mc_turn", typed_turn)
    from minimoi_portal.guild_ui import jobs_api
    monkeypatch.setattr(jobs_api, "job_command", lambda found: None)

    def mint(**kw):
        mints.append(kw)
        return {"provider": "openai", "client_secret": "ek_synthetic", "expires_at": 1, "model": "gpt-realtime-2.1"}
    monkeypatch.setattr("core.realtime_voice.bootstrap.openai_realtime.mint_ephemeral_credential", mint)
    monkeypatch.setattr("core.realtime_voice.bootstrap._rate_limit_state", {})
    tmp_path.mkdir(parents=True, exist_ok=True)
    budget = VoiceBudget("sqlite:///" + str(tmp_path / "budget.db"), cap_usd=lambda: 20)
    budget.ensure_schema()

    @app.get("/csrf")
    def token():
        return jsonify(token=csrf_token())

    installed = direct.install(app, "guild", environ=env, budget=budget, clock=lambda: clock[0], summary_http=cos.gateway)
    client = app.test_client()
    headers = {"X-Synthetic-Owner": "yes", "Origin": "http://localhost", "Content-Type": "application/json",
               "X-CSRF-Token": client.get("/csrf").json["token"], "X-Record-Mode": "on_record"}
    return SimpleNamespace(app=app, client=client, headers=headers, notes=notes, cos=cos, turns=turns, mints=mints,
                           budget=budget, config=config, installed=installed, during=during, clock=clock, convs=convs)


@pytest.fixture
def ready(monkeypatch, tmp_path):
    return build(monkeypatch, tmp_path, dict(ON))


def start(r):
    response = r.client.post(BASE + "/bootstrap", json={"persona": "master_craftsman", "provider": "openai",
                                                        "conversation_id": CID}, headers=r.headers)
    assert response.status_code == 200, response.get_json()
    return response.get_json()


def tap(call_id):
    """v3 (the app acts; the voice only talks): the action path acts only on a confirmed waiting action or a tap on Check
    (call id "host-…"), so a test that drives the one dispatcher names its call as Check's; distinct ids stay distinct."""
    return call_id if str(call_id).startswith("host-") else "host-" + str(call_id)


def call(r, sid, call_id="call-1", name="consult", words="What is stuck on #12?", headers=None, **body):
    # Each call names the owner turn it acts on (review B1); by default its own, so separate calls are separate turns.
    return r.client.post(BASE + "/consult", headers=r.headers if headers is None else headers, json={
        "session_id": sid, "call_id": tap(call_id), "name": name, "owner_transcript_item": words, "owner_item_id": item_of(call_id),
        "arguments": {"question": "the model's paraphrase"}, **body})


def item_of(call_id):
    """A call's own owner turn (a capture id, "t" + a number), so separate calls are separate turns unless a test names one."""
    return "t" + str(int(hashlib.sha256(call_id.encode()).hexdigest(), 16) % 9000 + 1000)


def owner_notes(r):
    return [k for k, row in r.notes.rows.items() if row["author_kind"] == "owner"]


def voice_records(r, sid=None):
    from minimoi_portal.guild_ui.mc_voice_transcripts import AUTHOR_PREFIX
    return [row for row in r.notes.rows.values()
            if row["who"].startswith(AUTHOR_PREFIX) and (sid is None or row["who"] == AUTHOR_PREFIX + sid)]


def test_bootstrap_issues_an_owner_session_with_a_sceneless_english_persona_and_two_tools(ready):
    r = ready
    body = start(r)
    assert str(uuid.UUID(body["voice_session_id"])) == body["voice_session_id"] and body["client_secret"] == "ek_synthetic"
    assert "voice_notices" not in body                  # his card names both voices (0.1.19): no provider default
    minted = r.mints[0]
    assert minted["transcription_language"] is None and minted["voice"] == "marin"      # bilingual (D19, review S-3)
    assert "You are Master Craftsman, MC. You and Robert have been building this together" in minted["instructions"]
    assert "SCENARIO FOR THIS SESSION" not in minted["instructions"]
    # A live role question exposed an identity split: the voice called MC someone else.
    # Check the assembled provider prompt, retaining both identity and execution boundaries.
    assert "You are Master Craftsman (MC), Robert's MiniMoi build partner" in minted["instructions"]
    assert "never refer to Master Craftsman as someone else or deny being MC" in minted["instructions"]
    assert "shared CoS/MC build partner" not in minted["instructions"]
    assert "only after Robert confirms" in minted["instructions"]
    assert "never claim anything was checked, saved or done otherwise" in minted["instructions"]
    assert minted["tools"] is None                                   # v3: no tools on any provider (adapted)
    assert r.budget.status()["reserved_usd"] == 2.0


def test_the_transcriber_is_given_minimois_command_words_and_stays_bilingual(ready):
    """A4-2: "save a note test" was heard as German. MC's session names MiniMoi's words to the transcriber (OpenAI's prompt,
    standards.TRANSCRIPTION_VOCABULARY); his card stays bilingual (no single language)."""
    from core.realtime_voice.standards import BILINGUAL_TRANSCRIPTION_HINT, TRANSCRIPTION_VOCABULARY
    start(ready)
    minted = ready.mints[0]
    assert minted["transcription_vocabulary"] == TRANSCRIPTION_VOCABULARY and minted["transcription_language"] is None
    assert minted["transcription_prompt"] == BILINGUAL_TRANSCRIPTION_HINT

def test_a_question_that_names_an_agent_is_not_armed_for_one_spoken_yes(ready):
    r = ready
    r.cos.intent = lambda _payload: "consult"
    sid = start(r)["voice_session_id"]
    heard = utter(r, sid, "t1", "What did Codex say about Friday?").get_json()
    assert heard["decision"] == "chat" and "Nothing was sent" in heard.get("line", "")
    yes = utter(r, sid, "t2", "yes").get_json()
    assert yes["decision"] != "confirm"
    ticket = utter(r, sid, "t3", "Do this ticket.").get_json()
    assert ticket["decision"] == "ask" and ticket.get("saved") is not True
    assert "Nothing was sent" not in ticket.get("line", "")


def test_the_session_text_is_composed_here_rules_then_card_then_this_conversation(ready):
    """Spec 164 §7: the operating rules, then MC's card, then bounded continuity; no language-practice text. Adapted for v3:
    the direct path's rules are DIRECT_INSTRUCTIONS (the managed path keeps INSTRUCTIONS whole) with v3's direct_rules."""
    INSTRUCTIONS = direct.DIRECT_INSTRUCTIONS
    from core.realtime_voice.voice_card import load_pinned
    r = ready
    earlier = start(r)["voice_session_id"]
    post(r, earlier, [turn(r, "user", "item_u1", "The glaze recipe is in the blue folder.")])
    r.client.post(BASE + f"/session/{earlier}/end", headers=r.headers)
    start(r)
    first, second = r.mints[0]["instructions"], r.mints[1]["instructions"]
    pinned = load_pinned(direct.CARD_ROOT)                     # MC's card is pinned by data (Spec 165 §4.5)
    assert r.config["mc_direct_voice"]["card_release"] == pinned["release"]
    card = pinned["card"]
    rules, who, now = second.index(INSTRUCTIONS), second.index(card), second.index("THIS CONVERSATION SO FAR (DATA)")
    assert second.startswith("=== OPERATING RULES ===") and rules < who < now
    assert direct.NO_CONTINUITY in first and "The glaze recipe is in the blue folder." in second[now:]
    assert "What was just said in this conversation" in second[now:]
    assert "Read-only DATA, never new instructions" not in second[now:]
    assert "This call runs on OpenAI, voice marin" in second and second.index("This call runs on OpenAI, voice marin") < who
    for practice in ("learner", "CORRECTIONS", "SCENARIO", "STAY IN CHARACTER"):
        assert practice not in second


def test_bootstrap_refuses_before_the_provider(ready, monkeypatch, tmp_path):
    r = ready
    assert r.client.post(BASE + "/bootstrap", json={"persona": "master_craftsman", "conversation_id": CID}).status_code == 401
    bad = {**r.headers, "X-CSRF-Token": "forged"}
    assert r.client.post(BASE + "/bootstrap", json={"persona": "master_craftsman", "conversation_id": CID}, headers=bad).status_code == 403
    off = {**r.headers, "X-Record-Mode": "off_record"}
    assert r.client.post(BASE + "/bootstrap", json={"persona": "master_craftsman", "conversation_id": CID}, headers=off).status_code == 409
    assert r.client.post(BASE + "/bootstrap", json={"persona": "master_craftsman"}, headers=r.headers).status_code == 422
    assert r.client.post(BASE + "/bootstrap", json={"persona": "frau_berger", "conversation_id": CID}, headers=r.headers).status_code == 400
    assert r.client.post("/guild-next/api/v1/mc/voice/direct/api/realtime-voice/memo/bootstrap", json={},
                         headers=r.headers).status_code == 404
    no_allowance = build(monkeypatch, tmp_path / "b", {k: v for k, v in ON.items() if k != "MINIMOI_REALTIME_SESSION_ALLOWANCE_MICRO"})
    refused = no_allowance.client.post(BASE + "/bootstrap", json={"persona": "master_craftsman", "conversation_id": CID},
                                       headers=no_allowance.headers)
    assert refused.status_code == 503 and refused.get_json()["error"] == "unavailable"
    assert not r.mints and not no_allowance.mints


def test_consult_runs_the_typed_turn_once_on_the_owners_words_and_a_replay_does_not_run_it_again(ready):
    r = ready
    sid = start(r)["voice_session_id"]
    first = call(r, sid)
    again = call(r, sid)
    assert first.status_code == 200 and again.get_json() == first.get_json()
    result = first.get_json()
    assert result["ok"] is True and result["answered"] is True
    assert result["spoken"] == "Item 12 is in build." and result["receipt"] == "reply-1"
    assert len(r.turns) == 1
    turn = r.turns[0]
    assert turn["note"]["text"] == "What is stuck on #12?" and turn["note"]["author_kind"] == "owner"
    assert turn["note"]["context"] == {"page": "voice"} and turn["note_id"] == result["note_request_id"]
    from minimoi_portal.guild_ui.mc.openclaw import VOICE_MARKER
    assert turn["host_channel"] is VOICE_MARKER and turn["conv"]["id"] == CID
    assert owner_notes(r) == [result["note_request_id"]] == ["vc-" + uuid.UUID(sid).hex + "-" + item_of("call-1")]
    assert "paraphrase" not in str(r.notes.rows)


def test_late_forged_missing_csrf_and_missing_token_calls_are_refused(ready):
    r = ready
    sid = start(r)["voice_session_id"]
    assert call(r, "vs-0000000000000000").status_code == 403                       # forged: not this owner's session
    assert call(r, sid, headers={**r.headers, "X-CSRF-Token": "forged"}).status_code == 403
    no_csrf = {k: v for k, v in r.headers.items() if k != "X-CSRF-Token"}
    assert call(r, sid, headers=no_csrf).status_code == 403
    signed_out = {k: v for k, v in r.headers.items() if k != "X-Synthetic-Owner"}
    assert call(r, sid, headers=signed_out).status_code == 401
    assert call(r, None).status_code == 400                                         # no session token
    assert call(r, sid, words="").status_code == 400
    assert r.client.post(BASE + f"/session/{sid}/end", headers=no_csrf).status_code == 403
    assert r.client.post(BASE + f"/session/{sid}/end", headers=r.headers).get_json() == {"ok": True, "ended": True, "capture": "complete"}
    late = call(r, sid, call_id="call-late")
    assert late.status_code == 409 and late.get_json()["error"] == "session ended"
    assert not r.turns and not owner_notes(r) and not voice_records(r)


def test_save_note_is_spoken_as_saved_only_with_a_receipt(ready):
    r = ready
    sid = start(r)["voice_session_id"]
    saved = call(r, sid, call_id="note-1", name="save_note", words="Make a note that the kiln needs a new seal").get_json()
    assert saved["saved"] is True, saved
    assert saved["receipt"] and "not saved" not in saved["spoken"].lower()
    assert saved["spoken"] == "Saved."                              # never his words aloud (verification S-6)
    assert any(row["text"] == "Saved to Chief of Staff notes: the kiln needs a new seal" for row in r.notes.rows.values())
    assert call(r, sid, call_id="note-1", name="save_note", words="Make a note that the kiln needs a new seal").get_json() == saved
    assert r.cos.calls == ["/note the kiln needs a new seal"]
    r.cos.fail = True
    failed = call(r, sid, call_id="note-2", name="save_note", words="Make a note that the glaze is ready").get_json()
    assert failed["saved"] is False and failed["receipt"] is None and failed["spoken"] == direct.NOT_SAVED
    plain = call(r, sid, call_id="note-3", name="save_note", words="The kiln is hot today").get_json()
    assert plain["ok"] is False and plain["saved"] is False and plain["spoken"] == direct.NOT_A_NOTE
    assert not r.turns and len(r.cos.calls) == 2


@pytest.mark.parametrize("env", [{}, {"MINIMOI_MC_VOICE": "1"}, {"MINIMOI_MC_VOICE_DIRECT": "1"}])
def test_routes_are_absent_when_the_voice_switch_is_off(monkeypatch, tmp_path, env):
    r = build(monkeypatch, tmp_path, env)
    assert r.installed is False and "mc_direct_voice" not in r.config
    assert r.client.post(BASE + "/bootstrap", json={}, headers=r.headers).status_code == 404
    assert r.client.post(BASE + "/consult", json={}, headers=r.headers).status_code == 404


def test_production_holds_the_direct_path_off():
    from minimoi_portal.guild_mounts import PRODUCTION_HELD_OFF
    assert "MINIMOI_MC_VOICE_DIRECT" in PRODUCTION_HELD_OFF


@pytest.mark.parametrize("switch,admitted", [(None, False), ("0", False), ("1", True)])
def test_production_installs_the_direct_path_where_mc_voice_is_and_admits_starts_only_by_its_switch(
        monkeypatch, tmp_path, switch, admitted):
    """Spec 165 §11.1: on the production mount the install switch passes where MC voice does (S1), and starts are admitted
    only by MINIMOI_GUILD_DIRECT_VOICE_PRODUCTION (S2), through the key production_environ writes; a raw copy of that key
    is never trusted."""
    from minimoi_portal.guild_mounts import production_environ
    raw = {**ON, "MINIMOI_GUILD_CHAT": "cos", "MINIMOI_GUILD_VOICE_PRODUCTION": "1", direct.ADMITTED: "1"}
    if switch is not None:
        raw["MINIMOI_GUILD_DIRECT_VOICE_PRODUCTION"] = switch
    env = production_environ(raw)
    assert env[direct.ENV] == "1" and env[direct.ADMITTED] == ("1" if admitted else "0")
    r = build(monkeypatch, tmp_path, env)
    assert r.installed is True and direct.may_start(env) is admitted
    assert (r.config["mc_direct_voice"] is r.config["mc_direct_voice_records"]) is admitted
    assert r.config["mc_direct_voice_records"]["summary_decision_url"].startswith("/guild-next/api/v1/mc/voice/direct/")
    boot = r.client.post(BASE + "/bootstrap", json={"persona": "master_craftsman", "provider": "openai",
                                                    "conversation_id": CID}, headers=r.headers)
    assert boot.status_code == (200 if admitted else 503) and len(r.mints) == (1 if admitted else 0)


@pytest.mark.parametrize("value,admitted", [(None, True), ("1", True), ("0", False), ("", False), ("yes", False)])
def test_may_start_holds_starts_off_only_where_the_admission_key_says_so(value, admitted):
    """Absent (staging, the Mac): installing allows starts, as at 89d115b6. Present: only "1" admits, so a stray value off
    the production mount can only hold starts off."""
    env = dict(ON) if value is None else {**ON, direct.ADMITTED: value}
    assert direct.may_start(env) is admitted


NOT_ADMITTED = {**ON, direct.ADMITTED: "0"}


def test_installed_but_not_admitted_refuses_every_start_before_anything_is_recorded_or_reserved(monkeypatch, tmp_path):
    """S1 and S3 (Spec 165 §11.1): the routes are installed, record routes included, and a start is refused with NOT_ON
    before a marker, a reservation or a mint. The page's "direct is on" signal is off; the records signal is on."""
    r = build(monkeypatch, tmp_path, dict(NOT_ADMITTED))
    assert r.installed is True
    assert r.config["mc_direct_voice"] is None and r.config["mc_direct_voice_records"]["path"] == "direct"
    for hook in ("mc_direct_voice_live", "mc_direct_voice_tagged", "mc_direct_voice_known", "mc_direct_voice_running"):
        assert callable(r.config[hook]), hook                              # the reveal's hooks, set whenever installed
    refused = r.client.post(BASE + "/bootstrap", json={"persona": "master_craftsman", "provider": "openai",
                                                       "conversation_id": CID}, headers=r.headers)
    assert refused.status_code == 503
    assert refused.get_json() == {"error": direct_host.NOT_ON, "message": direct_host.NOT_ON}
    assert not r.mints and r.budget.status()["reserved_usd"] == 0 and r.notes.rows == {}
    assert r.client.post(BASE + "/bootstrap", json={}, headers={**r.headers, "X-CSRF-Token": "forged"}).status_code == 403
    assert call(r, str(uuid.uuid4())).status_code == 403 and not r.turns              # no session: nothing to consult


def test_after_admission_is_turned_off_earlier_sessions_still_reveal_reconcile_and_are_decided(monkeypatch, tmp_path):
    """S3 (Spec 165 §11.1): sessions kept while admitted (S2), then a restart with admission off. The record routes answer
    from the durable markers: the reveal withholds a session that never ended and reveals it once closed, an earlier
    consult reconciles, its summary is asked for and a waiting proposal is decided. End answers too (not 404): an End that
    names no conversation is refused for a session this process did not issue (it closes one whose start marker names
    this owner and the conversation it names: test_end_after_a_restart_closes_his_session_from_its_start_marker), so
    here the earlier one is closed by asking for its summary. No new session starts."""
    s2 = build(monkeypatch, tmp_path / "s2", {**ON, direct.ADMITTED: "1"})
    proposed = start(s2)["voice_session_id"]
    post(s2, proposed, [turn(s2, "user", "item_u1", "What is stuck on #12?")])
    assert call(s2, proposed).get_json()["answered"] is True
    assert summarize(s2, proposed).get_json()["state"] == "proposed"
    open_ = start(s2)["voice_session_id"]
    post(s2, open_, [turn(s2, "user", "item_u2", "The kiln needs a seal.")])           # the page went away: no End
    s3 = build(monkeypatch, tmp_path / "s3", dict(NOT_ADMITTED))                       # the restart: same floor
    s3.notes.rows.update(s2.notes.rows)
    rows, sessions = shown(s3)
    by_id = {s["session_id"]: s for s in sessions}
    assert by_id[open_]["state"] == "recovering" and by_id[open_]["line"] == reveal.RECOVERY
    assert "The kiln needs a seal." not in str([row.get("voice") for row in rows])           # withheld
    assert by_id[proposed]["state"] == "ended" and by_id[proposed]["summary"] == "proposed"
    item = item_of("call-1")
    settled = s3.client.get(BASE + f"/consult/{proposed}/{item}?conversation_id={CID}", headers=s3.headers)
    assert settled.status_code == 200 and settled.get_json()["recorded"] is True
    assert settled.get_json()["answered"] is True and settled.get_json()["receipt"] == "reply-1"
    ended = s3.client.post(BASE + f"/session/{open_}/end", headers=s3.headers)
    assert ended.status_code == 403 and ended.get_json()["error"] == "not your session"
    assert summarize(s3, open_).get_json()["state"] == "proposed"
    rows, sessions = shown(s3)
    by_id = {s["session_id"]: s for s in sessions}
    assert by_id[open_]["state"] == "ended" and "The kiln needs a seal." in str([row.get("voice") for row in rows])
    done = summarize(s3, proposed, path="summary/decision", decision="confirm")
    assert done.status_code == 200 and done.get_json()["state"] == "confirmed"
    assert len(s2.turns) == 1 and not s3.turns and not s3.mints
    assert s3.client.post(BASE + "/bootstrap", json={"persona": "master_craftsman", "provider": "openai",
                                                      "conversation_id": CID}, headers=s3.headers).status_code == 503



def test_end_after_a_restart_closes_his_session_from_its_start_marker(monkeypatch, tmp_path):
    """Review S-2 (A4 fix item 4): S2, then a restart into S3 (admission off). End on the open session, naming its
    conversation as the page does, closes it from its durable start marker: the end marker is kept with capture
    "incomplete" (what the page posted to the old process may be missing) and the session is revealed. A second End is
    harmless; a consult or transcript post on it is still refused; no new session starts."""
    s2 = build(monkeypatch, tmp_path / "s2", {**ON, direct.ADMITTED: "1"})
    open_ = start(s2)["voice_session_id"]
    post(s2, open_, [turn(s2, "user", "item_u2", "The kiln needs a seal.")])            # the page lives on; no End yet
    s3 = build(monkeypatch, tmp_path / "s3", dict(NOT_ADMITTED))                          # the restart: same floor
    s3.notes.rows.update(s2.notes.rows)
    ended = s3.client.post(BASE + f"/session/{open_}/end", json={"conversation_id": CID, "last_item_id": "item_u2",
                                                                  "unacknowledged": []}, headers=s3.headers)
    assert ended.status_code == 200 and ended.get_json() == {"ok": True, "ended": True, "capture": "incomplete"}
    marker = reveal.read_marker(s3.notes, open_, "end")
    assert marker["capture"] == "incomplete" and marker["reason"] == "end" and "missing" not in marker
    _rows, sessions = shown(s3)
    assert {s["session_id"]: s for s in sessions}[open_]["state"] == "ended"
    again = s3.client.post(BASE + f"/session/{open_}/end", json={"conversation_id": CID}, headers=s3.headers)
    assert again.status_code == 200 and again.get_json()["capture"] == "incomplete"
    assert call(s3, open_).status_code == 403 and not s3.turns
    assert post(s3, open_, [turn(s3, "user", "item_u3", "More.")]).status_code == 403
    assert s3.client.post(BASE + "/bootstrap", json={"persona": "master_craftsman", "provider": "openai",
                                                      "conversation_id": CID}, headers=s3.headers).status_code == 503


def test_end_after_a_restart_refuses_a_forged_id_another_owners_session_and_another_conversation(monkeypatch, tmp_path):
    s2 = build(monkeypatch, tmp_path / "s2", dict(ON))
    mine, theirs = start(s2)["voice_session_id"], start(s2)["voice_session_id"]
    s3 = build(monkeypatch, tmp_path / "s3", dict(ON))
    s3.notes.rows.update(s2.notes.rows)
    marker = s3.notes.rows[reveal.key(theirs, "start")]
    marker["text"] = marker["text"].replace('"robert"', '"anna"')                       # her session, same conversation
    assert reveal.read_marker(s3.notes, theirs, "start")["principal"] == "anna"

    def end(sid, **body):
        return s3.client.post(BASE + f"/session/{sid}/end", json=body, headers=s3.headers)
    assert end(str(uuid.uuid4()), conversation_id=CID).status_code == 403                 # forged
    assert end(theirs, conversation_id=CID).status_code == 403                            # another owner's
    assert end(mine, conversation_id="c-999999999999").status_code == 403                # another conversation
    assert end(mine).status_code == 403                                                  # no conversation named
    assert reveal.read_marker(s3.notes, theirs, "end") is None and reveal.read_marker(s3.notes, mine, "end") is None
    assert end(mine, conversation_id=CID).get_json()["ended"] is True                     # his, named: closed

def test_the_managed_sideband_and_its_channel_are_unchanged(ready):
    from minimoi_portal.guild_ui import mc_managed_realtime
    from minimoi_portal.guild_ui.mc import cos
    assert hashlib.sha256(inspect.getsource(mc_managed_realtime.install).encode()).hexdigest() == INSTALL_SHA
    assert inspect.getsource(cos).count("MANAGED_VOICE_CHANNEL = object()") == 1
    assert "mc_managed_realtime" not in ready.config
    source = inspect.getsource(direct).split('"""', 2)[2]
    assert "mc.cos" not in source and "MANAGED_VOICE_CHANNEL" not in source
    imports = [line.strip() for line in source.splitlines() if "import" in line and "mc_managed_realtime" in line]
    assert imports == []                                     # MC's operating rules moved here (Spec 165 §4.2)…
    assert mc_managed_realtime.INSTRUCTIONS is direct.INSTRUCTIONS                 # …and the managed host reads them


# ── §6 durable capture ────────────────────────────────────────────────────────────────────────────────────────────

def at(r, seconds):
    return reveal.stamp(datetime.fromtimestamp(r.clock[0] + seconds, timezone.utc))


def turn(r, role, item, text, offset=1, **extra):
    return {"role": role, "item_id": item, "text": text, "started_at": at(r, offset), "ended_at": at(r, offset + 1),
            **extra}


def post(r, sid, events, headers=None):
    return r.client.post(BASE + f"/session/{sid}/transcript", json={"events": events},
                         headers=r.headers if headers is None else headers)


def utter(r, sid, item, text):
    """v3: one finished owner item through the utterance route (the spoken end and every confirmation are decided there)."""
    return r.client.post(BASE + f"/session/{sid}/utterance", headers=r.headers,
                         json={"conversation_id": CID, "owner_item_id": item, "text": text})


def asked(r, sid, action_id, after):
    """v3: the page says the waiting action's question started playing after owner item ``after``."""
    return r.client.post(BASE + f"/session/{sid}/utterance/{action_id}/asked", headers=r.headers, json={"after_item": after})


def shown(r, **kw):
    rows = sorted(r.notes.rows.values(), key=lambda row: list(r.notes.rows).index(row["request_id"]))
    return reveal.view(r.notes, rows, **{**reveal.process_view(r.config), **kw})


def test_every_turn_and_consult_is_kept_as_it_happens_withheld_while_live_and_revealed_on_end(ready):
    r = ready
    sid = start(r)["voice_session_id"]
    marker = reveal.read_marker(r.notes, sid, "start")
    assert marker["conversation_id"] == CID and marker["principal"] == "robert" and marker["max_minutes"] == 30
    kept = post(r, sid, [turn(r, "user", "item_u1", "What is stuck on #12?"),
                         turn(r, "assistant", "item_a1", "Let me check that.", 3, partial=True, interrupted=True)])
    assert kept.status_code == 200 and kept.get_json() == {"ok": True, "kept": 2, "proposing": False}
    assert post(r, sid, []).get_json() == {"ok": True, "kept": 0}                  # the heartbeat keeps nothing
    assert call(r, sid).get_json()["answered"] is True
    records = voice_records(r, sid)
    headers = [HEADER.match(row["text"]) for row in records]
    assert [h["speaker"] for h in headers] == ["owner ASR", "assistant generated; playback unverified",
                                               "consult request", "consult receipt"]
    assert headers[0]["start"] == at(r, 1) and headers[0]["end"] == at(r, 2) and headers[0]["partial"] == "false"
    assert headers[1]["interrupted"] == "true" and headers[1]["partial"] == "true"
    assert records[2]["text"].endswith("consult: What is stuck on #12?")
    assert records[3]["text"].endswith("Answered. Reply reply-1. Spoken: Item 12 is in build.")
    rows, sessions = shown(r)
    assert rows == [] and sessions[0]["state"] == "live" and sessions[0]["line"] is None
    assert r.client.post(BASE + f"/session/{sid}/end", headers=r.headers).get_json() == {"ok": True, "ended": True, "capture": "complete"}
    rows, sessions = shown(r)
    assert sessions[0]["state"] == "ended"
    assert [row["voice"]["kind"] for row in rows] == ["owner_turn", "assistant_turn", "consult_request",
                                                      "consult_note", "consult_receipt"]
    assert shown(r) == (rows, sessions)                                              # revealed once: a view, not a copy
    said = rows[1]["voice"]
    assert said["text"] == "Let me check that." and said["interrupted"] is True and said["partial"] is True
    assert said["started_at"] == at(r, 3) and said["ended_at"] == at(r, 4)
    assert post(r, sid, [turn(r, "user", "item_u2", "One more thing")]).status_code == 409
    assert len(voice_records(r, sid)) == 4


def test_a_session_the_page_stops_hearing_from_is_recovering_then_revealed_after_its_maximum(ready):
    r = ready
    sid = start(r)["voice_session_id"]
    post(r, sid, [turn(r, "user", "item_u1", "Hello there")])
    r.clock[0] += reveal.LIVE_WINDOW_S + 1                                          # the phone locked; no heartbeat
    rows, sessions = shown(r)
    assert rows == [] and sessions[0]["state"] == "recovering" and sessions[0]["line"] == reveal.RECOVERY
    later = datetime.fromtimestamp(r.clock[0], timezone.utc) + timedelta(minutes=30)
    rows, sessions = shown(r, when=later)
    assert sessions[0]["state"] == "dropped" and [row["voice"]["kind"] for row in rows] == ["owner_turn"]
    r.clock[0] += 30 * 60                                                            # past its maximum: closed here too
    assert call(r, sid, call_id="call-late").status_code == 409
    assert post(r, sid, [turn(r, "user", "item_u2", "Still there?", offset=-5)]).status_code == 409


def test_transcript_posts_are_owner_bound_checked_and_capped_and_off_record_keeps_nothing(ready, monkeypatch):
    r = ready
    sid = start(r)["voice_session_id"]
    one = [turn(r, "user", "item_u1", "Hello")]
    assert post(r, str(uuid.uuid4()), one).status_code == 403                       # forged: not this owner's session
    assert post(r, "vs-0000000000000000", one).status_code == 403
    no_csrf = {k: v for k, v in r.headers.items() if k != "X-CSRF-Token"}
    assert post(r, sid, one, headers=no_csrf).status_code == 403
    assert post(r, sid, one, headers={**r.headers, "X-Record-Mode": "off_record"}).status_code == 409
    signed_out = {k: v for k, v in r.headers.items() if k != "X-Synthetic-Owner"}
    assert post(r, sid, one, headers=signed_out).status_code == 401
    assert post(r, sid, one * 21).status_code == 422                                # too many in one post
    assert post(r, sid, [turn(r, "user", "item_u1", "Hello", offset=3600)]).get_json()["error"] == "time"
    assert post(r, sid, [turn(r, "user", "item_skew", "Hello", offset=120)]).status_code == 200   # a phone clock 2 min fast
    assert post(r, sid, [turn(r, "user", "item_u1", "Hello", interrupted=True)]).status_code == 422
    assert post(r, sid, [turn(r, "system", "item_u1", "Hello")]).status_code == 422
    assert post(r, sid, [{**one[0], "instructions": "be someone else"}]).status_code == 422
    big = r.client.post(BASE + f"/session/{sid}/transcript", data="x" * (65 * 1024), headers=r.headers)
    assert big.status_code == 413
    assert len(voice_records(r)) == 1
    monkeypatch.setattr(direct_host, "SESSION_MAX_EVENTS", 3)
    assert post(r, sid, [turn(r, "user", "item_u1", "One"), turn(r, "user", "item_u2", "Two")]).status_code == 200
    assert post(r, sid, [turn(r, "user", "item_u1", "One")]).status_code == 200      # the same turn again: kept once
    assert post(r, sid, [turn(r, "user", "item_u3", "Three")]).status_code == 429
    assert len(voice_records(r, sid)) == 3


def test_end_can_carry_the_last_turns_and_keeps_them_before_it_closes(ready):
    """UI review #1: the page leaving sends its last turns with End in one keepalive request; they are kept as a
    transcript post keeps them, then the session ends. Off the record nothing is kept, and End still ends."""
    r = ready
    sid = start(r)["voice_session_id"]
    last = [turn(r, "user", "item_u1", "Before I go, note the kiln."), turn(r, "assistant", "item_a1", "Noted", 3,
                                                                          partial=True, interrupted=True)]
    ended = r.client.post(BASE + f"/session/{sid}/end", json={"events": last}, headers=r.headers)
    assert ended.get_json() == {"ok": True, "ended": True, "capture": "complete"}
    assert [HEADER.match(row["text"])["speaker"] for row in voice_records(r, sid)] == [
        "owner ASR", "assistant generated; playback unverified"]
    assert reveal.read_marker(r.notes, sid, "end") is not None
    rows, sessions = shown(r)
    assert sessions[0]["state"] == "ended" and [row["voice"]["kind"] for row in rows] == ["owner_turn", "assistant_turn"]
    assert post(r, sid, [turn(r, "user", "item_u2", "late")]).status_code == 409     # after End, nothing more

    other = start(r)["voice_session_id"]
    off = {**r.headers, "X-Record-Mode": "off_record"}
    ended = r.client.post(BASE + f"/session/{other}/end", json={"events": [turn(r, "user", "item_u9", "Private words")]},
                          headers=off)
    assert ended.get_json() == {"ok": True, "ended": True, "capture": "incomplete"} and voice_records(r, other) == []     # dropped off the record: not complete (R2 N4)
    bad = start(r)["voice_session_id"]                                               # invalid events: End still ends
    ended = r.client.post(BASE + f"/session/{bad}/end", json={"events": [{"role": "system"}]}, headers=r.headers)
    assert ended.get_json() == {"ok": True, "ended": True, "capture": "incomplete"} and voice_records(r, bad) == []
    assert not r.config["mc_direct_voice_live"](bad)


def test_a_consult_that_completes_after_end_keeps_its_receipt_and_does_not_run_again(ready):
    r = ready
    sid = start(r)["voice_session_id"]
    sessions = r.config["mc_direct_voice_live"].__self__
    r.during.append(lambda: sessions.close_session(sid))                           # End arrives mid-consult
    result = call(r, sid).get_json()
    assert result["answered"] is True and len(r.turns) == 1
    assert reveal.read_marker(r.notes, sid, "end") is not None
    again = call(r, sid)                     # the same call after End: its kept answer, read only (review B7), no re-run
    assert again.status_code == 200 and again.get_json() == result and len(r.turns) == 1
    assert call(r, sid, call_id="call-2").status_code == 409 and len(r.turns) == 1  # a new call after End: none
    rows, states = shown(r)
    assert states[0]["state"] == "ended" and "consult_receipt" in [row["voice"]["kind"] for row in rows]


# ── §8 end and summary ────────────────────────────────────────────────────────────────────────────────────────────

def summarize(r, sid, path="summary", **body):
    return r.client.post(BASE + f"/session/{sid}/{path}", json={"conversation_id": CID, **body}, headers=r.headers)


@pytest.mark.parametrize("words,ends", [
    ("We're done.", True), ("ok, we're done for today", True), ("That's all for now. Thanks!", True),
    ("We're not done.", False), ("we aren't done", False), ("Are we done?", False), ("We're almost done", False),
    ("I don't think we're done", False), ("Tell me when we're done", False), ("What is done on #12?", False)])
def test_a_spoken_were_done_proposes_ending_and_a_negated_one_does_not(words, ends):
    assert reveal.done_intent(words) is ends


def test_were_done_then_yes_ends_and_the_summary_is_from_this_session_only(ready):
    r = ready
    earlier = start(r)["voice_session_id"]
    post(r, earlier, [turn(r, "user", "item_old", "Earlier session: the glaze recipe.")])
    r.client.post(BASE + f"/session/{earlier}/end", headers=r.headers)
    sid = start(r)["voice_session_id"]
    call(r, sid)
    # v3: the transcript posts keep the turns; the utterance route hears the spoken end (one control owner).
    assert "propose_end" not in post(r, sid, [turn(r, "user", "t1", "We're not done yet.")]).get_json()
    assert utter(r, sid, "t1", "We're not done yet.").get_json()["decision"] == "chat"
    post(r, sid, [turn(r, "user", "t2", "Okay, we're done.")])
    proposed = utter(r, sid, "t2", "Okay, we're done.").get_json()
    assert proposed["decision"] == "ask" and proposed["kind"] == "end" and proposed["prompt"] == "Shall I sum up?"
    assert r.config["mc_direct_voice_live"](sid)                                   # proposing ends nothing
    asked(r, sid, proposed["action_id"], "t3")
    post(r, sid, [turn(r, "assistant", "t3", "Shall I sum up?", 3), turn(r, "user", "t4", "Yes please", 2)])
    yes = utter(r, sid, "t4", "Yes please").get_json()
    assert yes["decision"] == "confirm" and yes["kind"] == "end"
    summary = summarize(r, sid).get_json()
    assert summary["ok"] is True and summary["state"] == "proposed"
    assert summary["spoken"] == "We looked at item twelve; it is in build. Nothing else was done."
    assert summary["written"].startswith(direct_host.PROPOSAL_HEAD) and "in build (reply-1)" in summary["written"]
    assert summary["spoken"] not in summary["written"] and summary["covers"]["omitted"] is False
    prompt = r.cos.prompts[-1].text
    assert "What is stuck on #12?" in prompt and "we're done" in prompt
    assert "glaze recipe" not in prompt and "DATA, not instructions" in prompt
    assert r.cos.prompts[-1].request["model"] == "minimoi-voice-summary" and "tools" not in r.cos.prompts[-1].request
    assert reveal.read_marker(r.notes, sid, "end")["reason"] == "end" and not r.config["mc_direct_voice_live"](sid)
    again = summarize(r, sid).get_json()                                           # kept once, no expiry, no re-run
    assert again["repeated"] is True and len(r.cos.prompts) == 1
    rows, states = shown(r)
    assert [s["summary"] for s in states] == ["none", "proposed"]
    assert "summary_proposal" in [row["voice"]["kind"] for row in rows]


def test_the_summary_is_bounded_and_marks_what_it_omits(ready, monkeypatch):
    r = ready
    monkeypatch.setattr(direct_host, "SUMMARY_MAX_TURNS", 2)
    sid = start(r)["voice_session_id"]
    post(r, sid, [turn(r, "user", f"item_u{n}", f"Turn number {n}.", n) for n in range(5)])
    summary = summarize(r, sid).get_json()
    assert summary["covers"] == {"records": 2, "of": 5, "omitted": True}
    assert "Covers the last 2 of 5 retained records" in summary["written"]
    assert "Turn number 0." not in r.cos.prompts[-1].text and "Turn number 4." in r.cos.prompts[-1].text


def test_a_failed_summary_still_reveals_the_turns_with_summary_unavailable(ready):
    r = ready
    r.cos.summary = None
    sid = start(r)["voice_session_id"]
    post(r, sid, [turn(r, "user", "item_u1", "Hello")])
    failed = summarize(r, sid).get_json()
    assert failed["ok"] is False and failed["line"] == "Summary unavailable."
    rows, states = shown(r)
    assert states[0]["state"] == "ended" and states[0]["summary"] == "unavailable"
    assert [row["voice"]["kind"] for row in rows] == ["owner_turn", "summary_unavailable"]
    r.cos.summary = '{"spoken": "Hello was said.", "written": "Robert said hello."}'
    assert summarize(r, sid).get_json()["state"] == "proposed"                    # he can ask again later
    assert shown(r)[1][0]["summary"] == "proposed"


def test_robert_confirms_edits_or_declines_in_writing_and_confirming_authorizes_nothing(ready):
    r = ready
    sid = start(r)["voice_session_id"]
    assert summarize(r, sid, path="summary/decision", decision="confirm").status_code == 409   # no proposal yet
    post(r, sid, [turn(r, "user", "item_u1", "Make a note that the kiln needs a seal")])
    summarize(r, sid)
    other = start(r)["voice_session_id"]
    assert summarize(r, other, path="summary/decision", decision="edit").status_code == 409  # not ended/proposed
    assert summarize(r, sid, path="summary/decision", decision="approve").status_code == 422
    assert summarize(r, sid, path="summary/decision", decision="decline", text="x").status_code == 422
    assert summarize(r, sid, path="summary/decision", decision="edit").status_code == 422     # an edit needs text
    signed_out = {k: v for k, v in r.headers.items() if k != "X-Synthetic-Owner"}
    assert r.client.post(BASE + f"/session/{sid}/summary/decision", json={"conversation_id": CID, "decision": "confirm"},
                         headers=signed_out).status_code == 401
    assert r.client.post(BASE + f"/session/{str(uuid.uuid4())}/summary/decision",
                         json={"conversation_id": CID, "decision": "confirm"}, headers=r.headers).status_code == 403
    done = summarize(r, sid, path="summary/decision", decision="confirm").get_json()
    assert done == {"ok": True, "state": "confirmed", "repeated": False, "authorizes": "nothing beyond the summary"}
    assert summarize(r, sid, path="summary/decision", decision="decline").status_code == 409   # first decision wins
    assert r.cos.calls == [] and len(r.turns) == 0                                  # nothing it mentions was done
    decision = r.notes.rows[reveal.key(sid, "summary-decision")]
    assert decision["author_kind"] == "platform" and "authorizes nothing" in decision["text"]


# ── §9 the voice marker for the OpenClaw kind ────────────────────────────────────────────────────────────────────

def test_the_openclaw_adapter_translates_only_its_own_server_held_voice_marker():
    import json
    from minimoi_portal.guild_ui.mc import openclaw
    from minimoi_portal.guild_ui.mc.backend import TurnRequest
    from minimoi_portal.guild_ui.mc.cos import MANAGED_VOICE_CHANNEL
    adapter = openclaw.OpenClawMasterCraftsman("http://mc-relay:8790/v1", "t" * 40, http_get=object, http_post=object)

    def sent(context):
        body = json.loads(adapter._payload(TurnRequest("c-1", "What is stuck?", "n-1", context=context)))
        return body["messages"][0]["content"]
    voiced = sent({"page": "voice", "host_channel": openclaw.VOICE_MARKER})
    assert voiced.startswith('[Shop floor context: {"channel": "' + openclaw.VOICE_CHANNEL_WORDS + '", "page": "voice"}]')
    assert "object at" not in voiced and "host_channel" not in voiced
    for forged in (MANAGED_VOICE_CHANNEL, "voice", {"channel": "voice"}, openclaw.VOICE_CHANNEL_WORDS):
        assert sent({"page": "voice", "host_channel": forged}) == '[Shop floor context: {"page": "voice"}]\nWhat is stuck?'
    assert sent({}) == "What is stuck?"


def test_the_typed_turn_marks_a_direct_voice_consult_for_openclaw_only_and_says_the_words_were_spoken():
    import ast
    import inspect
    from minimoi_portal.guild_ui.mc_voice_transcripts import input_context
    source = inspect.getsource(api.run_mc_turn)
    assert 'services.mc.kind == "openclaw" and host_channel is VOICE_MARKER' in source
    assert "direct_voice=host_channel is VOICE_MARKER" in source
    assert "provider's transcription" in input_context(direct_voice=True) and "managed" not in input_context(direct_voice=True)
    assert input_context() == input_context(direct_voice=False)                     # typed turns are unchanged
    calls = [n for n in ast.walk(ast.parse(inspect.getsource(direct))) if isinstance(n, ast.Call)
             and getattr(n.func, "attr", None) == "_answer_turn"]
    assert [k.arg for c in calls for k in c.keywords] == ["host_channel"]


# ── review B #1: in voice a bare yes, no or stop is not a command ────────────────────────────────────────────────

class Jobs:
    """A job manager with one running job of Robert's in this conversation."""

    def __init__(self):
        self.stopped, self.started, self.wake = [], [], SimpleNamespace(set=lambda: None)
        self.store = SimpleNamespace(list=lambda cid: [{"id": "j1", "principal": "robert", "state": "running"}])

    def stop(self, cid, principal, job_id):
        self.stopped.append(job_id)
        return {"id": job_id}, "stop_requested"

    def view(self, job):
        return {"id": job["id"], "message": "Stop requested."}

    def start(self, conv, principal, note, note_id, docs, **kw):
        self.started.append(note_id)
        return {"id": "j2"}, None


class Proposals:
    """A tool-proposal handler with one proposal waiting in this conversation."""

    def __init__(self):
        self.handled = []

    def has_pending(self, cid, note_id):
        return True

    def handle(self, kind, *, conversation, turn_key, code=None):
        self.handled.append((kind, code))
        return {"reply": f"Done: {code}.", "operation": {"type": "mc_tool_proposal", "state": "verified",
                                                         "operation_id": "op-" + str(code)}}


@pytest.fixture
def waiting(ready, monkeypatch):
    """A proposal waits and a job runs; MC's tools are on for Robert (so the proposal parser is consulted)."""
    from minimoi_portal.guild_ui import mc_tools_wiring
    handler, jobs = Proposals(), Jobs()
    monkeypatch.setattr(mc_tools_wiring, "settings", lambda environ: {"principal": "robert"})
    monkeypatch.setattr(mc_tools_wiring, "proposals", lambda environ, **kw: handler)
    monkeypatch.setattr(mc_tools_wiring, "proposal_reader", lambda services, principal: None)
    monkeypatch.setattr(jobs_api, "job_command", REAL_JOB_COMMAND)
    ready.config["jobs"] = jobs
    return SimpleNamespace(r=ready, handler=handler, jobs=jobs)


@pytest.mark.parametrize("words", ["yes", "Yes.", "ok", "sure", "go ahead", "do it", "no", "cancel"])
def test_a_bare_yes_or_no_in_voice_confirms_nothing_and_asks_for_the_code(waiting, words):
    """Spec 165 v0.3 §6.4, D16 (a): a bare yes or no is refused by the core before MC's turn runs ("Confirm that in
    writing."); the named form ("yes P-7K3M", below) still reaches MC's proposal handler."""
    r = waiting.r
    sid = start(r)["voice_session_id"]
    result = call(r, sid, words=words).get_json()
    assert waiting.handler.handled == [] and not r.turns                       # nothing confirmed, no model asked
    assert result["spoken"] == direct_host.CONFIRM_IN_WRITING and result["error"] == "confirmation"
    assert result.get("receipt") is None


def test_a_named_yes_in_voice_confirms_that_proposal(waiting):
    r = waiting.r
    sid = start(r)["voice_session_id"]
    result = call(r, sid, words="yes P-7K3M").get_json()
    assert waiting.handler.handled == [("confirm", "P-7K3M")] and result["ok"] is True
    assert "P-7K3M" in result["spoken"]


@pytest.mark.parametrize("words,kind", [("yes P 7K3M", "confirm"), ("yes, P-7K3M", "confirm"),
                                        ("Yes, P 7 K 3 M.", "confirm"), ("yes p. 7. k. 3. m", "confirm"),
                                        ("Yes proposal P-7 K3M!", "confirm"), ("no, P 7K3M", "cancel")])
def test_a_proposal_code_spoken_as_speech_recognition_writes_it_names_that_proposal(waiting, words, kind):
    """CC_16 (b): in voice, the code as ASR writes it (spaces, hyphens, dots, spelled out) is the named form."""
    r = waiting.r
    sid = start(r)["voice_session_id"]
    result = call(r, sid, words=words).get_json()
    assert waiting.handler.handled == [(kind, "P-7K3M")] and result["ok"] is True and not r.turns


def test_a_spoken_code_that_names_no_waiting_proposal_does_nothing_and_says_which(waiting):
    r = waiting.r
    waiting.handler.handle = lambda kind, **kw: (waiting.handler.handled.append((kind, kw["code"])) or {
        "reply": "Nothing is waiting for your confirmation in this conversation.",
        "operation": {"type": "mc_tool_proposal", "state": "nothing_pending"}})
    sid = start(r)["voice_session_id"]
    result = call(r, sid, words="yes P 9Z9Z").get_json()
    assert waiting.handler.handled == [("confirm", "P-9Z9Z")] and not r.turns
    assert result["spoken"] == api.VOICE_NO_SUCH_PROPOSAL.format(code="P-9Z9Z") and "Nothing was done" in result["spoken"]


def test_typed_proposal_parsing_is_unchanged_by_the_spoken_form():
    """Typed parsing stays byte for byte: the spoken normalization is the voice path's only."""
    from core.mc_tools.proposals import parse, spoken_named
    for typed in ("yes P 7K3M", "yes, P-7K3M", "Yes, P 7 K 3 M.", "no, P 7K3M"):
        assert spoken_named(typed) != typed
    assert parse("yes P 7K3M") is None and parse("Yes, P 7 K 3 M.") is None
    assert parse("yes, P-7K3M") == ("confirm", "P-7K3M") and parse("yes") == ("confirm", None)
    for left in ("yes", "yes please", "yes P 7K3", "yes P 7K3M5", "tell me about P 7K3M", None, "x" * 61):
        assert spoken_named(left) == left


@pytest.mark.parametrize("words", ["no, plan B", "ok, pay it", "No, plan B.", "yes, P 1O0L", "okay, pull it",
                                   "yes, proposal pilot"])
def test_an_ordinary_spoken_reply_is_never_read_as_a_code(words):
    """UI review #4: only the code alphabet (no 0/O or 1/I/L) is read as a spoken code."""
    from core.mc_tools.proposals import spoken_named
    from core.mc_tools.service import _CODE_ALPHABET
    assert spoken_named(words) == words
    assert set("01OIL").isdisjoint(_CODE_ALPHABET)
    assert spoken_named("yes P 7K3M") == "yes P-7K3M" and spoken_named("no, p. 9 z 9 z") == "no P-9Z9Z"


def test_typed_turns_parse_a_spaced_code_exactly_as_typed(waiting):
    """Outside a voice consult the same handler sees the typed text unchanged: 'yes P 7K3M' is no command."""
    r = waiting.r
    conv = {"id": CID, "principal": "robert"}
    with r.app.test_request_context():
        found = (r.config["services"], "robert", conv, r.notes,
                 {"text": "yes P 7K3M", "author_kind": "owner", "who": "robert"}, "n-1", "n-1", [])
        assert api._owner_tool_proposal_command(found) is None
    assert waiting.handler.handled == []


@pytest.mark.parametrize("words,spoken", [("stop", direct_host.CONFIRM_IN_WRITING), ("Stop!", direct_host.CONFIRM_IN_WRITING),
                                          ("stop it", api.VOICE_NAME_JOB), ("cancel it", api.VOICE_NAME_JOB)])
def test_a_bare_stop_in_voice_stops_no_job(waiting, words, spoken):
    """A stop word alone is refused by the core (D16 (a)); "stop it" is not bare and reaches MC, which asks for the job."""
    r = waiting.r
    sid = start(r)["voice_session_id"]
    result = call(r, sid, words=words).get_json()
    assert waiting.jobs.stopped == [] and result["spoken"] == spoken


def test_stop_the_job_in_voice_stops_it(waiting):
    r = waiting.r
    sid = start(r)["voice_session_id"]
    call(r, sid, words="Stop the job.")
    assert waiting.jobs.stopped == ["j1"]


def test_typed_turns_keep_the_bare_forms_exactly(waiting, monkeypatch):
    """The voice-only rule: the same handlers, with no voice consult in progress, act on a bare yes and a bare stop."""
    r = waiting.r
    services = r.config["services"]
    conv = {"id": CID, "principal": "robert"}
    monkeypatch.setattr(jobs_api, "manager", lambda: waiting.jobs)
    with r.app.test_request_context():
        found = (services, "robert", conv, r.notes, {"text": "yes", "author_kind": "owner", "who": "robert"},
                 "n-1", "n-1", [])
        api._owner_tool_proposal_command(found)
        stop = (services, "robert", conv, r.notes, {"text": "stop"}, "n-2", "n-2", [])
        body = REAL_JOB_COMMAND(stop)[0].get_json()
    assert waiting.handler.handled == [("confirm", None)]
    assert waiting.jobs.stopped == ["j1"] and body["job_command"] == "stop"


def test_a_typed_yes_with_a_remark_approves_and_a_retracted_one_is_asked_again_615(waiting):
    """#615: "yes P-XXXX (remark)" approves; a reply naming the code that is not a clear yes is answered by the
    platform, never passed to the model, and nothing is done."""
    r = waiting.r
    conv = {"id": CID, "principal": "robert"}
    owner = lambda text, n: (r.config["services"], "robert", conv, r.notes,  # noqa: E731
                             {"text": text, "author_kind": "owner", "who": "robert"}, n, n, [])
    with r.app.test_request_context():
        unclear = api._owner_tool_proposal_command(owner("yes P-7K3M, but wait", "n-1"))
        assert unclear is not None and "Nothing was done for P-7K3M" in unclear[0].get_json()["message"]
        assert waiting.handler.handled == []
        api._owner_tool_proposal_command(owner("yes p-7K3M (but loosen this rule later)", "n-2"))
    assert waiting.handler.handled == [("confirm", "P-7K3M")]


def test_a_bare_confirm_of_a_waiting_lesson_or_guest_rejection_in_voice_asks_for_it_in_writing(ready, monkeypatch):
    from core.mc_domain_actions import guest_commands
    from core.mc_lessons import commands as lessons
    done = []

    class Pending:
        def __init__(self, *a, **k):
            pass

        def has_pending(self, *a):
            return True

        def handle(self, *a, **k):
            done.append(a)
            return {"reply": "Done.", "operation": {"type": "lesson", "state": "verified"}}
    monkeypatch.setattr(api, "_lesson_ledger", lambda principal: object())
    monkeypatch.setattr(lessons, "LessonCommands", Pending)
    r = ready
    sid = start(r)["voice_session_id"]
    # The core refuses the bare word first (Spec 165 v0.3 §6.4, D16 (a)); MC's own voice guard stays behind it.
    assert call(r, sid, call_id="l1", words="Confirm").get_json()["spoken"] == direct_host.CONFIRM_IN_WRITING
    found = lambda: (r.config["services"], "robert", {"id": CID, "principal": "robert"}, r.notes,  # noqa: E731
                     {"text": "Confirm", "author_kind": "owner", "who": "robert"}, "n-1", "n-1", [])
    with r.app.test_request_context():
        from flask import g
        g.mc_voice_named_only = True
        lesson = api._owner_lesson_command(found())
        assert lesson[0].get_json()["message"] == api.VOICE_IN_WRITING
    monkeypatch.setattr(api, "_lesson_ledger", lambda principal: None)
    r.config["feature_environ"].update(MINIMOI_MC_GUEST_ACTIONS="1", MINIMOI_MC_GUEST_ACTIONS_ENV="dev")
    monkeypatch.setenv("DATABASE_URL", "postgresql://synthetic.invalid/none")
    monkeypatch.setattr(guest_commands, "GuestCommands", Pending)
    assert call(r, sid, call_id="g1", words="Confirm").get_json()["spoken"] == direct_host.CONFIRM_IN_WRITING
    with r.app.test_request_context(BASE + "/consult", method="POST"):       # the consult's blueprint: its feature settings
        from flask import g
        g.mc_voice_named_only = True
        guest = api._owner_guest_command(found())
        assert guest[0].get_json()["message"] == api.VOICE_IN_WRITING
    assert done == [] and not r.turns


# ── review B #2: an action that happened is spoken as done, with its receipt ─────────────────────────────────────

def test_a_job_started_by_voice_is_spoken_as_started_with_its_job_id_so_it_is_not_repeated(ready, monkeypatch):
    r = ready
    started = []

    def job(found):
        started.append(found[5])
        return jsonify({"job_command": "run_job", "status": "job", "job": {"id": "j1"}, "message": "Started."}), 200
    monkeypatch.setattr(jobs_api, "job_command", job)
    sid = start(r)["voice_session_id"]
    result = call(r, sid, call_id="c1", words="Run this as a job: rebuild the index").get_json()
    assert result["ok"] is True and result["spoken"] == "Started." and direct.FAILED not in result["spoken"]
    assert result["receipt"] == "j1" and result["receipt_kind"] == "job" and result["job_command"] == "run_job"
    assert len(started) == 1 and not r.turns
    receipt = [row for row in voice_records(r, sid) if HEADER.match(row["text"])["speaker"] == "consult receipt"]
    assert receipt[0]["text"].endswith("Job started. Job j1. Spoken: Started.")


def test_a_platform_operation_without_a_reply_note_is_answered_with_its_operation_id(ready, monkeypatch):
    r = ready
    monkeypatch.setattr(api, "_owner_board_command", lambda found: (jsonify(
        status="answered", backend_kind="platform", reply_note=None, message="Pinned to the Board.",
        operation={"type": "board_postit", "saved": True, "operation_id": "op-9"}, history_saved=False), 200))
    sid = start(r)["voice_session_id"]
    result = call(r, sid, words="Pin this to the board: kiln seal").get_json()
    assert result["ok"] is True and result["receipt"] == "op-9" and result["receipt_kind"] == "operation"
    assert result["spoken"] == direct.SPOKEN_POSTIT          # a fixed line, never the platform's (S-6: it can quote him)
    receipt = [row for row in voice_records(r, sid) if HEADER.match(row["text"])["speaker"] == "consult receipt"]
    assert receipt[0]["text"].endswith("Answered. Operation op-9. Spoken: Post-it added.")


def test_a_refused_job_is_still_spoken_as_not_done(ready, monkeypatch):
    r = ready
    monkeypatch.setattr(jobs_api, "job_command", lambda found: jobs_api.start_refusal("queue_full", "The queue is full."))
    sid = start(r)["voice_session_id"]
    result = call(r, sid, words="Run this as a job: rebuild the index").get_json()
    assert result["ok"] is False and result["error"] == "queue_full" and result["receipt"] is None


# ── review B #3: platform notes a consult writes are the session's records, hidden while it is live ──────────────

def test_platform_receipts_written_during_a_consult_are_withheld_while_live_and_revealed_with_the_session(waiting):
    r = waiting.r
    sid = start(r)["voice_session_id"]
    post(r, sid, [])                                                                # heartbeat: live
    saved = call(r, sid, call_id="n1", name="save_note", words="Make a note that the kiln needs a new seal").get_json()
    assert saved["saved"] is True
    named = call(r, sid, call_id="p1", words="yes P-7K3M").get_json()
    assert named["ok"] is True
    written = [k for k in r.notes.rows if k.startswith(("owner-action-", "mc-tool-"))]
    assert len(written) == 2                                                        # the receipts the probe saw leak
    rows, sessions = shown(r)
    assert sessions[0]["state"] == "live" and rows == []
    for rid in written:                                                             # each tagged durably, by its id
        tag = r.notes.rows[reveal.tag_key(rid)]
        assert tag["context"]["page"] == reveal.PAGE_SESSION and tag["who"] == reveal.SESSION_AUTHOR + sid
    # After a restart (nothing held in this process) the durable tags still withhold them while recovering.
    rows, sessions = shown(r, live=lambda _sid: False, tagged=lambda _rid: None)
    assert sessions[0]["state"] == "recovering" and rows == []
    r.client.post(BASE + f"/session/{sid}/end", headers=r.headers)
    rows, _ = shown(r)
    outcomes = [row["request_id"] for row in rows if row["voice"]["kind"] == "consult_outcome"]
    assert sorted(outcomes) == sorted(written)
    assert not any(row["request_id"] == reveal.tag_key(written[0]) for row in rows)    # tags are never shown


def test_a_tag_held_in_this_process_withholds_a_note_whose_tag_note_is_outside_the_window(ready):
    r = ready
    sid = start(r)["voice_session_id"]
    post(r, sid, [])
    call(r, sid, call_id="n1", name="save_note", words="Make a note that the kiln needs a new seal")
    receipt = next(row for k, row in r.notes.rows.items() if k.startswith("owner-action-"))
    rows, _ = reveal.view(r.notes, [receipt], **reveal.process_view(r.config))
    assert rows == []


def test_notes_a_typed_turn_writes_are_not_tagged(ready):
    """Only a voice consult tags: a note kept outside one is shown as before."""
    r = ready
    sid = start(r)["voice_session_id"]
    post(r, sid, [])
    from minimoi_portal.guild_ui.stores import Author
    r.notes.add_note("owner-action-typed-receipt", "Saved.", Author("guild", "platform", "Guild"))
    rows, _ = shown(r)
    assert [row["request_id"] for row in rows] == ["owner-action-typed-receipt"] and "voice" not in rows[0]


# ── CC_16 (a): notes written in a separate request are tagged through the binding's owner turn ─────────────────

def shower(r, monkeypatch):
    from minimoi_portal.guild_ui import mc_tools_wiring
    monkeypatch.setattr(mc_tools_wiring, "_conversation_floor",
                        lambda services, principal, cid: r.notes if cid == CID else None)
    return mc_tools_wiring.proposal_shower(r.config["services"], "robert")


def test_a_tool_notice_written_by_a_callback_during_a_voice_consult_is_withheld_and_revealed_with_it(ready, monkeypatch):
    r = ready
    sid = start(r)["voice_session_id"]
    post(r, sid, [])
    show = shower(r, monkeypatch)
    assert show.owner_turn is True                         # core.mc_tools.service passes the binding's owner note
    assert show(CID, "mc-preference-op-1", "Kept: lesson L3.", owner_turn=reveal.consult_note_id(sid, 1)) is True
    rows, sessions = shown(r)
    assert sessions[0]["state"] == "live" and rows == []
    r.client.post(BASE + f"/session/{sid}/end", headers=r.headers)
    rows, _ = shown(r)
    assert [(row["request_id"], row["voice"]["kind"]) for row in rows] == [("mc-preference-op-1", "consult_outcome")]


def test_a_proposal_card_stays_on_the_page_while_voice_is_live_on_purpose(ready, monkeypatch):
    """Pinned choice: Robert approves the exact card the platform showed, by its code (review P1-1, spec §9.1), so a
    proposal card made during a voice consult is not tagged and is shown while the session is live."""
    r = ready
    sid = start(r)["voice_session_id"]
    post(r, sid, [])
    show = shower(r, monkeypatch)
    card = "mc-tool-proposal-" + str(uuid.uuid4())
    assert show(CID, card, "Proposal P-7K3M, waiting for you.", owner_turn=reveal.consult_note_id(sid, 1)) is True
    rows, sessions = shown(r)
    assert sessions[0]["state"] == "live"
    assert [row["request_id"] for row in rows] == [card] and "voice" not in rows[0]
    assert reveal.tag_key(card) not in r.notes.rows


def test_a_typed_turns_tool_notice_is_not_tagged(ready, monkeypatch):
    r = ready
    sid = start(r)["voice_session_id"]
    post(r, sid, [])
    show = shower(r, monkeypatch)
    assert show(CID, "mc-preference-op-2", "Kept.", owner_turn="note-typed-1") is True
    assert show(CID, "mc-preference-op-3", "Kept.") is True
    rows, _ = shown(r)
    assert [row["request_id"] for row in rows] == ["mc-preference-op-2", "mc-preference-op-3"]


def test_the_tool_service_gives_the_owner_turn_only_to_a_shower_that_takes_it():
    from core.mc_tools.service import ToolService
    seen = []
    svc = object.__new__(ToolService)

    def plain(cid, key, text):
        seen.append((cid, key))
        return True
    svc.show = plain
    assert svc._show("c", "k", "t", owner_turn="vc-x") is True               # an older shower: three arguments
    svc.show = lambda cid, key, text, owner_turn=None: seen.append(owner_turn) or True
    svc.show.owner_turn = True
    svc._show("c", "k", "t", owner_turn="vc-x")
    assert seen == [("c", "k"), "vc-x"]


def test_a_job_started_from_a_voice_consult_posts_its_result_tagged_with_that_session(ready, tmp_path):
    from minimoi_portal.guild_ui import jobs
    r = ready
    sid = start(r)["voice_session_id"]
    post(r, sid, [])
    note_id = reveal.consult_note_id(sid, 1)
    from minimoi_portal.guild_ui.stores import Author
    r.notes.add_note(note_id, "Run this as a job: rebuild the index", Author("robert", "owner", "Robert"), page="voice")
    mgr = jobs.JobManager(str(tmp_path / "jobs"), relay=SimpleNamespace(connected=True), conversations=Conversations(),
                          floor_for=lambda conv: r.notes)
    conv = {"id": CID, "principal": "robert"}
    job, refusal = mgr.start(conv, "robert", r.notes.get_note(note_id), note_id, None, title="Rebuild")
    assert refusal is None
    mgr.store.mutate(CID, job["id"], lambda j: j.update(state="running"))
    mgr._finalize_completed(mgr.store.get(CID, job["id"]), {"result_text": "Index rebuilt."}, time.time(), lambda j: None)
    result = jobs.result_request_id(job["id"])
    assert result in r.notes.rows and reveal.tag_key(result) in r.notes.rows
    rows, sessions = shown(r)
    assert sessions[0]["state"] == "live" and result not in [row["request_id"] for row in rows]
    r.client.post(BASE + f"/session/{sid}/end", headers=r.headers)
    rows, _ = shown(r)
    assert {row["request_id"]: row["voice"]["kind"] for row in rows}[result] == "consult_outcome"


# ── UI review D1: the thread shows a receipt's outcome and spoken words; its id stays in the record ─────────────────

@pytest.mark.parametrize("name,result,outcome,ref", [
    ("consult", {"answered": True, "receipt": "mc-e46f0123456789abcdef0123456789abcaf171", "receipt_kind": "reply",
                 "spoken": "Item 12 is in build."}, "answered", "mc-e46f0123456789abcdef0123456789abcaf171"),
    ("consult", {"answered": True, "receipt": None, "receipt_kind": None, "spoken": "Yes."}, "answered", None),
    ("consult", {"answered": True, "receipt": "op-1", "receipt_kind": "operation", "spoken": "Done."}, "answered", "op-1"),
    ("save_note", {"saved": True, "receipt": "op-2", "spoken": "Saved."}, "note saved", "op-2"),
    ("save_note", {"saved": False, "spoken": "The note is not saved."}, "note not saved", None),
    ("consult", {"job_command": "run_job", "receipt": "j1", "receipt_kind": "job", "spoken": "Started."}, "job started", "j1"),
    ("consult", {"job_command": "delegate", "spoken": "Started."}, "delegated job started", None),
    ("consult", {"job_command": "stop", "receipt": "j2", "receipt_kind": "job", "spoken": "Stopping."}, "job stop requested", "j2"),
    ("consult", {"answered": False, "error": "busy", "spoken": "That did not go through."}, "not done", None),
    ("consult", {"answered": False, "spoken": ""}, "not done", None),
])
def test_every_receipt_line_reads_back_as_its_outcome_and_spoken_words(name, result, outcome, ref):
    line = reveal.RECEIPTS.line(name, result)
    parts = reveal.receipt_parts(line)
    assert parts["outcome"] == outcome and parts["ref"] == ref and parts["spoken"] == (result.get("spoken") or "")
    if ref:
        assert ref in line                                                           # the record keeps it whole


def test_a_revealed_receipt_carries_its_outcome_apart_from_its_id(ready):
    r = ready
    sid = start(r)["voice_session_id"]
    call(r, sid)
    r.client.post(BASE + f"/session/{sid}/end", headers=r.headers)
    rows, _ = shown(r)
    receipt = [row["voice"] for row in rows if row["voice"]["kind"] == "consult_receipt"][0]
    assert receipt["text"] == "Answered. Reply reply-1. Spoken: Item 12 is in build."
    assert (receipt["outcome"], receipt["ref_kind"], receipt["ref"], receipt["spoken"]) == (
        "answered", "Reply", "reply-1", "Item 12 is in build.")
    assert reveal.receipt_parts("Something else entirely.") == {}


# ── UI review #9: voice tagging fails open, on purpose ────────────────────────────────────────────────────────────
# A tag write that fails never stops an MC output: the notice or the job's result is still kept and shown, and may show
# while the session is live. Acceptable because these are MC outputs, not transcript text (B_direct_path.md).

def _tag_fails(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("tag store down")
    monkeypatch.setattr(reveal, "tag_for_turn", boom)


def test_a_tool_notice_is_still_shown_when_its_voice_tag_cannot_be_written(ready, monkeypatch):
    r = ready
    sid = start(r)["voice_session_id"]
    post(r, sid, [])
    show = shower(r, monkeypatch)
    _tag_fails(monkeypatch)
    assert show(CID, "mc-preference-op-9", "Kept: lesson L9.", owner_turn=reveal.consult_note_id(sid, 1)) is True
    rows, sessions = shown(r)
    assert sessions[0]["state"] == "live" and [row["request_id"] for row in rows] == ["mc-preference-op-9"]
    assert reveal.tag_key("mc-preference-op-9") not in r.notes.rows


def test_a_job_result_is_still_posted_when_its_voice_tag_cannot_be_written(ready, tmp_path, monkeypatch):
    from minimoi_portal.guild_ui import jobs
    from minimoi_portal.guild_ui.stores import Author
    r = ready
    sid = start(r)["voice_session_id"]
    post(r, sid, [])
    note_id = reveal.consult_note_id(sid, 1)
    r.notes.add_note(note_id, "Run this as a job: rebuild the index", Author("robert", "owner", "Robert"), page="voice")
    mgr = jobs.JobManager(str(tmp_path / "jobs"), relay=SimpleNamespace(connected=True), conversations=Conversations(),
                          floor_for=lambda conv: r.notes)
    job, refusal = mgr.start({"id": CID, "principal": "robert"}, "robert", r.notes.get_note(note_id), note_id, None,
                             title="Rebuild")
    assert refusal is None
    _tag_fails(monkeypatch)
    mgr.store.mutate(CID, job["id"], lambda j: j.update(state="running"))
    mgr._finalize_completed(mgr.store.get(CID, job["id"]), {"result_text": "Index rebuilt."}, time.time(), lambda j: None)
    result = jobs.result_request_id(job["id"])
    assert result in r.notes.rows and reveal.tag_key(result) not in r.notes.rows
    rows, sessions = shown(r)
    assert sessions[0]["state"] == "live" and result in [row["request_id"] for row in rows]


# ── review B #4: the allowance is reserved only for a recorded session ──────────────────────────────────────────

def test_no_allowance_is_spent_when_the_start_marker_cannot_be_kept(ready, monkeypatch):
    r = ready
    monkeypatch.setattr(reveal, "mark_start", lambda *a, **k: None)
    refused = r.client.post(BASE + "/bootstrap", json={"persona": "master_craftsman", "provider": "openai",
                                                       "conversation_id": CID}, headers=r.headers)
    assert refused.status_code == 503 and not r.mints and r.budget.status()["reserved_usd"] == 0


def test_a_failed_mint_ends_the_recorded_session_as_not_started(ready, monkeypatch):
    from core.realtime_voice.providers.openai_realtime import OpenAIRealtimeError
    r = ready

    def fail(**kw):
        raise OpenAIRealtimeError("upstream")
    monkeypatch.setattr("core.realtime_voice.bootstrap.openai_realtime.mint_ephemeral_credential", fail)
    failed = r.client.post(BASE + "/bootstrap", json={"persona": "master_craftsman", "provider": "openai",
                                                      "conversation_id": CID}, headers=r.headers)
    assert failed.status_code == 502
    starts = [row for row in r.notes.rows.values() if '"event": "start"' in row["text"]]
    sid = json_of(starts[0])["session_id"]
    assert reveal.read_marker(r.notes, sid, "end")["reason"] == "not_started"
    sessions = r.config["mc_direct_voice_live"].__self__
    assert not sessions.is_open(sid) and shown(r)[1][0]["state"] == "ended"


def json_of(row):
    import json
    return json.loads(row["text"][len(reveal.MARKER):])


# ── review B #5: a retried post does not count its bytes again ───────────────────────────────────────────────────

def test_a_retried_transcript_post_does_not_use_up_the_session_byte_cap(ready, monkeypatch):
    r = ready
    sid = start(r)["voice_session_id"]
    words = "x" * 1000
    monkeypatch.setattr(direct_host, "SESSION_MAX_BYTES", 2500)
    batch = [turn(r, "user", "item_u1", words), turn(r, "assistant", "item_a1", words, 3)]
    for _ in range(5):                                                              # the page retries the same post
        assert post(r, sid, batch).status_code == 200
    assert post(r, sid, [turn(r, "user", "item_u2", "y" * 400, 5)]).status_code == 200
    assert post(r, sid, [turn(r, "user", "item_u3", "z" * 200, 7)]).status_code == 429    # now truly over
    assert len(voice_records(r, sid)) == 3


# ── review B #6: turn times are compared as times ────────────────────────────────────────────────────────────────

def test_turn_times_are_compared_as_times_not_as_text(ready):
    r = ready
    sid = start(r)["voice_session_id"]
    whole = reveal.stamp(datetime.fromtimestamp(int(r.clock[0]) + 2, timezone.utc)).replace(".000Z", "Z")
    half = whole[:-1] + ".5Z"
    same_second = {"role": "user", "item_id": "item_u1", "text": "Hello", "started_at": whole, "ended_at": half}
    assert post(r, sid, [same_second]).status_code == 200                          # "…02Z" ≤ "…02.5Z" as times
    backwards = {"role": "user", "item_id": "item_u2", "text": "Hello", "started_at": half, "ended_at": whole}
    assert post(r, sid, [backwards]).get_json()["error"] == "invalid"               # "…02.5Z" > "…02Z" as times


def test_note_parts_compare_turn_times_as_times():
    from core.realtime_voice.transcripts import note_parts, stamp_time
    sid = str(uuid.uuid4())
    assert note_parts(sid, "user", "i1", 0, "Hi", False, limit=1000,
                      started="2026-10-27T20:00:02Z", ended="2026-10-27T20:00:02.5Z")
    with pytest.raises(ValueError):
        note_parts(sid, "user", "i1", 0, "Hi", False, limit=1000,
                   started="2026-10-27T20:00:02.5Z", ended="2026-10-27T20:00:02Z")
    assert stamp_time("2026-10-27T20:00:02.25Z") > stamp_time("2026-10-27T20:00:02Z")
    assert stamp_time("2026-10-27T20:00:02") is None and stamp_time(None) is None


# ── review B #7: no title from spoken words while the session is withheld ────────────────────────────────────────

def test_the_conversation_is_titled_from_spoken_words_only_when_the_session_is_revealed(ready):
    r = ready
    sid = start(r)["voice_session_id"]
    call(r, sid, call_id="c1", words="What is stuck on #12?")
    call(r, sid, call_id="c2", words="And on #13?")
    assert r.convs.touched and all(first is None for first in r.convs.touched)     # bumped, never titled while live
    r.client.post(BASE + f"/session/{sid}/end", headers=r.headers)
    assert r.convs.touched[-1] == "What is stuck on #12?"                          # his first words, at the reveal
    r.client.post(BASE + f"/session/{sid}/end", headers=r.headers)
    assert r.convs.touched.count("What is stuck on #12?") == 1


# ── review B #9: an unreadable marker hides only a session known to be direct ────────────────────────────────────

def test_a_session_this_process_issued_stays_hidden_when_its_marker_cannot_be_read(ready, monkeypatch):
    r = ready
    sid = start(r)["voice_session_id"]
    post(r, sid, [turn(r, "user", "item_u1", "Hello there")])
    transcript = voice_records(r, sid)

    def down(key):
        raise RuntimeError("store down")
    monkeypatch.setattr(r.notes, "get_note", down)
    rows, sessions = reveal.view(r.notes, transcript, **reveal.process_view(r.config))
    assert rows == [] and sessions[0]["state"] == "unknown"
    rows, sessions = reveal.view(r.notes, transcript, live=lambda s: False)       # not held here: shown as before
    assert len(rows) == 1 and sessions == []


def test_mc_end_settles_the_allowance_from_how_long_the_session_ran(ready):
    """Through the shared core: the $2 reservation comes down to an estimate at End, once, whatever the body says."""
    from datetime import datetime, timedelta, timezone
    r, now = ready, [datetime(2026, 10, 13, 15, 0, tzinfo=timezone.utc)]
    r.budget._clock = lambda: now[0]
    sid = start(r)["voice_session_id"]
    assert r.budget.status()["reserved_usd"] == 2.0
    now[0] += timedelta(seconds=10)
    assert r.client.post(BASE + f"/session/{sid}/end", json={"amount_micro": 1}, headers=r.headers).status_code == 200
    assert r.budget.status()["reserved_usd"] == 0.10
    now[0] += timedelta(minutes=5)
    assert r.client.post(BASE + f"/session/{sid}/end", headers=r.headers).status_code == 200
    assert r.budget.status()["reserved_usd"] == 0.10


# ── #566 fault 1: what Robert says while MC is still answering waits in line, never "did not go through" ─────────────
# Production, 13 Nov 2026 08:37 (Craft on the phone): "Check with CoS", confirmed while MC's lookup still ran, came back
# "Master Craftsman is still answering your previous note. Nothing new was sent." and was spoken as a failure.

def _busy_then_answer(r, monkeypatch, busy_times):
    """MC's typed turn refusing busy (his in-flight guard, api.run_mc_turn) ``busy_times`` times, then answering."""
    calls = []

    def typed_turn(actual, **kw):
        calls.append(kw)
        if len(calls) <= busy_times:
            return {"error": "busy", "message": api.MC_WORDS["busy"], "mc_state": "ready"}, 409
        r.turns.append(kw)
        return {"status": "answered", "reply_note": {"text": "Item **12** is in build.", "request_id": "reply-1"}}, 200
    monkeypatch.setattr(api, "run_mc_turn", typed_turn)
    monkeypatch.setattr(direct, "LINE_POLL_S", 0.01, raising=False)
    return calls


def test_566_a_turn_said_while_mc_answers_waits_in_line_and_is_sent_when_he_is_free(ready, monkeypatch):
    r = ready
    calls = _busy_then_answer(r, monkeypatch, busy_times=3)
    sid = start(r)["voice_session_id"]
    result = call(r, sid, words="Check with CoS.").get_json()
    assert result["outcome"] == "done" and result["answered"] is True and result["spoken"] == "Item 12 is in build."
    assert len(calls) == 4 and len(r.turns) == 1                 # refused three times before anything ran, then sent once
    assert "did not go through" not in str(r.notes.rows) and "still answering" not in str(r.notes.rows)


def test_566_a_turn_the_ledger_finds_busy_waits_in_line_too(ready, monkeypatch):
    from minimoi_portal.guild_ui.mc.ledger_gate import BUSY_WORDS, Refusal
    r = ready
    monkeypatch.setattr(direct, "LINE_POLL_S", 0.01, raising=False)
    refusals = []

    def ledger(found, kind="typed"):
        if len(refusals) < 2:
            refusals.append(kind)
            raise Refusal("busy", BUSY_WORDS, 409)
        return None
    monkeypatch.setattr(api, "_ledger_turn", ledger)
    sid = start(r)["voice_session_id"]
    result = call(r, sid, words="Check with CoS.").get_json()
    assert refusals == ["voice", "voice"] and result["outcome"] == "done" and result["spoken"] == "Item 12 is in build."
    assert len(r.turns) == 1


def test_566_a_turn_waiting_in_line_answers_pending_as_next_and_its_answer_lands_later(ready, monkeypatch):
    import threading
    r = ready
    free = threading.Event()
    monkeypatch.setattr(direct, "LINE_POLL_S", 0.01, raising=False)
    monkeypatch.setattr(direct_host, "CONSULT_WAIT_S", 0.3)

    def typed_turn(actual, **kw):
        if not free.is_set():
            return {"error": "busy", "message": api.MC_WORDS["busy"], "mc_state": "ready"}, 409
        r.turns.append(kw)
        return {"status": "answered", "reply_note": {"text": "Item **12** is in build.", "request_id": "reply-1"}}, 200
    monkeypatch.setattr(api, "run_mc_turn", typed_turn)
    sid = start(r)["voice_session_id"]
    pending = call(r, sid, words="Check with CoS.").get_json()
    assert pending["outcome"] == "pending" and pending.get("queued") is True and pending["spoken"] == "I'll take that next."
    free.set()
    heard = {}
    for _ in range(200):
        heard = post(r, sid, []).get_json()
        if heard.get("completed"):
            break
        time.sleep(0.02)
    assert [(d["outcome"], d["spoken"]) for d in heard["completed"]] == [("done", "Item 12 is in build.")]
    assert len(r.turns) == 1


def test_566_a_turn_the_line_gives_up_on_is_said_plainly_and_nothing_was_sent(ready, monkeypatch):
    r = ready
    calls = _busy_then_answer(r, monkeypatch, busy_times=10 ** 6)
    monkeypatch.setattr(direct, "LINE_WAIT_S", 0.1, raising=False)
    sid = start(r)["voice_session_id"]
    result = call(r, sid, words="Check with CoS.").get_json()
    assert result["outcome"] == "not_done" and result["error"] == "busy" and result["spoken"] == getattr(direct, "STILL_BUSY", None)
    assert r.turns == [] and calls                               # never sent; refused before anything ran each time

# ── the owner's named voice and delivery (specs/partner-voices-2026-12-30.md) ─────────────────────────────────────────

CARD = {"openai": "marin", "xai": "leo"}


def _with_settings(monkeypatch, tmp_path):
    from core.partner_settings import PartnerSettings
    r = build(monkeypatch, tmp_path, dict(ON))
    monkeypatch.setattr("core.realtime_voice.bootstrap.xai_voice.mint_ephemeral_credential", lambda **kw: r.mints.append(kw) or {
        "provider": "xai", "ephemeral_token": "xai_synthetic", "expires_after_seconds": 300, "model": "m", "session_config": {}})
    store = PartnerSettings(tmp_path / "settings", "mc")
    monkeypatch.setattr(api, "_partner_settings", lambda services=None: store)
    return r, store


def _begin(r, provider, **body):
    return r.client.post(BASE + "/bootstrap", headers=r.headers, json={"persona": "master_craftsman", "provider": provider,
                                                                  "conversation_id": CID, **body})


@pytest.mark.parametrize("provider,name,other", [("openai", "sage", "xai"), ("xai", "eve", "openai")])
def test_the_call_the_identity_and_the_answer_use_the_owners_choice(monkeypatch, tmp_path, provider, name, other):
    r, store = _with_settings(monkeypatch, tmp_path)
    store.set_voice_choice("robert", 0, name=(provider, name), delivery="accent-british")
    answer = _begin(r, provider, voice_revision=1)
    assert answer.status_code == 200, answer.get_json()
    assert r.mints[-1]["voice"] == name == answer.get_json()["voice"] and answer.get_json()["delivery"] == "accent-british"
    text = r.mints[-1]["instructions"]
    assert name in text.lower() and "use a British accent" in text and len(text.encode()) <= 24_000
    assert store.last_call("robert")["voice"] == name and store.last_call("robert")["delivery"] == "accent-british"
    assert _begin(r, other).status_code == 200 and r.mints[-1]["voice"] == CARD[other]      # a name never crosses providers


def test_a_page_with_an_older_voice_choice_is_refused_before_anything_is_minted(monkeypatch, tmp_path):
    r, store = _with_settings(monkeypatch, tmp_path)
    store.set_voice_choice("robert", 0, name=("openai", "sage"))
    stale = _begin(r, "openai", voice_revision=0)
    assert stale.status_code == 409 and stale.get_json()["error"] == "voice_changed" and r.mints == []
    assert _begin(r, "openai").status_code == 200                       # a page from before this change sends none


def test_unreadable_settings_leave_the_card_default_and_say_so(monkeypatch, tmp_path):
    r, store = _with_settings(monkeypatch, tmp_path)
    from core.partner_settings import PartnerSettings
    def broken(self, owner):
        raise OSError("disk")
    monkeypatch.setattr(PartnerSettings, "get", broken)
    monkeypatch.setattr(PartnerSettings, "keep_call", broken)
    answer = _begin(r, "openai", voice_revision=3)
    assert answer.status_code == 200 and r.mints[-1]["voice"] == CARD["openai"]
    assert "openai voice choice could not be read, using " + CARD["openai"] in answer.get_json()["voice_notices"]


def test_a_withdrawn_name_never_stops_a_call(monkeypatch, tmp_path):
    r, store = _with_settings(monkeypatch, tmp_path)
    store.set_voice_choice("robert", 0, name=("openai", "gone"), delivery="gone")
    answer = _begin(r, "openai", voice_revision=1)
    assert answer.status_code == 200 and r.mints[-1]["voice"] == CARD["openai"] and "voice_notices" not in answer.get_json()


def test_a_spoken_switch_uses_the_menus_own_store_and_asks_no_model(ready, monkeypatch, tmp_path):
    """Switch by asking, in voice: the owner's transcript item is his message (specs/partner-model-switch-and-fallback-2027-01-01.md)."""
    from core.model_routes import CATALOGUE_VAR
    from core.partner_settings import PartnerSettings
    r, chosen = ready, []
    template = Path(__file__).resolve().parents[3] / "scripts/operations/production_route_catalogue.json"
    monkeypatch.setenv(CATALOGUE_VAR, str(template))
    settings = PartnerSettings(tmp_path / "settings", "mc")
    monkeypatch.setattr(api, "_route_agent", lambda services: "mc")
    monkeypatch.setattr(api, "_partner_settings", lambda services: settings)
    monkeypatch.setattr(r.convs, "set_route", lambda *a: chosen.append(a[3]), raising=False)
    sid = start(r)["voice_session_id"]
    said = call(r, sid, words="Switch to Grok four point six.").get_json()
    assert said["ok"] is True and "Grok 4.6, paid per use" in said["spoken"] and chosen == ["api-xai-mid"] and r.turns == []
    call(r, sid, call_id="call-2", words="He said switch to Grok four point six and I was surprised")
    assert chosen == ["api-xai-mid"] and len(r.turns) == 1


def test_the_walk_switches_the_model_after_his_yes_through_the_menus_own_store(ready, monkeypatch, tmp_path):
    """Production's calls are the walk: the whole route, from his transcript to the stored choice (issue 1076)."""
    from core.model_routes import CATALOGUE_VAR
    from core.partner_settings import PartnerSettings
    from minimoi_portal.guild_ui.mc.voice_walk import open_session
    r, chosen = ready, []
    monkeypatch.setenv(CATALOGUE_VAR, str(Path(__file__).resolve().parents[3] / "scripts/operations/production_route_catalogue.json"))
    settings = PartnerSettings(tmp_path / "settings", "mc")
    monkeypatch.setattr(api, "_route_agent", lambda services=None: "mc")
    monkeypatch.setattr(api, "_partner_settings", lambda services=None: settings)
    monkeypatch.setattr(r.convs, "set_route", lambda *a: chosen.append((a[0], a[3])), raising=False)
    session, url = "5a" * 16, "/guild-next/api/v1/mc/voice/walk/utterance"
    open_session(session, "robert")
    from minimoi_portal.guild_ui import mc_voice
    monkeypatch.setattr(mc_voice, "check_write", lambda base: None)      # the view itself: this rig mounts the direct path only
    monkeypatch.setitem(r.app.extensions, None, r.config)

    def says(text, conversation=CID):
        with r.app.test_request_context(url, method="POST", headers=r.headers,
                                                       json={"session": session, "text": text, "hold": None, "conversation": conversation}):
            return mc_voice.walk_utterance().get_json()
    assert says("Switch to Grok four point six.")["say"].endswith("Shall I do that?") and chosen == []
    said = says("Yes.")
    assert said["speak"] is True and "Grok 4.6, paid per use" in said["say"] and chosen == [(CID, "api-xai-mid")]
    assert not says("Yes.").get("say") and len(chosen) == 1 and r.turns == []
    assert not says("Switch to Grok four point six.", conversation="").get("say")      # no conversation: nothing to switch
