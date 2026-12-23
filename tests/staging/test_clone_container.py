"""The swap step of a hand promotion builds its command from the old container without calling Docker."""
from scripts.staging.clone_container import env_lines, run_command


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
