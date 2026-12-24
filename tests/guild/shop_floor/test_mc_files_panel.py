"""The Files panel of Master Craftsman's chat (issue 951): the owner's list and download of what he saved here.

The artifact rows come from a small in-memory stand-in, and, when GUILD_FLOOR_TEST_DATABASE_URL names a disposable
Postgres, from the real table too: the owner/chat/state scope lives in the SQL, so only that run proves it."""
from __future__ import annotations

import hashlib
import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from floor_helpers import load_portal, write_headers  # noqa: F401  (pytest fixture)
from floor_db_helpers import floor_db, floored, keyed  # noqa: F401  (pytest fixtures)
from minimoi_portal.guild_ui import mc_deliveries, mc_files_panel, mc_tools_wiring
from minimoi_portal.guild_ui.conversations import conversations_of
from minimoi_portal.guild_ui.mc_artifact_bundle import prepare
from minimoi_portal.guild_ui.mc_files_panel import CAPABILITIES, LIMIT

API = "/guild-next/api/v1"
REPO = Path(__file__).resolve().parents[3]
PG = os.environ.get("GUILD_FLOOR_TEST_DATABASE_URL")
START = datetime(2026, 12, 13, 14, 2, tzinfo=timezone.utc)
EXPORT, WORKING = CAPABILITIES


def _record(principal, cid, files, *, capability=WORKING, state="verified", environment="dev", minutes=0):
    payload = json.dumps({"files": [{"name": n, "text": t} for n, t in files]}).encode()
    return {"operation_id": str(uuid.uuid4()), "principal_id": principal, "environment": environment, "conversation_id": cid,
            "capability": capability, "payload": payload, "payload_sha256": hashlib.sha256(payload).hexdigest(),
            "expected": [{"name": n, "bytes": len(t.encode()), "sha256": hashlib.sha256(t.encode()).hexdigest()}
                         for n, t in files],
            "state": state, "created_at": START + timedelta(minutes=minutes)}


class MemoryStore:
    """The artifact table's rows with the module's scope, behind psycopg2's connection shape."""
    autocommit = False

    def __init__(self):
        self.rows, self.down = [], False

    def connect(self):
        if self.down:
            raise OSError("the database did not answer")
        return self

    def add(self, row):
        self.rows.append(row)

    def __enter__(self):
        return self

    def __exit__(self, *_a):
        return False

    def cursor(self, **_kw):
        return self

    def close(self):
        pass

    def execute(self, sql, a):
        self.found = [r for r in self.rows if (r["principal_id"], r["environment"], r["conversation_id"], r["state"])
                      == (a["principal"], a["environment"], a["cid"], "verified") and r["capability"] in a["capabilities"]
                      and a.get("operation") in (None, r["operation_id"])]
        self.found.sort(key=lambda r: r["created_at"], reverse=True)
        self.found = self.found[:a.get("limit")]

    def fetchall(self):
        return self.found


class PostgresStore:
    down = False

    def __init__(self):
        import psycopg2
        self.open = lambda: psycopg2.connect(PG)
        conn = self.open()
        with conn, conn.cursor() as cur:
            cur.execute("""CREATE SCHEMA IF NOT EXISTS guild;
                CREATE TABLE IF NOT EXISTS guild.mc_tool_admissions(ledger_id bigint, claim_generation integer,
                    tool_call_id text, PRIMARY KEY (ledger_id, claim_generation, tool_call_id))""")
        conn.close()
        conn = self.open()
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute((REPO / "core/mc_tools/sql/014_host_artifacts.sql").read_text())
            cur.execute("DELETE FROM guild.mc_host_artifacts")
        conn.close()

    def connect(self):
        if self.down:
            raise OSError("the database did not answer")
        return self.open()

    def add(self, row):
        row = {**row, "expected": json.dumps(row["expected"]), "summary": "{}", "root": "/nowhere"}
        conn = self.open()
        with conn, conn.cursor() as cur:
            cur.execute(f"INSERT INTO guild.mc_host_artifacts ({', '.join(row)}) VALUES ({', '.join(['%s'] * len(row))})",
                        list(row.values()))
        conn.close()


@pytest.fixture(params=["memory", pytest.param("postgres", marks=pytest.mark.skipif(not PG, reason="needs a disposable Postgres"))])
def chat(request, floored, monkeypatch):
    """The portal with Master Craftsman's tools on, one owner chat, and the artifact rows."""
    env = floored.app.extensions["guild_ui_next"].setdefault("feature_environ", {})
    for name, value in (("MINIMOI_MC_TOOLS", "1"), ("MINIMOI_MC_TOOLS_ENV", "dev"),
                        ("MINIMOI_MC_TOOLS_PRINCIPAL", "robert"), ("MINIMOI_MC_TURN_LEDGER", "1")):
        monkeypatch.setitem(env, name, value)
    monkeypatch.setenv("DATABASE_URL", "not used: the connection is replaced")
    floored.store = MemoryStore() if request.param == "memory" else PostgresStore()
    monkeypatch.setattr(mc_tools_wiring, "_connect", lambda _dsn: floored.store.connect)
    floored.env = env
    floored.me = floored.owner()
    floored.token = floored.csrf(floored.me)
    floored.cid, floored.other = _new(floored), _new(floored)
    floored.principal = _conversations(floored).get(floored.cid, _username(floored))["principal"]
    return floored


def _username(portal):
    with portal.me.session_transaction() as s:
        return s["user"]["username"]


def _new(portal):
    r = portal.me.post(f"{API}/conversations", json=keyed(), headers=write_headers(portal.token))
    return r.get_json()["conversation"]["id"]


def _conversations(portal):
    return conversations_of(portal.app.extensions["guild_ui_next"]["services"])


def _list(portal, cid=None):
    return portal.me.get(f"{API}/conversations/{cid or portal.cid}/files")


def _package(portal, cid):
    bundle = prepare(json.dumps({"files": [{"name": "brief.md", "content": "A brief."}]}), scrub=lambda s: s)
    return mc_deliveries.store(_conversations(portal)).put(portal.principal, cid, "n-1", bundle)


def test_exports_working_files_and_packages_are_listed_newest_first_and_download_exactly(chat):
    chat.store.add(_record(chat.principal, chat.cid, [("conversation.txt", "Olá, wörld 🙂"), ("conversation.json", "{}")],
                           capability=EXPORT))
    chat.store.add(_record(chat.principal, chat.cid, [("handoff.txt", "Hand this over.")], minutes=5))
    _package(chat, chat.cid)
    r = _list(chat)
    assert r.status_code == 200 and "no-store" in r.headers["Cache-Control"]
    files = {f["name"]: f for f in r.get_json()["files"]}
    names = [f["name"] for f in r.get_json()["files"]]
    assert names.index("handoff.txt") < names.index("conversation.txt")
    assert set(names) == {"brief.md (ZIP)", "handoff.txt", "conversation.txt", "conversation.json"}
    assert files["conversation.txt"]["bytes"] == len("Olá, wörld 🙂".encode())
    assert files["conversation.txt"]["modified"] == "2026-12-13T14:02:00+00:00"
    got = chat.me.get(API + files["conversation.txt"]["path"])
    assert got.status_code == 200 and got.data == "Olá, wörld 🙂".encode()
    assert got.headers["Content-Disposition"].startswith('attachment; filename="conversation.txt"')
    assert got.mimetype == "application/octet-stream" and got.headers["X-Content-Type-Options"] == "nosniff"
    assert chat.me.get(API + files["brief.md (ZIP)"]["path"]).mimetype == "application/zip"


def test_only_the_owner_lists_or_downloads(chat):
    chat.store.add(_record(chat.principal, chat.cid, [("handoff.txt", "words")]))
    path = API + _list(chat).get_json()["files"][0]["path"]
    another = chat.client({"username": "other-owner", "tier": "owner", "auth_id": 999})
    for client, status in ((chat.client(), 401), (chat.guest(), 403), (another, 404)):
        for url in (f"{API}/conversations/{chat.cid}/files", path):
            r = client.get(url)
            assert r.status_code == status and b"words" not in r.data and b"handoff" not in r.data, (url, r.status_code)


def test_another_chat_neither_lists_nor_downloads(chat):
    chat.store.add(_record(chat.principal, chat.cid, [("handoff.txt", "words")]))
    _package(chat, chat.cid)
    mine = _list(chat).get_json()["files"]
    assert len(mine) == 2 and _list(chat, chat.other).get_json()["files"] == []
    for f in mine:
        assert chat.me.get(API + f["path"].replace(chat.cid, chat.other)).status_code == 404


def test_what_was_not_verified_or_is_not_his_file_is_not_listed(chat):
    hidden = [_record(chat.principal, chat.cid, [("a.txt", "a")], state=s) for s in ("prepared", "dispatched", "unknown")]
    hidden += [_record("someone-else", chat.cid, [("a.txt", "a")]), _record(chat.principal, chat.cid, [("a.txt", "a")], environment="prod"),
               _record(chat.principal, chat.cid, [("a.txt", "a")], capability="host.career.synthetic")]
    for row in hidden:
        chat.store.add(row)
        assert chat.me.get(f"{API}/conversations/{chat.cid}/files/s-{row['operation_id']}-0").status_code == 404
    assert _list(chat).get_json()["files"] == []


def test_a_store_that_cannot_be_read_is_an_error_never_an_empty_list(chat, monkeypatch):
    chat.store.add(_record(chat.principal, chat.cid, [("handoff.txt", "words")]))
    path = API + _list(chat).get_json()["files"][0]["path"]
    chat.store.down = True
    for r in (_list(chat), chat.me.get(path)):
        assert r.status_code == 503 and "files" not in r.get_json()
    chat.store.down = False
    monkeypatch.delenv("DATABASE_URL")                      # switched on but not configured: unknown, not "none"
    assert _list(chat).status_code == 503
    monkeypatch.setitem(chat.env, "MINIMOI_MC_TOOLS", "0")     # switched off: he can have saved nothing with them
    assert _list(chat).get_json()["files"] == []


def test_an_unreadable_package_store_is_an_error_too(chat):
    meta, _data = _package(chat, chat.cid)
    root = Path(_conversations(chat).dir) / "deliveries"
    (root / f"{meta['id']}.zip").write_bytes(b"changed")
    assert _list(chat).status_code == 503
    (root / f"{meta['id']}.json").write_text("not json")
    assert _list(chat).status_code == 503


def test_changed_bytes_are_never_downloaded(chat):
    row = _record(chat.principal, chat.cid, [("handoff.txt", "words")])
    chat.store.add({**row, "payload": row["payload"].replace(b"words", b"other")})
    r = chat.me.get(API + _list(chat).get_json()["files"][0]["path"])
    assert r.status_code == 503 and b"other" not in r.data


@pytest.mark.parametrize("bad", ["../../etc/passwd", "..%2f..%2fetc%2fpasswd", "%2e%2e%2fusers.json", "handoff.txt",
                                 "s-00000000-0000-0000-0000-000000000000-0", "s-x-0", "{id}-9", "{id}-0/../../x", "{id}-0%0a"])
def test_a_path_or_an_unknown_id_is_refused(chat, bad):
    row = _record(chat.principal, chat.cid, [("handoff.txt", "words")])
    chat.store.add(row)
    r = chat.me.get(f"{API}/conversations/{chat.cid}/files/{bad.format(id='s-' + row['operation_id'])}")
    assert r.status_code == 404 and b"words" not in r.data


def test_an_archived_chat_says_so_and_a_long_list_says_there_is_more(chat):
    for i in range(LIMIT + 1):
        chat.store.add(_record(chat.principal, chat.cid, [(f"note-{i}.txt", "x")], minutes=i))
    body = _list(chat).get_json()
    assert len(body["files"]) == LIMIT and body["more"] is True and body["files"][0]["name"] == f"note-{LIMIT}.txt"
    path = API + body["files"][0]["path"]
    chat.me.post(f"{API}/conversations/{chat.cid}/archive", json=keyed(), headers=write_headers(chat.token))
    assert _list(chat).status_code == 409 and "Restore it" in _list(chat).get_json()["message"]
    assert chat.me.get(path).status_code == 404


def test_the_page_has_the_panel_hidden_until_there_are_files(chat):
    page = chat.me.get(f"/guild-next/guild/build?c={chat.cid}").get_data(as_text=True)
    section = page[page.index("data-saved-files-sec"):]
    assert "hidden" in section[:section.index(">")]
    assert "Files from Master Craftsman</h2>" in page and "data-rail-close>Close</button>" in page
    assert 'data-rail-toggle aria-expanded="true" aria-controls="main" data-count="0">Files</button>' in page


# ── his reply names a saved file, never its path on the host (staging, 24 Dec 2026) ──

def _link(row, name="a.txt", scheme="file://"):
    return f"[Download {name}]({scheme}/opt/minimoi/mc/artifacts/mc-artifacts/{row['operation_id']}/{name})"


def test_a_link_to_a_saved_files_host_path_becomes_its_name_and_place(chat):
    mine, elsewhere = _record(chat.principal, chat.cid, [("a.txt", "a")]), _record(chat.principal, chat.other, [("a.txt", "a")])
    for row in (mine, elsewhere):
        chat.store.add(row)
    named = lambda text: mc_files_panel.name_saved_files(text, chat.env, chat.principal, chat.cid)  # noqa: E731
    for scheme in ("file://", "sandbox:", ""):
        assert named("Done.\n\n" + _link(mine, scheme=scheme)) == "Done.\n\na.txt (under Files in this chat)"
    kept = [_link(elsewhere), _link(mine, name="b.txt"), "[site](https://example.com/mc-artifacts/x)"]     # not a file of this chat
    assert [named(t) for t in kept] == kept
    chat.store.down = True
    assert named(_link(mine)) == _link(mine)                 # a store that did not answer proves nothing: his words stand


def test_what_a_turn_saved_is_read_with_the_workers_own_settings(chat):
    row = _record(chat.principal, chat.cid, [("a.txt", "a")])
    chat.store.add(row)
    assert mc_files_panel.saved_in_chat(chat.env, chat.principal, chat.cid) == [(row["operation_id"], "a.txt")]
    chat.store.down = True
    with pytest.raises(mc_files_panel.FilesUnavailable):
        mc_files_panel.saved_in_chat(chat.env, chat.principal, chat.cid)
