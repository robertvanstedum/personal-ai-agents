"""A recreate of Master Craftsman's container must not wait for OpenClaw's gateway owner lease to expire.

Cause (11 Dec 2026, reproduced with the pinned OpenClaw 2026.9.6): the lease is a row in the gateway's state database
(renewed every 30 s, 300 s expiry) that only the gateway's own shutdown deletes. The container ran start.sh with no signal
handling under `tini -g`: `docker stop` sent TERM to the group, the shell died at once, tini (PID 1) exited with it, and the
gateway was killed before it released the lease. The new container has a new host name, so OpenClaw could not tell the owner
was dead and the start failed on "Another Gateway owner lease is still active" for ~5 minutes.

The behaviour of start.sh on a stop is tested in tests/staging/test_beta_dev_update.py (a fake gateway). This file pins the
container's side: the init that delivers the signal, the grace the gateway gets, and the fixed host name that lets OpenClaw
take a lease over after a hard kill.
"""
from pathlib import Path

import pytest

yaml = pytest.importorskip("yaml")
ROOT = Path(__file__).resolve().parent.parent
COMPOSE = ["docker-compose.mc.prod.yml", "docker-compose.mc-agent.dev.yml"]


@pytest.mark.parametrize("name", COMPOSE)
def test_the_gateway_container_has_a_fixed_host_name_and_time_to_shut_down(name):
    svc = yaml.safe_load((ROOT / name).read_text())["services"]["mc-agent"]
    assert svc["hostname"] == "mc-agent"                      # a recreate is then "the same host": a dead owner's lease is taken over
    grace = svc["stop_grace_period"]
    assert grace.endswith("s") and int(grace[:-1]) >= 120     # the idle shutdown takes ~0.2 s; a drain of in-flight work takes longer


def test_the_image_runs_start_sh_under_tini_with_group_signals():
    text = (ROOT / "docker/mc-agent-container/Dockerfile").read_text()
    assert 'ENTRYPOINT ["tini", "-g", "--", "/opt/minimoi/mc-agent/start.sh"]' in text


def test_start_sh_holds_a_stop_until_the_gateway_has_shut_down():
    text = (ROOT / "docker/mc-agent-container/start.sh").read_text()
    loop = text[text.index("START_ATTEMPTS="):]
    assert "trap 'stopping=1' TERM INT" in loop
    assert "gateway --port 18789 &" in loop                   # in the background, so the shell can wait for it under a trap
    assert "exec " not in loop
