from types import SimpleNamespace as NS

import pytest
from flask import Flask, g
from core.mc_tools import card_reads, binding, service
from minimoi_portal.guild_ui import api, mc_tools_wiring
from test_send_cards_e2e_fixes import run

MESSAGE = ("There was a deployment to staging today with a new agent communication framework.  "
           "1 - can you confirm if it was deployed; 2 - are there specs that came with it and if so, "
           "can you give me a summary of the new components 3 - can you send codex a message now too "
           "and ask Codex to confirm the deployment as well and give us a summary from it's point of view.")


@pytest.fixture
def staged(monkeypatch):
    monkeypatch.setattr(card_reads, "_claims", set())
    for k,v in dict(MINIMOI_CARD_READS="1", MINIMOI_ENV="staging", MINIMOI_ROLE="standby",
                    MINIMOI_MC_TOOLS_ENV="dev", BASE_URL="https://dev.minimoi.ai").items():
        monkeypatch.setenv(k,v)
    return NS(claim=NS(ledger_id=1651,generation=1))


def test_three_part_request(staged,run,monkeypatch):
    say,store,sent=run
    draft=say(MESSAGE)
    outcome=api.PlatformOutcome(None,"note",draft,"Guild")
    assert outcome._cards() and sent==[]
    key=card_reads.restrict(staged,dict(author_kind="owner",text=MESSAGE),outcome)
    assert key==(1651,1)
    who=staged.claim
    assert card_reads.allowed(who,"minimoi_live_status")
    assert card_reads.allowed(who,"minimoi_open_card")
    assert not card_reads.allowed(who,"minimoi_morning_refresh")
    assert not card_reads.allowed(who,"minimoi_issue_create")
    assert card_reads.allowed(NS(ledger_id=1652,generation=1),"minimoi_issue_create")
    monkeypatch.setattr(binding,"resolve",lambda *a,**kw:who)
    svc=NS(principal="robert",environment="dev",allowed_agents=())
    caller=NS(session_key="x",agent_id="mc-chat",run_id="1",tool_call_id="2",instance_id="3",
              tool="minimoi_issue_create")
    with pytest.raises(binding.NotBound) as exc:
        service.ToolService._bind(svc,None,caller)
    assert str(exc.value)=="tool_read_only"
    assert not sent
    code=outcome._cards()[0]
    result=say("yes "+code)
    assert len(sent)==1 and result["operation"]["state"]=="sent"
    say("yes "+code)
    assert len(sent)==1


def test_exclusions(staged,monkeypatch):
    op=dict(type="send_card",state="proposed",cards=["S-ABCD"])
    out=NS(result={"operation":op})
    note=dict(author_kind="owner")
    for n in [dict(note,page="voice"),dict(note,context={"page":"voice"}),dict(author_kind="agent")]:
        assert card_reads.restrict(staged,n,out) is None
    for state in ["sent","edited","cancelled","refused","held","unknown"]:
        assert card_reads.restrict(staged,note,NS(result={"operation":dict(op,state=state)})) is None
    assert not card_reads.restrict(None,note,out)
    monkeypatch.setenv("MINIMOI_ENV","production")
    assert not card_reads.restrict(staged,note,out)
    monkeypatch.setenv("MINIMOI_ENV","staging")
    monkeypatch.setattr(card_reads,"_CAP",0)
    assert not card_reads.restrict(staged,note,out)


def test_binding_restricted_to_registered_claim(staged,monkeypatch):
    import minimoi_portal.guild_ui as guild
    monkeypatch.setattr(guild,"feature_environ",lambda:{})
    monkeypatch.setattr(mc_tools_wiring,"binder",lambda *a,**kw:"bound")
    monkeypatch.setattr(guild.conversations,"session_conversation_id",lambda *a:"c")
    with Flask(__name__).test_request_context("/"):
        g.mc_platform_outcome=object()
        def get():
            return api._tool_binder(None,staged,dict(id="c"),"robert","n")
        assert get() is mc_tools_wiring.NO_BINDING
        g.mc_card_reads=(1651,1)
        assert get()=="bound"
        staged.claim.generation=2
        assert get() is mc_tools_wiring.NO_BINDING
