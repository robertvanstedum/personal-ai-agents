"""Independent owner-command submissions wait for the brief inbox lock."""
import tempfile
import threading
import unittest

from services.assurance.errors import WriterBusy
from services.assurance.inbox import admit, load_item


def _body(n):
    return {
        "request_id": f"busy-{n:02d}",
        "scenario": "SA-001",
        "edition": 2,
        "fixture_id": "c02",
        "origin": "ad_hoc",
        "reason": "independent owner command",
        "due_at": None,
    }


class WriterBusyAdmissions(unittest.TestCase):
    def test_twenty_independent_submissions_do_not_fail_writer_busy(self):
        with tempfile.TemporaryDirectory() as tmp:
            errors = []
            created = []

            def submit(n):
                try:
                    item, was_created = admit(tmp, _body(n))
                    created.append((item["request_id"], was_created, item["status"]))
                except WriterBusy as exc:
                    errors.append(exc)
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=submit, args=(n,)) for n in range(20)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(5)
            busy = [exc for exc in errors if isinstance(exc, WriterBusy)]
            self.assertEqual(busy, [])
            admitted = [row for row in created if row[1] is True]
            self.assertGreaterEqual(len(admitted), 8)
            for request_id, _created, status in admitted:
                self.assertEqual(load_item(tmp, request_id)["status"], "queued")
                self.assertEqual(status, "queued")

    def test_stalled_writer_wait_is_bounded(self):
        from services.assurance import state as store

        with tempfile.TemporaryDirectory() as tmp:
            holder = store.acquire_lock(str(__import__("pathlib").Path(tmp) / "_inbox_lock"), wait=False)
            started = __import__("time").monotonic()
            try:
                with self.assertRaises(WriterBusy):
                    admit(tmp, _body(1))
            finally:
                store.release_lock(holder)
            elapsed = __import__("time").monotonic() - started
            self.assertGreaterEqual(elapsed, 4.5)
            self.assertLess(elapsed, 8.0)
