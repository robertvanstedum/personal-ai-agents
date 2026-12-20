"""Run only on a new disposable PostgreSQL cluster, using a synthetic request ledger."""
import os
import uuid
from pathlib import Path

import pytest
from core.agent_requests import ledger
from minimoi_portal.guild_ui import work_threads as wt
from native_coordination import threads


@pytest.mark.skipif(not os.environ.get("PROBE_ROOT"), reason="requires disposable local PG cluster")
def test_waiting_question_is_counted_once_and_survives_filters(tmp_path, monkeypatch):
    import psycopg2
    home = Path(os.environ["PROBE_ROOT"]).resolve()
    assert str(home) == os.environ["PGHOST"] and (home / "data/PG_VERSION").is_file()
    with psycopg2.connect("user=owner") as conn, conn.cursor() as cur:
        cur.execute("SHOW data_directory")
        assert Path(cur.fetchone()[0]).resolve() == home / "data"
    conn.close()
    threads.install("user=owner")
    threads.grant("user=owner", "trial", "chief", {"owner": "person", "mc": "agent", "codex": "agent", "claude-code": "agent"})
    db = threads.Threads("user=chief", "trial")
    monkeypatch.setenv("MINIMOI_WORK_THREADS", "trial")
    monkeypatch.setattr(wt, "client", lambda: db)
    root = str(tmp_path)
    cmd = uuid.uuid4
    source = "c-0123456789ab"
    item = db.open("owner", cmd(), "conversation", source, "Waiting", "Check", "mc")
    work = item["work"]
    asks = []
    for who in ("codex", "claude-code"):
        db.member(work, "mc", cmd(), "join", who)
        no = db.post(work, "mc", cmd(), "ask", "Check", target=who)["no"]
        rid = wt.request_id(work, no, who)
        ledger.create_request(root, request_id=rid, frm="mc", to=who, action="Check", conversation_id=source,
                              attachment={"name": f"thread-{item['ref']}-to-{no}.txt", "text": "Check"})
        asks.append((rid, who))

    def check(n):
        assert wt.waiting_count(max_age=0, root=root) == n
        page = wt.page_of(root=root, waiting=True, q="no match", state="concluded", page=99)
        assert page["counts"]["waiting"] == n
        assert [r["ref"] for r in page["waiting"]] == [item["ref"]] * n
        assert not page["rows"]

    check(0)
    for rid, who in asks:
        ledger.needs_you(root, rid, who, "What colour?")
        check(1)
    for i in range(3):
        db.open("owner", cmd(), "conversation", f"other-{i}", "Other", "Check", "mc")
    pages = [wt.page_of(root=root, size=1, page=n) for n in (1, 2, 3)]
    assert all(p["pages"] == 3 and p["matched"] == 4 for p in pages)
    assert len({p["rows"][0]["ref"] for p in pages}) == 3
    db.stop(work, "owner", cmd())
    check(0)
    db.resume(work, "owner", cmd())
    check(1)
    ledger.result(root, asks[0][0], "codex", "Done")
    check(1)
    ledger.cancel(root, asks[1][0], "mc")
    check(0)
