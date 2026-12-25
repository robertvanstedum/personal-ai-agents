"""Exercise the actual Vault renderers, including adjacent hits and narrowing rights."""
import pytest

from core.mc_tools.vault_search import shape
from core.memory_ask.context import build
from core.memory_ask.consumer import Retrieved
from domains.cos.vault_context import _answer


def responses(packet):
    cos = _answer(Retrieved(status="ok", code="", built=build(packet)))
    return shape(packet)[0], cos["message"]


@pytest.mark.parametrize("flag", ["private", "off_record", "revoked"])
@pytest.mark.parametrize("group", ["keyword", "meaning", "adjacent"])
def test_readmit_each_turn(monkeypatch, flag, group):
    for k, v in dict(MINIMOI_CARD_READS="1", MINIMOI_ENV="staging", MINIMOI_ROLE="standby",
                     MINIMOI_MC_TOOLS_ENV="dev", BASE_URL="https://dev.minimoi.ai",
                     MINIMOI_COS_FLOW="1", COS_STORE_ENVIRONMENT="dev").items():
        monkeypatch.setenv(k, v)
    hit = dict(file="handoffs/current.md", lines=[5, 7], passage="handoff: K-9 = synthetic-brief",
               speaker="human", provenance="synthetic", tier="curated")
    packet = dict(keyword=[], meaning=[], adjacent={})
    packet[group] = hit if group == "adjacent" else [hit]
    for message in responses(packet):
        assert "pickup unknown" in message
    hit[flag] = True
    for message in responses(packet):
        assert "synthetic-brief" not in message and "pickup unknown" not in message
    hit[flag] = False
    monkeypatch.setenv("MINIMOI_ENV", "production")
    for message in responses(packet):
        assert "pickup unknown" not in message
