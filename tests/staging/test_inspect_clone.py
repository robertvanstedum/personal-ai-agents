from scripts.staging.inspect_clone import aliases, extra_networks, policy, require_mc_internal


def _inspect(networks, mode=None):
    host = {}
    if mode is not None:
        host["NetworkMode"] = mode
    return {"HostConfig": host, "NetworkSettings": {"Networks": networks}}


def test_portal_keeps_aliases_and_relay_net_when_inspect_lost_them():
    inspect = _inspect({
        "minimoi-staging_default": {"Aliases": ["35bbb3ce9dbd", "9526606deb37"]},
    }, mode="minimoi-staging_default")
    got = policy("minimoi-portal", inspect)
    assert got["primary"] == "minimoi-staging_default"
    assert got["aliases"] == ["portal", "minimoi-portal"]
    assert got["extra_networks"] == ["minimoi-mc-portal"]


def test_portal_never_joins_mc_internal():
    inspect = _inspect({
        "minimoi-staging_default": {"Aliases": ["portal"]},
        "minimoi-mc-portal": {"Aliases": []},
        "minimoi-mc-internal": {"Aliases": []},
    })
    assert extra_networks("minimoi-portal", inspect) == ["minimoi-mc-portal"]
    assert "minimoi-mc-internal" not in extra_networks("minimoi-portal", inspect)
    assert "portal" in aliases("minimoi-portal", inspect)


def test_mc_stays_on_internal_only():
    inspect = _inspect({
        "minimoi-mc-internal": {"Aliases": ["minimoi-mc-agent"]},
        "minimoi-staging_default": {"Aliases": []},
    }, mode="minimoi-mc-internal")
    got = policy("minimoi-mc-agent", inspect)
    assert got["primary"] == "minimoi-mc-internal"
    assert got["extra_networks"] == []
    require_mc_internal(inspect)


def test_mc_wrong_network_is_refused():
    inspect = _inspect({"minimoi-staging_default": {"Aliases": []}})
    try:
        require_mc_internal(inspect)
    except RuntimeError as exc:
        assert "minimoi-mc-internal" in str(exc)
    else:
        raise AssertionError("expected RuntimeError")
