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
