"""The recipient selection must use the previous owner question, never the model's text."""
from types import SimpleNamespace
import pytest
from minimoi_portal.guild_ui import mc_tools_wiring as wiring, work_threads, saved_handoff

QUESTION = "Can you remind me why we deffered Kafka?"
OFFER = ("Do you want me to ask Codex or Claude Code to check the planning files for Kafka? "
         "Say which one. (Das ist ein guter Ansatz: erst nachsehen, dann raten.)")
DIRECTIVE = "Yes, ask Codex, it might have some better context"


@pytest.fixture
def choice(monkeypatch, tmp_path):
    monkeypatch.setattr(work_threads, 'enabled', lambda: True)
    for key, value in dict(MINIMOI_HANDOFF_13='1', MINIMOI_CARD_READS='1', MINIMOI_ENV='staging',
                           MINIMOI_ROLE='standby', MINIMOI_MC_TOOLS_ENV='dev', BASE_URL='https://dev.minimoi.ai').items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv('MINIMOI_MC_TOOLS_PRINCIPAL', 'robert')
    rows = [dict(who='robert', author_kind='owner', text=QUESTION, record_mode='on_record'),
            dict(who='master_craftsman', author_kind='agent', text=OFFER, record_mode='on_record')]
    def read(cid, turn, after):
        assert (cid,turn,after) == ('chat','select',0)
        return rows
    adapter = wiring.AgentAsker(SimpleNamespace(root=str(tmp_path),scrub=lambda s:s),read)
    return rows, lambda words, to: adapter.admit('chat','select',words,to)


def test_exact_question(choice):
    rows, admit = choice
    assert admit(DIRECTIVE, ['codex']) == (QUESTION, None)
    rows[0]['text'] = "Why was PostgreSQL selected?"
    rows[1]['text'] = "Would you like me to ask Codex or Claude Code about PostgreSQL?"
    assert admit("Please ask Claude Code.", ['claude-code']) == (rows[0]['text'], None)
    for to in (['claude-code'], ['codex','claude-code'], ['grok']):
        assert admit(DIRECTIVE,to)[0] is None


@pytest.mark.parametrize('change', [
    {'who':'other'}, {'author_kind':'agent'}, {'record_mode':'private'}, {'context':{'page':'voice'}},
    {'text':'What is in the attached file?'}, {'text':'Why? Which option?'},
    {'text':'Could you deploy it?'}, {'text':'What did we decide? Keep this here.'},
    {'text':'What did the review of PR 955 versus github.com/other/repo/pull/42 show?'},
    {'text':'What did the review of PR 955 show?'}, {'text':'What was pasted earlier?'},
    {'text':'Why did the handover fail?'}, {'text':'Why was PR #955 held?'}, {'text':'Why is this confidential?'}])
def test_no_unsafe_history(choice,change):
    rows,admit = choice
    rows[1]['text']='Shall I ask Codex that question?'
    rows[0].update(change)
    assert admit(DIRECTIVE,['codex'])[0] is None


def test_offer_required(choice):
    rows,admit = choice
    for text in ('Do you want me to ask Claude Code?', 'Should I proceed?', 'I asked Codex.',
                 'Should I ask Codex about billing instead?', 'Shall I ask Codex about billing?'):
        rows[1]['text']=text
        assert admit(DIRECTIVE,['codex'])[0] is None
    rows[1]['text']=OFFER
    rows.append(dict(who='robert',author_kind='owner',text='Never mind',record_mode='on_record'))
    assert admit(DIRECTIVE,['codex'])[0] is None


def test_threads_keep_decision_lookup(monkeypatch):
    monkeypatch.setattr(work_threads,'find',lambda *args: None)
    guide=work_threads.guide('chat')
    assert saved_handoff.DECISION_GUIDE in guide and 'minimoi_planning_read' in guide
    assert 'Keep each decision tied to its project' in guide
    assert 'Never treat an incomplete search' in guide
    assert 'decision_excerpt' in guide and 'Approve & Send' not in guide


def test_new_project_is_not_a_request_to_forward_the_old_question(choice):
    rows, admit = choice
    rows.extend([
        dict(who='robert', author_kind='owner', record_mode='on_record',
             text='The other prototype uses the broker. I forgot the language.'),
        dict(who='master_craftsman', author_kind='agent', record_mode='on_record', text=OFFER)])
    assert admit(DIRECTIVE, ['codex'])[0] is None

def test_conversational_choice(choice):
    _, admit = choice
    assert admit("sure, let’s ask Codex", ["codex"]) == (QUESTION, None)
    assert admit("sure, let’s ask MC", ["codex"])[0] is None


@pytest.mark.parametrize("failure", ["invalid", "depth"])
def test_bad_continuation_isolated_during_dispatch_and_stop(tmp_path, monkeypatch, failure):
    wt = work_threads
    asks = [dict(work="bad", no=1, target="codex", source_key="bad"),
            dict(work="same-agent", no=3, target="codex", source_key="other2"),
            dict(work="other", no=2, target="claude-code", source_key="other")]
    messages = [dict(a, kind="ask") for a in asks]
    stopped, sent = [], []
    store = SimpleNamespace(pending=lambda lead: asks, find=lambda *args: "bad",
                            stop=lambda *args: stopped.append(args[0]), outcome=lambda *args: {})
    svc = SimpleNamespace(root=str(tmp_path), listening=lambda who: True)
    monkeypatch.setattr(wt, "client", lambda: store)
    monkeypatch.setattr(wt, "_all", lambda *args: (dict(id="bad", state="stopped"), messages[:1]))
    monkeypatch.setattr(wt.release, "refusal", lambda who: None)
    monkeypatch.setattr(wt, "_hand_over", lambda root, store, a, waiting: sent.append(a["work"]) or "sent")
    monkeypatch.setattr(wt, "request_id", lambda work, no, to: work)
    from minimoi_portal.guild_ui import handoff_continuity
    monkeypatch.setattr(handoff_continuity, "reply_id", lambda rid, event, who: rid + "-child")

    def load(root, rid, *, strict):
        assert strict
        if rid in ("other", "same-agent"):
            return None
        cid = "wrong" if failure == "invalid" and rid != "bad" else "bad"
        return {"request": {"from": wt.LEAD, "to": "codex", "origin": "owner_message_via_mc",
                            "conversation_id": cid, "attachment": {"name": "thread-T-12345678-to-3.txt"}},
                "events": [{"kind": "needs_you", "actor": "codex", "event_id": "e"}]}

    monkeypatch.setattr(wt.ar, "load", load)
    with pytest.raises(ValueError):
        wt._current(svc.root, "bad")
    assert wt.dispatch(svc.root, svc) == ["sent"] and sent == ["other"]
    assert wt.presence(svc, asks)
    result = wt.stop(svc, "bad", "test-stop")
    assert stopped == ["bad"] and result["state"] == "stopped"
    assert result["unknown"] == ["Codex"] and not result["held"] and not result["running"]
    assert "cannot verify" in wt._held(svc, {"id": "bad"}, messages[:1])[0]["state"]


@pytest.mark.parametrize("broken", ["request.json", "events.jsonl", "attachment"])
def test_unreadable_handoff_is_never_treated_as_unsent(tmp_path, broken):
    import json
    wt = work_threads
    root = str(tmp_path)
    rid = "r-" + "d" * 20
    assert wt._inspect_request(root, rid) == (rid, None)
    wt.ar.create_request(root, request_id=rid, frm="mc", to="codex", action="Review",
                         conversation_id="c-0123456789ab", origin="owner_message_via_mc",
                         attachment={"name": "thread-T-12345678-to-3.txt", "text": "Test"})
    assert wt._inspect_request(root, rid)[1]["stage"] == "queued"
    folder = tmp_path / "requests" / rid
    if broken == "attachment":
        p = folder / "request.json"
        p.write_text(json.dumps(dict(json.loads(p.read_text()), attachment="unexpected")))
    else:
        (folder / broken).write_text("{")
    assert wt._inspect_request(root, rid) is None


def test_missing_child_events_does_not_complete_parent_or_break_sync(tmp_path):
    from minimoi_portal.guild_ui.agent_ask import _outstanding
    from minimoi_portal.guild_ui.handoff_continuity import reply_id
    wt = work_threads
    root = str(tmp_path)
    rid = "r-" + "e" * 20
    kwargs = dict(frm="mc", to="codex", action="Review", conversation_id="c-0123456789ab",
                  origin="owner_message_via_mc", attachment={"name": "thread-T-12345678-to-3.txt", "text": "Test"})
    wt.ar.create_request(root, request_id=rid, **kwargs)
    wt.ar.needs_you(root, rid, "codex", "Which version?")
    parent = wt.ar.load(root, rid)
    child = reply_id(rid, parent["needs_you"]["event_id"], "codex")
    wt.ar.create_request(root, request_id=child, **kwargs)
    wt.ar.result(root, child, "codex", "Done")
    docs = [parent, wt.ar.load(root, child)]
    assert _outstanding(root, docs) == 0
    (tmp_path / "requests" / child / "events.jsonl").unlink()
    assert _outstanding(root, docs) == 1
    parent["request"]["attachment"] = "bad"
    assert _outstanding(root, docs) == 1
    assert wt.chat_held(parent["request"]) and wt.held_back(parent)
