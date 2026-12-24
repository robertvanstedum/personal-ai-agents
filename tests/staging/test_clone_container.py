"""The swap step of a hand promotion builds its command from the old container without calling Docker."""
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
