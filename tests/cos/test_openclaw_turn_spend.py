"""CoS gateway posts go through TurnSpend when the flag is on."""
from domains.cos.backends.openclaw_backend import AgentRuntimeError, OpenClawBackend


class Stub:
    def __init__(self, payload):
        self.status_code = 200
        self._payload = payload
        self.calls = 0

    def __call__(self, url, **kwargs):
        self.calls += 1
        return self

    def json(self):
        return self._payload


def _backend(post):
    return OpenClawBackend(
        write_memory=lambda entry: True,
        dispatch_tool=lambda name, args: {},
        gateway_url="http://cos-agent-a:18789/v1",
        gateway_token="test-secret-token",
        agent_id="cos-agent-a",
        http_post=post,
    )


def test_flag_off_still_posts(monkeypatch):
    monkeypatch.delenv("MINIMOI_TURN_SPEND", raising=False)
    post = Stub({"choices": [{"message": {"content": "hi"}}]})
    assert _backend(post)._post_turn(
        messages=[{"role": "user", "content": "hello"}], conversation_id="c1")["choices"][0]["message"]["content"] == "hi"
    assert post.calls == 1


def test_flag_on_without_root_does_not_post(monkeypatch):
    monkeypatch.setenv("MINIMOI_TURN_SPEND", "1")
    monkeypatch.delenv("MINIMOI_TURN_SPEND_ROOT", raising=False)
    post = Stub({"choices": [{"message": {"content": "hi"}}]})
    try:
        _backend(post)._post_turn(
            messages=[{"role": "user", "content": "hello"}], conversation_id="c1")
    except AgentRuntimeError as exc:
        assert "spending allowance was refused" in str(exc)
    else:
        raise AssertionError("expected AgentRuntimeError")
    assert post.calls == 0


def test_flag_on_posts_after_reserve(monkeypatch, tmp_path):
    monkeypatch.setenv("MINIMOI_TURN_SPEND", "1")
    monkeypatch.setenv("MINIMOI_TURN_SPEND_ROOT", str(tmp_path / "spend"))
    monkeypatch.setenv("MINIMOI_TURN_SPEND_DAILY_CAP", "1")
    monkeypatch.setenv("MINIMOI_TURN_SPEND_BOUND_USD", "0.4")
    monkeypatch.setenv("MINIMOI_TURN_SPEND_TASK_CAP", "1")
    post = Stub({"choices": [{"message": {"content": "ok"}}]})
    payload = _backend(post)._post_turn(
        messages=[{"role": "user", "content": "hello"}], conversation_id="c1")
    assert payload["choices"][0]["message"]["content"] == "ok"
    assert post.calls == 1
    assert list((tmp_path / "spend").rglob("*.json"))


def test_flag_on_settles_explicit_cost_usd(monkeypatch, tmp_path):
    monkeypatch.setenv("MINIMOI_TURN_SPEND", "1")
    monkeypatch.setenv("MINIMOI_TURN_SPEND_ROOT", str(tmp_path / "spend"))
    monkeypatch.setenv("MINIMOI_TURN_SPEND_DAILY_CAP", "1")
    monkeypatch.setenv("MINIMOI_TURN_SPEND_BOUND_USD", "0.4")
    monkeypatch.setenv("MINIMOI_TURN_SPEND_TASK_CAP", "1")
    post = Stub({"choices": [{"message": {"content": "ok"}}], "cost_usd": 0.07})
    _backend(post)._post_turn(
        messages=[{"role": "user", "content": "hello"}], conversation_id="c1")
    row = __import__("json").loads(next((tmp_path / "spend").rglob("*.json")).read_text())
    assert row["actual_usd"] == 0.07
