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
    assert got["extra_networks"] == ["minimoi-mc-portal", "minimoi-staging-records", "minimoi-staging-partnership"]


def test_portal_never_joins_mc_internal():
    inspect = _inspect({
        "minimoi-staging_default": {"Aliases": ["portal"]},
        "minimoi-mc-portal": {"Aliases": []},
        "minimoi-mc-internal": {"Aliases": []},
    })
    extra = extra_networks("minimoi-portal", inspect)
    assert extra == ["minimoi-mc-portal", "minimoi-staging-records", "minimoi-staging-partnership"]
    assert "minimoi-mc-internal" not in extra
    assert "portal" in aliases("minimoi-portal", inspect)


def test_portal_keeps_records_net_when_inspect_already_has_it():
    inspect = _inspect({
        "minimoi-staging_default": {"Aliases": ["portal"]},
        "minimoi-mc-portal": {"Aliases": []},
        "minimoi-staging-records": {"Aliases": ["minimoi-portal"]},
    })
    extra = extra_networks("minimoi-portal", inspect)
    assert extra.count("minimoi-staging-records") == 1
    assert "minimoi-mc-portal" in extra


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


def test_portal_gets_its_short_name_on_the_relay_network_only():
    inspect = _inspect({"minimoi-staging_default": {"Aliases": ["portal"]}}, mode="minimoi-staging_default")
    got = policy("minimoi-portal", inspect)
    assert got["network_aliases"] == {"minimoi-mc-portal": ["portal"]}       # where the Guildhall MC worker looks it up
    assert policy("minimoi-mc-agent", _inspect({"minimoi-mc-internal": {"Aliases": []}},
                                               mode="minimoi-mc-internal"))["network_aliases"] == {}
