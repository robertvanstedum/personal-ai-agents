"""The staging meeting seats of Claude Code and Codex: the door, the host relay, and what neither may do."""
from __future__ import annotations

import base64
import io
import json
import plistlib
import urllib.error
from types import SimpleNamespace as NS

import pytest

from scripts.rooms import staging_seats as S
from scripts.rooms import staging_seats_relay as R

T = "0f5b3a1e-1111-4222-8333-444455556666"
KEYS = {(a, w): f"{a}-{w}-" + "k" * 30 for a in S.AGENTS for w in ("work", "member")}


@pytest.fixture
def root(tmp_path):
    for a in S.AGENTS:
        d = tmp_path / "secrets/approved-agents" / a
        d.mkdir(parents=True)
        (d / S.WORK_TOKEN[a]).write_text(KEYS[a, "work"])
        (d / f"{a}.token").write_text(KEYS[a, "member"])
    (tmp_path / "rooms-seats").mkdir()
    (tmp_path / "rooms-seats/channel.key").write_text("c" * 64)
    return tmp_path


@pytest.fixture
def host(tmp_path):
    home = tmp_path / "host"
    for a in S.AGENTS:
        (home / a).mkdir(parents=True)
        for w in ("work", "member"):
            (home / a / f"{w}.token").write_text(KEYS[a, w])
    (home / "channel.key").write_text("c" * 64)
    return home


class Web:
    """Records' answers in order; keeps what was asked."""
    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []

    def __call__(self, request, timeout=None):
        self.asked.append(request)
        status, doc = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        data = json.dumps(doc).encode()
        if status >= 400:
            raise urllib.error.HTTPError(request.full_url, status, "no", {"Content-Type": "application/json"}, io.BytesIO(data))
        out = io.BytesIO(data)
        out.status, out.headers = status, {"Content-Type": "application/json"}
        return out


def _door(root, answer=None):
    asked = []
    channel = NS(ask=lambda req, key: asked.append(req) or (answer or {"status": 200, "type": "application/json", "body": base64.b64encode(b"{}").decode()}))
    now = [0.0]
    return S.Door(root, channel, clock=lambda: now[0]), asked, now


def bearer(agent, whose):
    return {"Authorization": "Bearer " + KEYS[agent, whose], "Idempotency-Key": "k-1", "Content-Type": "application/json"}


def test_the_door_knows_the_seat_by_its_key_and_never_sends_the_key(root):
    door, asked, _ = _door(root)
    assert door.answer("POST", "/api/v1/turns/claim", bearer("codex", "work"), b'{"addressees":["codex"]}')[0] == 200
    assert door.answer("POST", f"/api/v1/rooms/{T}/events", bearer("claude-code", "member"), b"{}")[0] == 200
    assert [r["seat"] for r in asked] == ["codex", "claude-code"]
    assert not any(k in json.dumps(asked) for k in KEYS.values())


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer "}, {"Authorization": "Bearer " + "x" * 40}])
def test_the_door_answers_nobody_without_a_seats_key(root, headers):
    door, asked, _ = _door(root)
    assert door.answer("GET", "/api/v1/hosted-teammates", headers, b"")[0] == 401 and asked == []


@pytest.mark.parametrize("method,path,whose", [
    ("GET", "/api/v1/rooms", "member"), ("POST", "/api/v1/platform/credentials", "work"), ("GET", "/api/v1/agent-installer/pending", "work"),
    ("POST", "/api/v1/hosted-teammates/claude-code/reachable", "work"),                      # another seat's
    ("POST", "/api/v1/hosted-teammates/grok-build/reachable", "work"),
    ("POST", "/api/v1/turns/claim", "member"), ("POST", f"/api/v1/rooms/{T}/events", "work"),   # the wrong key of the two
    ("DELETE", "/api/v1/turns/claim", "work"), ("GET", f"/api/v1/documents/{T}/../../rooms", "member"),
    ("GET", f"/api/v1/hosted-teammates\n", "work"), ("GET", "/api/v1/hosted-teammates?x=1", "work")])
def test_only_the_routes_a_seat_needs_are_carried(root, host, method, path, whose):
    door, asked, _ = _door(root)
    assert door.answer(method, path, bearer("codex", whose), b"{}")[0] == 403 and asked == []
    if R.whose_key("codex", method, path) is None:                                              # and the host does not trust the door
        web = Web((200, {}))
        assert R.carry({"seat": "codex", "method": method, "path": path}, host, web)["status"] == 403 and web.asked == []


def test_the_host_refuses_any_other_seat(host):
    web = Web((200, {}))
    for seat in ("grok-build", "mc", "robert", "../codex", "", None):
        assert R.carry({"seat": seat, "method": "POST", "path": "/api/v1/turns/claim"}, host, web)["status"] == 403
    assert web.asked == []


def test_the_host_adds_the_same_seats_key_and_the_right_one_of_the_two(host):
    web = Web((200, {}))
    R.carry({"seat": "codex", "method": "POST", "path": f"/api/v1/rooms/{T}/rsvp", "key": "a", "body": base64.b64encode(b"{}").decode()}, host, web)
    R.carry({"seat": "claude-code", "method": "GET", "path": "/api/v1/hosted-teammates"}, host, web)
    assert [r.get_header("Authorization") for r in web.asked] == ["Bearer " + KEYS["codex", "member"], "Bearer " + KEYS["claude-code", "work"]]


def test_a_claim_waits_on_the_host_with_a_new_key_each_time_and_ends_with_the_first_turn(host):
    web = Web((200, {"turn": None}), (200, {"turn": None}), (200, {"turn": {"id": T}}))
    now = [0.0]
    out = R.carry({"seat": "codex", "method": "POST", "path": "/api/v1/turns/claim", "key": "first"}, host, web,
                  clock=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s))
    assert json.loads(base64.b64decode(out["body"]))["turn"]["id"] == T
    assert len({r.get_header("Idempotency-key") for r in web.asked}) == 3
    web = Web((200, {"turn": None}))
    R.carry({"seat": "codex", "method": "POST", "path": "/api/v1/turns/claim"}, host, web, clock=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s))
    assert 5 < len(web.asked) <= R.HOLD_S + 1 and R.HOLD_S + 5 < 15                             # inside the seat's own 15 seconds


def test_records_no_is_passed_on_as_it_is(host):
    out = R.carry({"seat": "codex", "method": "POST", "path": "/api/v1/turns/claim"}, host, Web((401, {"error": "revoked"})))
    assert out["status"] == 401


def test_what_crosses_the_command_channel_is_unreadable_and_a_long_answer_arrives_whole(root, host, monkeypatch, capsys):
    monkeypatch.setattr(R, "HOME", host)
    import random
    long = "".join(random.Random(1).choices("abcdefghijklmnopqrstuvwxyz0123456789", k=90_000))   # does not compress away
    monkeypatch.setattr(R, "carry", lambda req: {"status": 200, "type": "application/json", "body": base64.b64encode(long.encode()).decode(), "saw": req["path"]})
    sent = []

    def call(what, *args):
        if what == "send-command":
            command = json.loads(args[args.index("--parameters") + 1])["commands"][0]
            sent.append(command)
            assert R.main(command.split()[2:]) == 0
            return {"Command": {"CommandId": "c"}}
        text = capsys.readouterr().out
        assert len(text) < 24_000
        return {"Status": "Success", "StandardOutputContent": text}
    got = S.Channel(call, sleep=lambda s: None).ask({"path": "/secret-words"}, root / "rooms-seats/channel.key")
    assert base64.b64decode(got["body"]).decode() == long and got["saw"] == "/secret-words"
    assert len(sent) > 2 and not any("secret-words" in c for c in sent) and list((host / "parts").iterdir()) == []
    assert R.main(["part", "../channel.key", "0"]) == 2


def test_the_list_of_invitations_is_kept_half_a_minute_but_never_a_refusal(root):
    door, asked, now = _door(root)
    for _ in range(3):
        door.answer("GET", "/api/v1/hosted-teammates", bearer("codex", "work"), b"")
    door.answer("GET", "/api/v1/hosted-teammates", bearer("claude-code", "work"), b"")
    assert [r["seat"] for r in asked] == ["codex", "claude-code"]                               # and never another seat's list
    now[0] = S.LIST_KEPT_S + 1
    door.answer("GET", "/api/v1/hosted-teammates", bearer("codex", "work"), b"")
    assert len(asked) == 3
    door, asked, _ = _door(root, {"status": 401, "type": "application/json", "body": ""})
    for _ in range(2):
        assert door.answer("GET", "/api/v1/hosted-teammates", bearer("codex", "work"), b"")[0] == 401
    assert len(asked) == 2


def test_a_host_that_does_not_answer_is_not_reached_never_an_invented_answer(root):
    def broken(req, key): raise OSError("command timeout")
    assert S.Door(root, NS(ask=broken)).answer("POST", "/api/v1/turns/claim", bearer("codex", "work"), b"{}")[0] == 599


def test_install_leaves_a_seat_out_until_it_is_signed_in_and_hands_out_no_key(root, tmp_path, monkeypatch):
    (root / "rooms-seats/launch-files").mkdir()
    (root / "rooms-seats/config.json").write_text(json.dumps({"release": "/r", "python": "/p", "claude": "/c", "codex": "/x"}))
    monkeypatch.setattr(S, "LAUNCH_DIR", tmp_path / "launch")
    (tmp_path / "launch").mkdir()
    started = []
    monkeypatch.setattr(S, "launchctl", lambda *a: started.append(a[-1]) or NS(returncode=0, stdout=""))
    reasons = {"claude-code": "not_proven_with_this_runner", "codex": "signed_out"}
    monkeypatch.setattr(S, "seat_reason", lambda r, c, a: reasons[a])
    S.install(root, False)
    assert started == [] and list((tmp_path / "launch").iterdir()) == []
    S.install(root, True)
    names = {p.stem for p in (tmp_path / "launch").iterdir()}
    assert names == {S.DOOR_JOB, S.label("claude-code")}
    reasons["codex"] = "not_proven_with_this_runner"
    S.install(root, True)
    files = list((tmp_path / "launch").iterdir())
    assert len(files) == 3 and len(started) == 3 and all("staging" in p.name for p in files)     # nothing started twice
    for p in files:
        assert not any(k in p.read_text() for k in KEYS.values())
        assert plistlib.loads(p.read_bytes())["EnvironmentVariables"].get("RECORDS_URL") in (None, "http://127.0.0.1:18882")
    S.remove(root, True)
    assert list((tmp_path / "launch").iterdir()) == []


def test_the_connector_admits_this_door_for_staging_only():
    from services.rooms_worker.transport_profile import validate_endpoint
    url = f"http://127.0.0.1:{S.PORT}"
    assert validate_endpoint(url, "dev") == url
    for profile in ("production", "production_internal"):
        with pytest.raises(ValueError):
            validate_endpoint(url, profile)


def test_an_idle_seat_asks_seldom(root):
    """31 December, on a cafe's network: a claim that waits seven seconds on the host was asked about five times a second."""
    now, calls = [0.0], []

    def call(what, *args):
        calls.append(what)
        if what == "send-command":
            return {"Command": {"CommandId": "c"}}
        key = root / "rooms-seats/channel.key"
        return {"Status": "Success", "StandardOutputContent": "whole " + R.seal({"status": 200}, key)} if now[0] >= R.HOLD_S else {"Status": "InProgress"}
    channel = S.Channel(call, sleep=lambda s: now.__setitem__(0, now[0] + s), clock=lambda: now[0])
    assert channel.ask({"path": "/api/v1/turns/claim"}, root / "rooms-seats/channel.key") == {"status": 200}
    assert len(calls) <= 7 and now[0] < 10


def test_new_code_keeps_the_proven_model_list_until_the_list_itself_changes(tmp_path):
    old, new, config = tmp_path / "old.json", tmp_path / "new.json", tmp_path / "config.json"
    old.write_text("list"); new.write_text("list"); config.write_text(json.dumps({"catalog": str(old)}))
    assert S.kept_catalog(config, str(new)) == str(old)
    new.write_text("another list")
    assert S.kept_catalog(config, str(new)) == str(new)
    old.unlink()
    assert S.kept_catalog(config, str(new)) == S.kept_catalog(tmp_path / "none", str(new)) == str(new)


def test_the_work_view_goes_to_the_portal_and_everything_else_to_records():
    asked = []

    def opener(request, timeout):
        asked.append(request.full_url)
        raise OSError
    for path in (R.WORK, "/api/v1/turns/claim"):
        R.send({"method": "POST", "path": path}, "k", opener)
    assert asked == ["http://127.0.0.1:5001/internal/meeting/v1/work", "http://127.0.0.1:18881/api/v1/turns/claim"]
    assert R.whose_key("codex", "POST", R.WORK) == "work"
    assert not any(R.whose_key(*x) for x in (("codex", "GET", R.WORK), ("codex", "POST", R.WORK + "/x"), ("grok", "POST", R.WORK)))
