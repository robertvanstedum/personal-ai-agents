"""#863: the one real search a release makes, with Chief of Staff's own settings. It prints a code and seconds, never words."""
from pathlib import Path

from core.memory_ask.consumer import Retrieved
from domains.cos import vault_check as K


def run(result, seconds=7.8):
    asked, clock = [], iter((100.0, 100.0 + seconds))
    out = K.check(lambda query, **kw: asked.append((query, kw)) or result, lambda: next(clock))
    assert asked == [(K.QUERY, {"max_chars": 6000, "max_bytes": 12000, "private": True})]
    return out


def test_it_says_what_happened_and_how_long_it_took():
    assert run(Retrieved("ok", "")) == (True, "Vault search: answered in 7.8 s (limit 15 s)")
    assert run(Retrieved("unavailable", "timeout"), 15) == (False, "Vault search: FAILED after 15.0 s (vault_timeout)")
    assert run(Retrieved("unavailable", "bad_config"), 0) == (False, "Vault search: FAILED after 0.0 s (vault_unavailable)")
    assert run(Retrieved("disabled", "disabled"), 0) == (True, "Vault search: off here")


def test_a_release_runs_it_after_the_health_checks_and_only_warns():
    text = (Path(__file__).parents[2] / "scripts/operations/deploy_scoped_release.sh").read_text()
    at = text.index("python -m domains.cos.vault_check")
    assert text.index("vault-ask: recreated on") < at < text.index("docker image prune -af")
    assert text[at:].split("\n", 2)[1].strip().startswith('|| echo "WARNING')
