"""Exercise only an explicitly disposable local PostgreSQL cluster."""
import os
from pathlib import Path
import uuid

import pytest

from native_coordination import threads


@pytest.mark.skipif(not os.environ.get("PROBE_ROOT"), reason="requires disposable local PG cluster")
def test_private_reads_survive_install_and_reinstall():
    import psycopg2

    home = Path(os.environ["PROBE_ROOT"]).resolve()
    assert str(home) == os.environ["PGHOST"] and (home / "data/PG_VERSION").is_file()
    with psycopg2.connect("user=owner") as conn, conn.cursor() as cur:
        cur.execute("SHOW data_directory")
        assert Path(cur.fetchone()[0]).resolve() == home / "data"
    conn.close()

    threads.install("user=owner")
    threads.grant("user=owner", "privacy_test", "chief",
                  {"owner": "person", "mc": "agent", "codex": "agent"})
    store = threads.Threads("user=chief", "privacy_test")
    work = store.open("owner", uuid.uuid4(), "conversation", "private", "Test", "First", "mc")["work"]
    store.member(work, "mc", uuid.uuid4(), "join", "codex")
    body = "violet-private"
    number = store.post(work, "mc", uuid.uuid4(), "ask", body, target="codex")["no"]
    assert body in str(store.read(work, "codex"))

    def seed(statement):
        with psycopg2.connect("user=owner") as conn, conn.cursor() as cur:
            cur.execute(statement, (number, work))
        conn.close()

    seed("UPDATE work_threads.message SET limited_to=ARRAY['owner'] WHERE no=%s AND work_id=%s")
    for reinstall in (False, True):
        if reinstall:
            assert not threads.install("user=owner")
        for actor in ("codex", "mc", "owner"):
            visible = actor == "owner"
            for data in (store.read(work, actor), store.pending(actor)):
                assert (body in str(data)) == visible
            for questions in ([], [str(uuid.uuid4())]):
                assert store.works_page(actor, q=body, questions=questions)["matched"] == int(visible)

    seed("UPDATE work_threads.work SET decision_no=%s,state='concluded' WHERE id=%s")
    for actor in ("codex", "owner"):
        for data in (store.outcome(work, actor), store.works(actor), store.works_page(actor),
                     store.works_page(actor, questions=[str(uuid.uuid4())])):
            assert (body in str(data)) == (actor == "owner")
