"""
Prototype Lab secret separation (INIT-2026-0026, spec sections 10.3 and 8 G1,
rules R1 and R2, showing P8). All mocked: no AWS call, no credential.

The lab runs in the same AWS account as production, so separation rests on
core.get_secret: a lab instance never requests the production secret path,
and refuses to start unless it names itself.
"""
import pytest

from core import get_secret as gs
from core.get_secret import assert_lab_instance, get_secret


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for k in ("MINIMOI_ROLE", "MINIMOI_INSTALLATION_ID", "LAB_TEST_KEY"):
        monkeypatch.delenv(k, raising=False)


def _lab(monkeypatch, installation="prl-rvs-skeleton"):
    monkeypatch.setenv("MINIMOI_ROLE", "lab")
    monkeypatch.setenv("MINIMOI_INSTALLATION_ID", installation)


class _FakeSSM:
    def __init__(self, store):
        self.store, self.requested = store, []

    def get_parameter(self, Name, WithDecryption):
        self.requested.append(Name)
        if Name not in self.store:
            raise KeyError(Name)
        return {"Parameter": {"Value": self.store[Name]}}


def _patch_boto(monkeypatch, store):
    fake = _FakeSSM(store)
    import sys, types
    mod = types.SimpleNamespace(client=lambda *a, **k: fake)
    monkeypatch.setitem(sys.modules, "boto3", mod)
    return fake


@pytest.mark.parametrize("environment_scoped", [False, True])
def test_lab_never_requests_production_path(monkeypatch, environment_scoped):
    _lab(monkeypatch)
    monkeypatch.setattr(gs, "_from_keyring", lambda s, a: None)
    fake = _patch_boto(monkeypatch, {"/minimoi/production/lab_test_key": "PRODUCTION-VALUE"})
    with pytest.raises(RuntimeError, match="production path is not consulted"):
        get_secret("LAB_TEST_KEY", "svc", "acct", environment_scoped=environment_scoped)
    assert all("/minimoi/production/" not in n for n in fake.requested)
    assert fake.requested == ["/minimoi/lab/prl-rvs-skeleton/lab_test_key"]


def test_lab_resolves_from_its_own_namespace(monkeypatch):
    _lab(monkeypatch)
    monkeypatch.setattr(gs, "_from_keyring", lambda s, a: None)
    _patch_boto(monkeypatch, {"/minimoi/lab/prl-rvs-skeleton/lab_test_key": "lab-value",
                              "/minimoi/production/lab_test_key": "PRODUCTION-VALUE"})
    assert get_secret("LAB_TEST_KEY", "svc", "acct") == "lab-value"


def test_lab_namespace_is_per_installation(monkeypatch):
    _lab(monkeypatch, "other-lab")
    monkeypatch.setattr(gs, "_from_keyring", lambda s, a: None)
    _patch_boto(monkeypatch, {"/minimoi/lab/prl-rvs-skeleton/lab_test_key": "not-mine"})
    with pytest.raises(RuntimeError):
        get_secret("LAB_TEST_KEY", "svc", "acct")


def test_lab_with_unset_installation_refuses_before_any_store(monkeypatch):
    monkeypatch.setenv("MINIMOI_ROLE", "lab")
    monkeypatch.setattr(gs, "_from_keyring", lambda s, a: pytest.fail("store consulted"))
    monkeypatch.setattr(gs, "_from_ssm", lambda k: pytest.fail("store consulted"))
    with pytest.raises(RuntimeError, match="MINIMOI_INSTALLATION_ID"):
        get_secret("LAB_TEST_KEY", "svc", "acct")


@pytest.mark.parametrize("role", [None, "production", "standby", "dev", ""])
def test_start_refuses_unless_role_is_lab(monkeypatch, role):
    if role is not None:
        monkeypatch.setenv("MINIMOI_ROLE", role)
    monkeypatch.setenv("MINIMOI_INSTALLATION_ID", "prl-rvs-skeleton")
    with pytest.raises(RuntimeError, match="requires MINIMOI_ROLE"):
        assert_lab_instance()


@pytest.mark.parametrize("ident", ["", "  ", "production", "production-main"])
def test_start_refuses_missing_or_production_installation(monkeypatch, ident):
    monkeypatch.setenv("MINIMOI_ROLE", "lab")
    monkeypatch.setenv("MINIMOI_INSTALLATION_ID", ident)
    with pytest.raises(RuntimeError, match="MINIMOI_INSTALLATION_ID"):
        assert_lab_instance()


def test_production_and_standby_behaviour_unchanged(monkeypatch):
    monkeypatch.setenv("MINIMOI_ROLE", "production")
    fake = _patch_boto(monkeypatch, {"/minimoi/production/lab_test_key": "prod-value"})
    monkeypatch.setattr(gs, "_from_keyring", lambda s, a: None)
    assert get_secret("LAB_TEST_KEY", "svc", "acct") == "prod-value"
    assert fake.requested == ["/minimoi/production/lab_test_key"]
    monkeypatch.delenv("MINIMOI_ROLE")
    assert get_secret("LAB_TEST_KEY", "svc", "acct") == "prod-value"  # unset still defaults as before
