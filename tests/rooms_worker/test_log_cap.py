"""A connector that cannot reach Records must not fill its log."""
import os

from services.rooms_worker.worker import LOG_CAP_BYTES, cap_stream, note_unavailable


def test_a_down_records_is_logged_once_a_minute(capsys, tmp_path):
    fd = os.open(tmp_path / "small.log", os.O_RDWR | os.O_CREAT | os.O_APPEND)
    try:
        first = note_unavailable(None, ConnectionError("down"), 1000.0, stream=fd)
        again = note_unavailable(first, ConnectionError("down"), 1000.0 + 30, stream=fd)
        later = note_unavailable(again, ConnectionError("down"), 1000.0 + 60, stream=fd)
    finally:
        os.close(fd)
    lines = [line for line in capsys.readouterr().out.splitlines() if line]
    assert len(lines) == 2
    assert "records_unavailable" in lines[0]
    assert later == 1060.0


def test_the_open_log_is_cut_back_when_it_passes_the_cap(tmp_path):
    path = tmp_path / "connector.log"
    path.write_bytes(b"x" * (LOG_CAP_BYTES + 10))
    fd = os.open(path, os.O_RDWR | os.O_APPEND)
    try:
        cap_stream(fd)
        assert os.fstat(fd).st_size == 0
    finally:
        os.close(fd)
