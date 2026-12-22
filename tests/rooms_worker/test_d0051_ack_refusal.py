"""D0051: cancel-ack 401/403 refusal survives Worker restart for the same claim."""
from __future__ import annotations

from services.rooms_worker.clients import Unavailable
from services.rooms_worker.journal import TurnJournal
from services.rooms_worker.worker import (
    ACK_REFUSAL_FILE, Worker, read_ack_refusals,
)


class Work:
    def __init__(self, status=200, error=None):
        self.calls = []
        self.status = status
        self.error = error

    def call(self, method, path, body=None, key=None, missing_ok=False):
        self.calls.append({"method": method, "path": path, "body": body})
        if self.error is not None:
            raise self.error
        return self.status, {}


def _worker(tmp_path, work):
    journal = TurnJournal(tmp_path / "journal")
    return Worker(work, None, None, journal)


def test_403_refusal_is_not_retried_after_restart(tmp_path):
    work = Work(status=403)
    turn = {"id": "turn-1", "claim_id": "claim-a"}
    original = _worker(tmp_path, work)
    assert original.ack(turn, turn["claim_id"], False) is False
    before = len(work.calls)
    replacement = _worker(tmp_path, work)
    assert replacement.ack(turn, turn["claim_id"], False) is False
    assert len(work.calls) == before
    stored = read_ack_refusals(replacement.journal)
    assert (turn["id"], turn["claim_id"]) in stored
    line = (tmp_path / "journal" / ACK_REFUSAL_FILE).read_text()
    assert "token" not in line and "Authorization" not in line


def test_unavailable_ack_is_not_a_refusal_and_may_retry(tmp_path):
    down = Work(error=Unavailable("research_unavailable"))
    turn = {"id": "turn-2", "claim_id": "claim-b"}
    original = _worker(tmp_path, down)
    assert original.ack(turn, turn["claim_id"], True) is False
    ok = Work(status=200)
    replacement = _worker(tmp_path, ok)
    assert replacement.ack(turn, turn["claim_id"], True) is True
    assert len(ok.calls) == 1
    assert read_ack_refusals(replacement.journal) == set()


def test_unrelated_turn_is_not_blocked_by_another_claim_refusal(tmp_path):
    first = {"id": "turn-3", "claim_id": "claim-c"}
    second = {"id": "turn-4", "claim_id": "claim-d"}
    original = _worker(tmp_path, Work(status=403))
    assert original.ack(first, first["claim_id"], False) is False
    replacement = _worker(tmp_path, Work(status=200))
    assert replacement.ack(second, second["claim_id"], False) is True
    stored = read_ack_refusals(replacement.journal)
    assert (first["id"], first["claim_id"]) in stored
    assert (second["id"], second["claim_id"]) not in stored


def test_two_running_workers_share_a_refusal_without_a_second_post(tmp_path):
    work = Work(status=403)
    turn = {"id": "turn-shared", "claim_id": "claim-shared"}
    first = _worker(tmp_path, work)
    second = _worker(tmp_path, work)
    assert first.ack(turn, turn["claim_id"], False) is False
    before = len(work.calls)
    assert second.ack(turn, turn["claim_id"], False) is False
    assert len(work.calls) == before
    stored = read_ack_refusals(second.journal)
    assert (turn["id"], turn["claim_id"]) in stored


def test_rotated_claim_does_not_inherit_old_claim_refusal(tmp_path):
    turn = {"id": "turn-5", "claim_id": "claim-old"}
    original = _worker(tmp_path, Work(status=401))
    assert original.ack(turn, "claim-old", False) is False
    replacement = _worker(tmp_path, Work(status=200))
    assert replacement.ack(turn, "claim-new", False) is True
    stored = read_ack_refusals(replacement.journal)
    assert (turn["id"], "claim-old") in stored
    assert (turn["id"], "claim-new") not in stored
