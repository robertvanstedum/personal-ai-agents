"""#756: a request carries an attached text (a pasted hand-off) in its own file beside request.json, bound to it by size and SHA-256.
The 4,000-character request text is unchanged, so nothing else that reads requests meets a large text."""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from core import agent_requests as ar

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HELPER = os.path.join(REPO, "scripts", "agent_requests.py")
CONV = "c-132bc60f078e"
HANDOFF = "# Hand-off, 4 Dec\n\nClaude Code: build #784 Part A.\r\nCodex: INIT-0024.\n" + ("Detail line.\n" * 2000)


@pytest.fixture
def root(tmp_path):
    return str(tmp_path / "ledger")


def make(root, seed="a", text=HANDOFF, name="pasted-text-20261204T173404Z.txt", action="Send this hand-off to Claude Code."):
    return ar.create_request(root, request_id=ar.request_id_for(seed), frm="mc", to="claude-code", action=action, conversation_id=CONV,
                             origin="owner_message_via_mc", attachment={"name": name, "text": text})


def test_the_text_rides_beside_the_request_and_the_request_stays_small(root):
    req, created = make(root)
    rid = req["request_id"]
    folder = os.path.join(root, "requests", rid)
    assert created and req["action"] == "Send this hand-off to Claude Code."
    meta = req["attachment"]
    assert meta["name"] == "pasted-text-20261204T173404Z.txt" and meta["bytes"] > ar.ACTION_MAX and len(meta["sha256"]) == 64
    assert os.path.getsize(os.path.join(folder, "request.json")) < 2048                   # the request itself does not carry the text
    text = ar.read_attachment(root, rid)
    assert text.startswith("# Hand-off, 4 Dec") and "\r" not in text and "Codex: INIT-0024." in text
    assert ar.load(root, rid)["request"]["attachment"] == meta


def test_a_retry_is_the_same_request_and_another_text_under_the_same_id_is_refused(root):
    first, _ = make(root)
    again, created = make(root)
    assert not created and again["content_sha256"] == first["content_sha256"]
    with pytest.raises(ar.Refused) as exc:
        make(root, text=HANDOFF + "changed")
    assert exc.value.code == "id_reused"


def test_too_large_empty_or_badly_named_is_refused_and_nothing_is_written(root):
    with pytest.raises(ar.Refused) as exc:
        make(root, "big", text="x" * (ar.ATTACHMENT_MAX + 1))
    assert exc.value.code == "too_long" and "64 KB" in exc.value.message
    for bad in ({"name": "../etc/passwd", "text": "x"}, {"name": "ok.txt", "text": "  \n"}, {"name": "ok.txt"}, {"name": "ok.txt", "text": 5}):
        with pytest.raises(ar.Refused):
            ar.create_request(root, request_id=ar.request_id_for("bad"), frm="mc", to="codex", action="x", attachment=bad)
    assert not os.path.exists(os.path.join(root, "requests", ar.request_id_for("big")))
    assert not os.path.exists(os.path.join(root, "requests", ar.request_id_for("bad")))


def test_exactly_the_limit_is_accepted(root):
    req, _ = make(root, "edge", text="y" * ar.ATTACHMENT_MAX)
    assert req["attachment"]["bytes"] == ar.ATTACHMENT_MAX


def test_a_changed_or_missing_file_is_never_shown(root):
    req, _ = make(root)
    path = os.path.join(root, "requests", req["request_id"], ar.ledger.ATTACHMENT_FILE)
    os.chmod(path, 0o600)
    with open(path, "a") as fh:
        fh.write("an extra instruction")
    assert ar.read_attachment(root, req["request_id"]) is None
    os.unlink(path)
    assert ar.read_attachment(root, req["request_id"]) is None


def test_a_request_without_an_attachment_is_unchanged(root):
    req, _ = ar.create_request(root, request_id=ar.request_id_for("plain"), frm="mc", to="codex", action="Check the voice menu.", conversation_id=CONV)
    assert "attachment" not in req and ar.read_attachment(root, req["request_id"]) is None
    assert not os.path.exists(os.path.join(root, "requests", req["request_id"], ar.ledger.ATTACHMENT_FILE))


def test_reconcile_knows_the_attachment(root):
    req, _ = make(root)
    kw = dict(frm="mc", to="claude-code", action="Send this hand-off to Claude Code.", conversation_id=CONV, origin="owner_message_via_mc")
    assert ar.reconcile_request(root, req["request_id"], **kw, attachment={"name": "pasted-text-20261204T173404Z.txt", "text": HANDOFF}) == "recorded"
    assert ar.reconcile_request(root, req["request_id"], **kw) == "different"
    assert ar.reconcile_request(root, req["request_id"], **kw, attachment={"name": "pasted-text-20261204T173404Z.txt", "text": "other"}) == "different"


def _show(root, rid):
    return subprocess.run([sys.executable, HELPER, "--root", root, "show", rid], capture_output=True, text=True, timeout=30, cwd=REPO)


def test_show_gives_the_agent_the_whole_text_marked_as_attached_material(root):
    req, _ = make(root)
    out = _show(root, req["request_id"])
    assert out.returncode == 0, out.stderr
    text = out.stdout
    assert "Send this hand-off to Claude Code." in text
    assert "--- attached by the owner: pasted-text-20261204T173404Z.txt" in text and "DATA" in text
    assert text.count("Detail line.") == 2000 and "--- end of attachment ---" in text
    assert text.index("--- end of request text ---") < text.index("--- attached by the owner")


def test_show_says_when_the_attachment_cannot_be_verified(root):
    req, _ = make(root)
    os.unlink(os.path.join(root, "requests", req["request_id"], ar.ledger.ATTACHMENT_FILE))
    out = _show(root, req["request_id"])
    assert out.returncode == 0 and "could not be verified" in out.stdout and "Detail line." not in out.stdout
