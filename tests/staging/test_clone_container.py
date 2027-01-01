"""The swap step of a hand promotion builds its command from the old container without calling Docker."""
import json

import pytest

from scripts.staging import clone_container as cc
from scripts.staging.clone_container import env_lines, health_flags, run_command


def _portal():
    return {
        "Config": {"Env": ["MINIMOI_BUILD_COMMIT=old", "A=1"], "Cmd": ["serve"], "Hostname": "h", "User": "", "WorkingDir": "/app",
                   "Labels": {"com.docker.compose.service": "portal", "other": "x"}},
        "HostConfig": {"NetworkMode": "minimoi-staging_default", "RestartPolicy": {"Name": "unless-stopped"},
                       "PortBindings": {"5001/tcp": [{"HostIp": "127.0.0.1", "HostPort": "5001"}]}},
        "NetworkSettings": {"Networks": {"minimoi-staging_default": {"Aliases": ["portal"]}}},
        "Mounts": [{"Type": "bind", "Source": "/opt/x", "Destination": "/x", "RW": False}],
    }


def test_the_new_container_keeps_ports_mounts_and_gets_the_required_networks():
    cmd, connects = run_command("minimoi-portal", _portal(), "sha256:new", "/tmp/e.env")
    assert cmd[:8] == ["docker", "run", "-d", "--name", "minimoi-portal", "--network", "minimoi-staging_default", "--env-file"]
    assert ["-p", "127.0.0.1:5001:5001/tcp"] == cmd[cmd.index("-p"):cmd.index("-p") + 2]
    assert "/opt/x:/x:ro" in cmd and "com.docker.compose.service=portal" in cmd and "other=x" not in cmd
    assert cmd[-2:] == ["sha256:new", "serve"]
    nets = [c[-2] for c in connects]
    assert nets == ["minimoi-mc-portal", "minimoi-staging-records", "minimoi-staging-partnership"]
    assert ["docker", "network", "connect", "--alias", "portal", "minimoi-mc-portal", "minimoi-portal"] in connects
    assert not any("minimoi-mc-internal" in c for c in connects)


def test_a_named_setting_replaces_the_old_containers_value():
    lines = env_lines(_portal(), {"MINIMOI_BUILD_COMMIT": "new", "B": "2"})
    assert lines == ["A=1", "MINIMOI_BUILD_COMMIT=new", "B=2"]


def test_a_health_check_set_outside_the_image_is_carried_over():
    check = {"Test": ["CMD", "python", "-c", "import x"], "Interval": 30_000_000_000, "Timeout": 5_000_000_000, "Retries": 3}
    assert health_flags(check) == ["--health-cmd", "python -c 'import x'", "--health-interval", "30000ms",
                                   "--health-timeout", "5000ms", "--health-retries", "3"]
    assert health_flags({"Test": ["CMD-SHELL", "curl -f localhost"]}) == ["--health-cmd", "curl -f localhost"]
    assert health_flags({}) == [] and health_flags({"Test": ["NONE"]}) == []
    portal = _portal()
    portal["Config"]["Healthcheck"] = {"Test": ["CMD-SHELL", "true"]}
    cmd, _ = run_command("minimoi-portal", portal, "sha256:new", "/tmp/e.env")
    assert cmd[cmd.index("--health-cmd") + 1] == "true"


def test_a_service_keeps_the_names_it_is_called_by_on_every_network():
    """Staging, 24 December 2026: the task service lost its short name on its second network in a swap."""
    tasks = {"Config": {"Env": [], "Cmd": ["python"], "Labels": {}},
             "HostConfig": {"NetworkMode": "minimoi-staging-partnership"},
             "NetworkSettings": {"Networks": {
                 "minimoi-staging-partnership": {"Aliases": ["minimoi-partnership-tasks", "partnership-tasks", "9da53858303a"]},
                 "writer-private": {"Aliases": ["minimoi-partnership-tasks", "partnership-tasks", "9da53858303a"]}}},
             "Mounts": []}
    _, connects = run_command("minimoi-partnership-tasks", tasks, "sha256:new", "/tmp/e.env")
    assert connects == [["docker", "network", "connect", "--alias", "partnership-tasks", "writer-private", "minimoi-partnership-tasks"]]


def _pairs(cmd, flag):
    return [cmd[i + 1] for i, x in enumerate(cmd) if x == flag]


def test_hardening_and_limits_are_carried_over():
    """Staging, 24 December 2026: MC's agent and the task service ran without what their compose files set."""
    old = _portal()
    old["HostConfig"].update(
        CapDrop=["ALL"], CapAdd=["NET_BIND_SERVICE"], SecurityOpt=["no-new-privileges:true"], ReadonlyRootfs=True, Memory=2147483648,
        MemorySwap=4294967296, PidsLimit=128, OomScoreAdj=1000, Init=True, Tmpfs={"/tmp": "size=16m,mode=1777", "/run": ""},
        Ulimits=[{"Name": "nofile", "Soft": 1024, "Hard": 2048}], GroupAdd=["999"], ExtraHosts=["host:10.0.0.1"])
    old["Config"].update(User="1000:1000", StopTimeout=120)
    old["Mounts"].append({"Type": "tmpfs", "Destination": "/tmp"})
    cmd, _ = run_command("minimoi-portal", old, "sha256:new", "/tmp/e.env")
    for flag, want in (("--cap-drop", ["ALL"]), ("--cap-add", ["NET_BIND_SERVICE"]), ("--security-opt", ["no-new-privileges:true"]),
                       ("--memory", ["2147483648"]), ("--memory-swap", ["4294967296"]), ("--pids-limit", ["128"]),
                       ("--oom-score-adj", ["1000"]), ("--tmpfs", ["/tmp:size=16m,mode=1777", "/run"]),
                       ("--ulimit", ["nofile=1024:2048"]), ("--group-add", ["999"]), ("--add-host", ["host:10.0.0.1"]),
                       ("--user", ["1000:1000"]), ("--stop-timeout", ["120"])):
        assert _pairs(cmd, flag) == want, flag
    image = cmd.index("sha256:new")
    assert cmd.index("--read-only") < image and cmd.index("--init") < image and cmd[image:] == ["sha256:new", "serve"]


def test_a_container_without_limits_gets_none():
    plain, _ = run_command("minimoi-portal", _portal(), "sha256:new", "/tmp/e.env")
    empty = _portal()
    empty["HostConfig"].update(CapDrop=None, SecurityOpt=None, Memory=0, MemorySwap=0, PidsLimit=None, Ulimits=[], ReadonlyRootfs=False)
    assert run_command("minimoi-portal", empty, "sha256:new", "/tmp/e.env")[0] == plain
    assert not {"--cap-drop", "--security-opt", "--memory", "--read-only", "--pids-limit"} & set(plain)


def test_lost_hardening_can_be_set_on_a_swap():
    harden = cc.parse_hardening(["--cap-drop", "ALL", "--security-opt", "no-new-privileges:true", "--memory", "2048m",
                                 "--pids-limit", "128", "--read-only", "--tmpfs", "/tmp:size=16m,mode=1777"])
    old = _portal()
    old["HostConfig"].update(SecurityOpt=["no-new-privileges:true"], Memory=1, MemorySwap=2)
    cmd, _ = run_command("minimoi-portal", old, "sha256:new", "/tmp/e.env", harden)
    assert _pairs(cmd, "--cap-drop") == ["ALL"] and _pairs(cmd, "--security-opt") == ["no-new-privileges:true"]
    assert _pairs(cmd, "--memory") == [str(2048 * 1024 ** 2)] and "--memory-swap" not in cmd
    assert _pairs(cmd, "--pids-limit") == ["128"] and "--read-only" in cmd and _pairs(cmd, "--tmpfs") == ["/tmp:size=16m,mode=1777"]


@pytest.mark.parametrize("bad", [
    ["--cap-add", "SYS_ADMIN"], ["--privileged"], ["--cap-drop"], ["--cap-drop", "all; rm"], ["--security-opt", "seccomp=unconfined"],
    ["--security-opt", "no-new-privileges:false"], ["--memory", "2048"], ["--memory", "2048mb"], ["--pids-limit", "-1"],
    ["--tmpfs", "tmp"], ["--tmpfs", "/tmp/../etc"]])
def test_a_wrong_or_loosening_option_is_refused_before_docker_is_called(bad, monkeypatch, capsys):
    def no_docker(*a, **k):
        raise AssertionError("docker was called")
    for call in ("check_output", "check_call", "call"):
        monkeypatch.setattr(cc.subprocess, call, no_docker)
    assert cc.main(["minimoi-guildhall-mc", "image", "healthcheck", "--set", "A=1", *bad]) == 2
    assert "nothing was changed" in capsys.readouterr().out


def test_main_passes_switches_and_hardening_on(monkeypatch):
    got = []
    monkeypatch.setattr(cc, "clone", lambda *a: got.append(a))
    assert cc.main(["n", "i", "running", "--cap-drop", "ALL", "--set", "A=1", "--memory", "2g"]) == 0
    assert got == [("n", "i", "running", {"A": "1"}, {"CapDrop": ["ALL"], "Memory": 2 * 1024 ** 3})]


def test_a_profile_that_cannot_be_copied_stops_the_swap_before_the_old_container_is_touched(monkeypatch):
    old = _portal()
    old["HostConfig"]["SecurityOpt"] = ['seccomp={"defaultAction":"SCMP_ACT_ERRNO"}']
    monkeypatch.setattr(cc.subprocess, "check_output", lambda cmd, **k: "sha256:x" if cmd[1] == "image" else json.dumps([old]))
    monkeypatch.setattr(cc.subprocess, "check_call", lambda *a, **k: pytest.fail("the old container was touched"))
    assert cc.main(["minimoi-portal", "image", "running"]) == 2


def test_what_is_not_copied_is_named():
    old = _portal()
    assert cc.not_carried(old) == []
    old["HostConfig"].update(Privileged=True, NanoCpus=500000000)
    old["Config"]["Entrypoint"] = ["tini"]
    assert cc.not_carried(old) == ["Privileged", "NanoCpus"]


def _waits(monkeypatch, check, healthy_at):
    """Whether ``healthy`` waits long enough for a check that turns healthy ``healthy_at`` seconds after the start."""
    clock = [0]
    monkeypatch.setattr(cc.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    monkeypatch.setattr(cc.subprocess, "check_output", lambda *a, **k: json.dumps([{
        "State": {"Health": {"Status": "healthy" if clock[0] >= healthy_at else "starting"}}, "Config": {"Healthcheck": check}}]))
    return cc.healthy("healthcheck", name="n"), clock[0]


def test_the_wait_covers_the_first_two_health_checks(monkeypatch):
    """Staging, 24 December 2026: MC's first check ran 180 s after the start and the swap gave up after 160 s."""
    second = 1_000_000_000
    assert _waits(monkeypatch, {"Interval": 180 * second}, 182) == (True, 182)
    ok, waited = _waits(monkeypatch, {"Interval": 180 * second, "StartPeriod": 30 * second}, 10_000)
    assert not ok and 450 <= waited <= 460                              # two checks and a minute, then it gives up
    assert _waits(monkeypatch, {"Interval": 180 * second, "StartPeriod": 15 * second, "Timeout": 10 * second}, 365)[0]    # CoS's agent
    assert _waits(monkeypatch, {}, 10_000)[1] == 162                    # never shorter than before


def test_a_read_only_mount_can_be_added_and_nothing_wider():
    from scripts.staging.clone_container import Refused, read_only_mounts
    import pytest
    portal = _portal()
    extra = read_only_mounts(["/host/copy:/app/runtime/working-files"], portal, exists=lambda p: True)
    assert extra == ["-v", "/host/copy:/app/runtime/working-files:ro"]
    cmd, _ = run_command("minimoi-portal", portal, "sha256:new", "/tmp/e.env", None, extra)
    assert "/host/copy:/app/runtime/working-files:ro" in cmd
    taken = (portal.get("Mounts") or [{"Destination": "/x"}])[0]["Destination"]
    portal.setdefault("Mounts", []).append({"Destination": "/x", "Type": "bind", "Source": "/s"})
    for bad in ("/host/copy:" + taken, "relative:/a", "/a:relative", "/a:/b:rw", "/a/../b:/c", "/a"):
        with pytest.raises(Refused):
            read_only_mounts([bad], portal, exists=lambda p: True)
    with pytest.raises(Refused):
        read_only_mounts(["/missing:/a"], portal, exists=lambda p: False)


def test_a_folder_of_its_own_can_be_added_only_when_no_other_container_reaches_it():
    """specs/action-log.md: the Action Log's folder is the task service's alone."""
    import os
    import stat
    from scripts.staging.clone_container import Refused, own_mounts
    folder = lambda p: os.stat_result((stat.S_IFDIR | 0o700, 0, 0, 1, 0, 0, 0, 0, 0, 0))
    tasks = {"Name": "/tasks", "Mounts": [{"Type": "bind", "Source": "/opt/st/data", "Destination": "/data"}]}
    other = lambda src: {"Name": "/portal", "Mounts": [{"Type": "bind", "Source": src, "Destination": "/y"}]}
    prev = {"Name": "/tasks-prev", "Mounts": [{"Type": "bind", "Source": "/opt/st/log", "Destination": "/action-log"}]}
    ok = own_mounts(["/opt/st/log:/action-log"], "tasks", tasks, [tasks, prev, other("/opt/st/data"), other("/opt/st/logs")], stat=folder)
    assert ok == ["-v", "/opt/st/log:/action-log:rw"]
    for reach in ("/opt/st/log", "/opt/st", "/opt", "/opt/st/log/actions"):                # the same, above, inside
        with pytest.raises(Refused, match="reachable from portal"):
            own_mounts(["/opt/st/log:/action-log"], "tasks", tasks, [other(reach)], stat=folder)
    for bad in ("/opt/st/log:/data", "rel:/a", "/opt/st/log:rel", "/opt/st/../log:/a", "/log:/a", "/opt/st/log/:/a"):
        with pytest.raises(Refused):
            own_mounts([bad], "tasks", tasks, [], stat=folder)
    for mode, uid in ((stat.S_IFDIR | 0o750, 0), (stat.S_IFDIR | 0o700, 1000), (stat.S_IFLNK | 0o700, 0), (stat.S_IFREG | 0o600, 0)):
        with pytest.raises(Refused, match="owned by root"):
            own_mounts(["/opt/st/log:/a"], "tasks", tasks, [], stat=lambda p: os.stat_result((mode, 0, 0, 1, uid, 0, 0, 0, 0, 0)))

    def missing(p):
        raise FileNotFoundError(p)
    with pytest.raises(Refused, match="does not exist"):
        own_mounts(["/opt/st/log:/a"], "tasks", tasks, [], stat=missing)


def test_main_passes_a_folder_of_its_own_on(monkeypatch):
    got = []
    monkeypatch.setattr(cc, "clone", lambda *a: got.append(a))
    assert cc.main(["n", "i", "healthcheck", "--mount-own", "/opt/st/log:/action-log", "--set", "A=1"]) == 0
    assert got == [("n", "i", "healthcheck", {"A": "1"}, {}, [], ["/opt/st/log:/action-log"])]


def test_a_start_command_set_on_the_container_is_carried_and_the_images_own_is_not():
    """The relay's swap of 31 December 2026 started the agent: its start command is set by compose, not by its image."""
    from scripts.staging.clone_container import own_start
    relay = ["tini", "-g", "--", "node", "/opt/minimoi/mc-agent/relay_v2.mjs"]
    image = {"Config": {"Entrypoint": ["tini", "-g", "--", "/opt/minimoi/mc-agent/start.sh"]}}
    assert own_start({"Config": {"Entrypoint": relay}}, image) == relay
    assert own_start({"Config": {"Entrypoint": list(image["Config"]["Entrypoint"])}}, image) is None
    assert own_start({"Config": {"Entrypoint": None}}, {"Config": {}}) is None
    old = _portal()
    old["Config"]["Cmd"] = ["--port", "1"]
    cmd, _ = run_command("minimoi-portal", old, "sha256:new", "/tmp/e.env", None, None, relay)
    at = cmd.index("sha256:new")
    assert cmd[at - 2:at] == ["--entrypoint", "tini"] and cmd[at + 1:] == [*relay[1:], "--port", "1"]
