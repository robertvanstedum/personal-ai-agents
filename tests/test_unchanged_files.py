"""An unchanged file is opened once; a changed one is never served from before (core/unchanged_files.py)."""
import builtins
import os
import time

import pytest

from core import unchanged_files as uf


@pytest.fixture
def opened(monkeypatch):
    uf._kept.clear()
    monkeypatch.setattr(uf, "_size", 0)
    paths, real = [], builtins.open
    monkeypatch.setattr(builtins, "open", lambda p, *a, **k: paths.append(str(p)) or real(p, *a, **k))
    return paths


@pytest.fixture
def later(monkeypatch):
    """The files made in the test were written long enough ago."""
    now = time.time
    monkeypatch.setattr(uf.time, "time", lambda: now() + 60)


def test_an_unchanged_file_is_opened_once(tmp_path, opened, later):
    f = tmp_path / "a.json"
    f.write_bytes(b"one")
    opened.clear()
    assert [uf.read(f), uf.read(str(f)), uf.read(f, limit=2)] == [b"one", b"one", b"on"] and opened == [str(f)]


@pytest.mark.parametrize("change", ["append", "replace", "same size", "old time put back"])
def test_a_changed_file_is_read_again(tmp_path, opened, later, change):
    f = tmp_path / "a.json"
    f.write_bytes(b"one")
    before = os.stat(f)
    assert uf.read(f) == b"one"
    time.sleep(0.02)
    if change == "append":
        with open(f, "ab") as fh:
            fh.write(b"+")
    elif change == "replace":
        (tmp_path / "new").write_bytes(b"two")
        os.replace(tmp_path / "new", f)
    else:
        f.write_bytes(b"two")
        if change == "old time put back":
            os.utime(f, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert uf.read(f) == f.read_bytes() != b"one"


def test_a_file_written_just_now_is_not_kept(tmp_path, opened):
    f = tmp_path / "a.json"
    f.write_bytes(b"one")
    opened.clear()
    assert uf.read(f) == uf.read(f) == b"one" and len(opened) == 2


def test_a_missing_file_and_a_link_are_refused_as_before(tmp_path, opened, later):
    f, link = tmp_path / "a.json", tmp_path / "link"
    f.write_bytes(b"one")
    link.symlink_to(f)
    assert uf.read(link) == b"one"                                       # kept under the link's own path
    with pytest.raises(OSError):
        uf.read(link, links=False)
    assert uf.read(f) == b"one"
    f.unlink()
    with pytest.raises(FileNotFoundError):
        uf.read(f)


def test_what_is_kept_stays_within_its_bound(tmp_path, opened, later, monkeypatch):
    monkeypatch.setattr(uf, "KEPT_BYTES", 10)
    for n in range(5):
        (tmp_path / str(n)).write_bytes(b"1234")
        assert uf.read(tmp_path / str(n)) == b"1234"
    assert len(uf._kept) == 2 and uf._size == 8
    monkeypatch.setattr(uf, "FILE_BYTES", 3)
    (tmp_path / "large").write_bytes(b"12345")
    assert uf.read(tmp_path / "large", limit=4) == b"1234" and str(tmp_path / "large") not in uf._kept


def test_a_second_look_at_the_requests_opens_none_of_them(tmp_path, opened, later):
    from core import agent_requests as ar
    root = str(tmp_path)
    rid = ar.request_id_for("x")
    ar.create_request(root, request_id=rid, frm="mc", to="codex", action="Look at it", conversation_id="c-00000001")
    ar.receipt(root, rid, "codex")
    first = ar.for_conversation(root, "c-00000001")
    opened.clear()
    assert ar.for_conversation(root, "c-00000001") == first and first[0]["stage"] == "acknowledged" and opened == []
    ar.result(root, rid, "codex", "Done.")
    assert ar.for_conversation(root, "c-00000001")[0]["closed"] == "result"


def test_the_ledger_reads_the_same_where_only_its_own_folder_is_installed(tmp_path):
    """Some places install core/agent_requests alone: it must import, read, and still refuse a link."""
    import shutil
    import subprocess
    import sys
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    shutil.copytree(root / "core/agent_requests", tmp_path / "core/agent_requests", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy(root / "core/__init__.py", tmp_path / "core/")
    (tmp_path / "a").write_bytes(b"abcdef")
    (tmp_path / "link").symlink_to(tmp_path / "a")
    code = ("from core.agent_requests import ledger as L\nassert L._read_file.__module__ == L.__name__\n"
            "assert L._read_file('a', limit=3, links=False) == b'abc' and L._read_file('link') == b'abcdef'\n"
            "try: L._read_file('link', links=False)\nexcept OSError: print('refused')")
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    done = subprocess.run([sys.executable, "-B", "-c", code], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert done.stdout.strip() == "refused", done.stderr
