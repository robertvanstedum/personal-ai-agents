"""Staging's side of the meeting connectors (specs/mm13-path2.md section 15). No Docker: every call is a stand-in."""
from contextlib import nullcontext

import pytest

from scripts.staging import meeting_connectors_host as H


def container(**env):
    env = {"BASE_URL": "https://dev.minimoi.ai", "MINIMOI_ROLE": "standby", **env}
    return {"Image": "sha256:running", "Config": {"Env": [f"{k}={v}" for k, v in env.items()], "Cmd": ["python", "app.py", "--data-dir", "/data"]}}


class Host:
    def __init__(self, **env):
        self.env, self.ran, self.swaps, self.said = env, [], [], []

    def kw(self, **more):
        return {"look": lambda name: container(**self.env), "run": lambda *a: self.ran.append(a) or "", "say": self.said.append, **more}

    def door(self, on, apply=True, answer=None):
        H.door(on, apply, **self.kw(swap=lambda *a: self.swaps.append(a), answer=lambda: answer if answer is not None else 401 if on else 404,
                                    lock=nullcontext))


def test_the_door_is_switched_on_the_running_image_and_checked():
    host = Host()
    host.door(True)
    assert host.swaps == [("minimoi-portal", "sha256:running", H.HEALTH, {"MINIMOI_RECORDS_MACHINE_BRIDGE": "1"})]
    back = Host(MINIMOI_RECORDS_MACHINE_BRIDGE="1")
    back.door(False)
    assert back.swaps[0][3] == {"MINIMOI_RECORDS_MACHINE_BRIDGE": "0"}
    with pytest.raises(H.Refused, match="door-off"):
        Host().door(True, answer=404)


def test_nothing_is_swapped_without_apply_or_when_it_is_so_already():
    for host, on, apply in ((Host(), True, False), (Host(), False, True), (Host(MINIMOI_RECORDS_MACHINE_BRIDGE="1"), True, True)):
        host.door(on, apply)
        assert host.swaps == []


@pytest.mark.parametrize("env", [{"BASE_URL": "https://minimoi.ai"}, {"MINIMOI_ROLE": "production"}, {"MINIMOI_ROLE": "production", "BASE_URL": "https://minimoi.ai"}])
def test_a_host_that_is_not_staging_s_is_refused_for_every_command(env):
    host = Host(**env)
    for command in (lambda: host.door(True), lambda: host.door(False), lambda: H.records(".", True, **host.kw(swap=None)),
                    lambda: H.keys("codex", "a" * 64, "b" * 64, True, **host.kw())):
        with pytest.raises(H.Refused, match="not staging's"):
            command()
    assert host.ran == host.swaps == []


def test_a_portal_without_the_door_in_its_code_is_not_swapped():
    host = Host()

    def run(*args):
        raise H.Refused("docker exec: 1")
    with pytest.raises(H.Refused, match="promote"):
        H.door(True, True, **{**host.kw(swap=lambda *a: host.swaps.append(a), lock=nullcontext), "run": run})
    assert host.swaps == []


def test_keys_pass_as_hashes_only():
    host = Host()
    H.keys("codex", "a" * 64, "b" * 64, False, **host.kw())
    assert host.ran == []
    H.keys("codex", "a" * 64, "b" * 64, True, **host.kw())
    assert host.ran == [("exec", "minimoi-records", "python", "-m", "domains.records.manage", "install-agent-keys", "--data-dir", "/data",
                         "--agent", "codex", "--member-sha256", "a" * 64, "--worker-sha256", "b" * 64)]
    for bad in (("a" * 63, "b" * 64), ("a" * 64, "a" * 64), (None, "b" * 64)):
        with pytest.raises(H.Refused):
            H.keys("codex", *bad, True, **host.kw())
