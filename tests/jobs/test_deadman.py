"""WS3 Wave 0b: the outer dead-man's switch (C0.4) and the one ops bot (C0.5)."""
from __future__ import annotations

import io
import re
from pathlib import Path

import pytest
from urllib import error as urllib_error

from core.jobs import alert, deadman

REPO = Path(__file__).resolve().parents[2]
GOOD = "https://hc-ping.com/0f3a2b7c-1d4e-4f5a-9b8c-7d6e5f4a3b2c"


def _ping(url, code=0, env=None, keychain=None):
    calls = []

    def get(target, timeout):
        calls.append(target)
        return 200

    result = deadman.ping("jobs-watchdog-ec2", code, env=env if env is not None else {"MINIMOI_DEADMAN_SSM_PREFIX": "/p/"},
                          ssm=lambda name: url, keychain=keychain or (lambda account: None), get=get)
    return result, calls


def test_no_source_configured_means_no_ping_and_no_error():
    result, calls = _ping(None, env={})
    assert result == deadman.NOT_CONFIGURED and calls == []


def test_parameter_not_stored_means_no_ping():
    result, calls = _ping(None)
    assert result == deadman.NOT_CONFIGURED and calls == []


def test_clean_run_sends_exactly_one_get_to_the_url():
    result, calls = _ping(GOOD)
    assert result == deadman.SENT and calls == [GOOD]


def test_failed_run_pings_the_fail_endpoint():
    result, calls = _ping(GOOD, code=1)
    assert result == deadman.SENT and calls == [GOOD + "/fail"]


def test_parameter_name_is_prefix_plus_job_id():
    seen = []
    deadman.ping("jobs-daily-health", 0, env={"MINIMOI_DEADMAN_SSM_PREFIX": "/minimoi/production/deadman_url_"},
                 ssm=lambda name: seen.append(name), get=lambda u, t: 200)
    assert seen == ["/minimoi/production/deadman_url_jobs-daily-health"]


def test_mac_reads_the_keychain_by_job_id():
    seen = []
    result, calls = _ping(None, env={}, keychain=lambda account: seen.append(account) or GOOD)
    assert seen == ["jobs-watchdog-ec2"] and calls == [GOOD] and result == deadman.SENT


@pytest.mark.parametrize("url", [
    "http://hc-ping.com/abc-123",                    # not https
    "https://evil.example/abc-123",                  # not an allowed host
    "https://hc-ping.com.evil.example/abc",          # look-alike host
    "https://user:pw@hc-ping.com/abc",               # credentials in the URL
    "https://hc-ping.com:8443/abc",                  # explicit port
    "https://hc-ping.com/abc?x=1",                   # query
    "https://hc-ping.com/a/b/c",                     # path too deep
    "https://hc-ping.com/",                          # no check
    "https://hc-ping.com/../etc",                    # odd path
    "not a url",
])
def test_anything_but_a_plain_https_check_url_is_never_fetched(url):
    result, calls = _ping(url)
    assert result == deadman.INVALID and calls == []


def test_ping_key_and_slug_form_is_accepted():
    result, calls = _ping("https://hc-ping.com/AbC_dEf-123/jobs-watchdog-ec2")
    assert result == deadman.SENT and len(calls) == 1


def test_a_ping_error_is_contained_and_never_shows_the_url(capsys):
    def boom(target, timeout):
        raise OSError(f"failed {target}")

    result = deadman.ping("jobs-watchdog-ec2", 0, env={"MINIMOI_DEADMAN_SSM_PREFIX": "/p/"}, ssm=lambda n: GOOD,
                          get=boom)
    err = io.StringIO()
    deadman.report("jobs-watchdog-ec2", 0, err=err, env={"MINIMOI_DEADMAN_SSM_PREFIX": "/p/"}, ssm=lambda n: GOOD,
                   get=boom)
    assert result == deadman.NOT_SENT
    assert err.getvalue() == "deadman: not_sent\n"
    assert "hc-ping" not in capsys.readouterr().err


def test_a_non_200_reply_is_not_sent():
    result = deadman.ping("x", 0, env={"MINIMOI_DEADMAN_SSM_PREFIX": "/p/"}, ssm=lambda n: GOOD, get=lambda u, t: 500)
    assert result == deadman.NOT_SENT


def test_report_is_silent_when_not_configured():
    err = io.StringIO()
    assert deadman.report("x", 0, err=err, env={}, keychain=lambda a: None) == deadman.NOT_CONFIGURED
    assert err.getvalue() == ""


@pytest.mark.parametrize("module,id_fn,host,expected", [
    ("scripts.jobs.watchdog", "watchdog_id", "ec2", "jobs-watchdog-ec2"),
    ("scripts.jobs.watchdog", "watchdog_id", "mac", "jobs-watchdog"),
    ("scripts.jobs.daily_health", "daily_id", "ec2", "jobs-daily-health"),
    ("scripts.jobs.daily_health", "daily_id", "dev", "jobs-daily-health-dev"),
])
def test_senders_ping_their_registry_id_and_keep_their_exit_code(monkeypatch, module, id_fn, host, expected):
    import importlib
    mod = importlib.import_module(module)
    pinged = []
    monkeypatch.setattr(mod, "run", lambda **kw: 1)
    monkeypatch.setattr(mod.deadman, "report", lambda job_id, code, **kw: pinged.append((job_id, code)) or "not_sent")
    monkeypatch.setenv("MINIMOI_JOBS_HOST", host)
    assert mod.main() == 1                            # the sender's own code, whatever the ping did
    assert pinged == [(expected, 1)]
    assert getattr(mod, id_fn)(host) == expected


def test_every_ping_target_is_a_registered_job():
    from core.jobs import registry
    ids = {j.id for j in registry.load(REPO / "config" / "scheduled_jobs.json").jobs}
    assert {"jobs-watchdog", "jobs-watchdog-ec2", "jobs-watchdog-dev", "jobs-daily-health",
            "jobs-daily-health-dev"} <= ids


# --- C0.5: one ops bot -------------------------------------------------------------------------------------------

def _send(env, store):
    asked, posted = [], []

    def ssm(name):
        asked.append(name)
        return store.get(name)

    result = alert.send("jobs-watchdog-ec2 red failed", env=env, keychain=lambda a: None, ssm=ssm,
                        post=lambda url, payload, t: posted.append(url) or 200)
    return result, asked, posted


ENV = {"MINIMOI_OPS_TELEGRAM_SSM_PARAM": "/ops", "MINIMOI_TELEGRAM_SSM_PARAM": "/old", "TELEGRAM_CHAT_ID": "1"}


def test_the_ops_bot_is_used_once_its_token_is_stored():
    result, asked, posted = _send(ENV, {"/ops": "OPS", "/old": "OLD"})
    assert result == alert.SENT and asked == ["/ops"] and "botOPS/" in posted[0]


def test_falls_back_to_the_current_bot_while_the_ops_token_is_not_stored():
    result, asked, posted = _send(ENV, {"/old": "OLD"})
    assert result == alert.SENT and asked == ["/ops", "/old"] and "botOLD/" in posted[0]


def test_without_the_ops_parameter_behaviour_is_unchanged():
    env = {k: v for k, v in ENV.items() if k != "MINIMOI_OPS_TELEGRAM_SSM_PARAM"}
    result, asked, _ = _send(env, {"/old": "OLD"})
    assert result == alert.SENT and asked == ["/old"]


def test_neither_token_stored_is_not_sent():
    assert _send(ENV, {})[0] == alert.NOT_SENT


def _text(rel):
    return (REPO / rel).read_text("utf-8")


def test_host_watchdog_sets_the_ops_bot_and_deadman_prefix_per_host():
    sh = _text("scripts/jobs/host_watchdog.sh")
    assert "MINIMOI_OPS_TELEGRAM_SSM_PARAM=/minimoi/production/ops_telegram_bot_token" in sh
    assert "MINIMOI_DEADMAN_SSM_PREFIX=/minimoi/production/deadman_url_" in sh
    assert "MINIMOI_DEADMAN_SSM_PREFIX=/minimoi/staging/deadman_url_" in sh
    assert "MINIMOI_JOBS_ALERT=off" in sh                # Dev still never sends Telegram


@pytest.mark.parametrize("rel", ["scripts/backup_local.sh", "scripts/backup_s3.sh",
                                 "scripts/operations/host_script_parity.py"])
def test_raw_senders_try_the_ops_bot_first_then_the_current_bot(rel):
    text = _text(rel)
    ops, old = text.find("/minimoi/production/ops_telegram_bot_token"), text.find("/minimoi/production/telegram_bot_token")
    assert 0 <= ops < old
    assert not re.search(r"echo[^\n]*token", text)       # the token is never echoed


# --- Codex review of b7084d4f: redirects and a broken log stream ---------------------------------------------------

def test_a_redirect_is_never_followed_and_the_ping_is_not_sent():
    """Real transport: a 302 to another server must not cause a second request."""
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    hits = {"first": 0, "second": 0}

    def handler(name, reply):
        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                hits[name] += 1
                reply(self)

            def log_message(self, *a):
                pass
        return H

    second = HTTPServer(("127.0.0.1", 0), handler("second", lambda h: (h.send_response(200), h.end_headers())))

    def redirect(h):
        h.send_response(302)
        h.send_header("Location", f"http://127.0.0.1:{second.server_port}/stolen")
        h.end_headers()

    first = HTTPServer(("127.0.0.1", 0), handler("first", redirect))
    for s in (first, second):
        threading.Thread(target=s.handle_request, daemon=True).start()
    try:
        with pytest.raises(Exception):
            deadman._get(f"http://127.0.0.1:{first.server_port}/abc", 5)
    finally:
        first.server_close()
        second.server_close()
    assert hits == {"first": 1, "second": 0}


def test_ping_reports_not_sent_when_the_transport_refuses_a_redirect():
    def refuses(target, timeout):
        raise urllib_error.HTTPError(target, 302, "Found", {}, None)

    result = deadman.ping("x", 0, env={"MINIMOI_DEADMAN_SSM_PREFIX": "/p/"}, ssm=lambda n: GOOD, get=refuses)
    assert result == deadman.NOT_SENT


class _BrokenStream:
    def __init__(self):
        self.writes = 0

    def write(self, *_):
        self.writes += 1
        raise OSError("disk full")

    def flush(self):
        raise OSError("disk full")


def test_a_broken_log_stream_never_raises_from_report():
    stream = _BrokenStream()
    result = deadman.report("x", 0, err=stream, env={"MINIMOI_DEADMAN_SSM_PREFIX": "/p/"},
                            ssm=lambda n: GOOD, get=lambda u, t: 500)
    assert result == deadman.NOT_SENT and stream.writes == 1


@pytest.mark.parametrize("module,expected_id", [("scripts.jobs.watchdog", "jobs-watchdog-ec2"),
                                                ("scripts.jobs.daily_health", "jobs-daily-health")])
@pytest.mark.parametrize("code", [0, 1])
def test_senders_keep_their_code_with_a_failed_ping_and_a_broken_stderr(monkeypatch, module, expected_id, code):
    """The real report path: the URL is read, the transport fails, the stderr write fails, and the sender still
    returns its own code. Every fake records that it was reached, so the test can't pass by doing nothing."""
    import importlib
    import sys
    mod = importlib.import_module(module)
    reads, fetches, stream = [], [], _BrokenStream()
    monkeypatch.setattr(mod, "run", lambda **kw: code)
    monkeypatch.setenv("MINIMOI_JOBS_HOST", "ec2")
    monkeypatch.setenv("MINIMOI_DEADMAN_SSM_PREFIX", "/p/")
    monkeypatch.setattr(deadman, "_ssm", lambda name: reads.append(name) or GOOD)

    def boom(url, timeout):
        fetches.append(url)
        raise OSError("no route")

    monkeypatch.setattr(deadman, "_get", boom)
    monkeypatch.setattr(deadman, "_keychain", lambda account: pytest.fail("the Keychain must not be read"))
    monkeypatch.setattr(sys, "stderr", stream)
    assert mod.main() == code
    assert reads == ["/p/" + expected_id]
    assert fetches == [GOOD if code == 0 else GOOD + "/fail"]
    assert stream.writes >= 1
