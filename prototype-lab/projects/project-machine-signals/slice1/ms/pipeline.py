"""The whole path, driven step by step: evaluator, relay, notifier. Also the live loop for latency runs."""
import threading
import time

from .evaluator import Evaluator
from .notifier import Notifier
from .relay import Relay


class Pipeline:
    def __init__(self):
        self.evaluator = Evaluator()
        self.relay = Relay()
        self.notifier = Notifier()

    def drain(self, dispatch=True, commit=True):
        """Run until nothing is left to do. dispatch=False holds back relay and notifier."""
        for _ in range(100):
            n = self.evaluator.drain(commit=commit)
            m = (self.relay.drain() + self.notifier.drain()) if dispatch else 0
            if n + m == 0:
                return
        raise RuntimeError("pipeline did not settle")

    def restart_evaluator(self):
        """A new evaluator instance resumes from the group's committed offsets."""
        self.evaluator.close()
        self.evaluator = Evaluator()

    def serve(self, stop: threading.Event, idle=0.02):
        """Continuous mode for real-speed runs: each stage in its own thread."""
        def loop(fn):
            while not stop.is_set():
                if fn() == 0:
                    time.sleep(idle)
        threads = [threading.Thread(target=loop, args=(f,), daemon=True)
                   for f in (self.evaluator.drain, self.relay.drain, self.notifier.drain)]
        for t in threads:
            t.start()
        return threads

    def close(self):
        for x in (self.evaluator, self.relay, self.notifier):
            x.close()
