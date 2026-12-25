"""Read a topic up to its current end, resuming from the group's committed offsets.

Partitions are assigned explicitly (one consumer per group in slice 1), so there is no
rebalance wait; the group id is used only to store and find committed offsets.
"""
import time

from confluent_kafka import Consumer, KafkaException, TopicPartition

from . import common


class TopicReader:
    def __init__(self, topic, group):
        self.topic = topic
        self.consumer = Consumer({
            "bootstrap.servers": common.BOOTSTRAP, "group.id": group, "enable.auto.commit": False,
            "auto.offset.reset": "earliest", "broker.address.family": "v4",
        })
        # Asking an assigned consumer for watermarks costs about a second per call; a bare one answers in ms.
        self.meta = Consumer({"bootstrap.servers": common.BOOTSTRAP, "group.id": group + "-meta",
                              "enable.auto.commit": False, "broker.address.family": "v4"})
        parts = [TopicPartition(topic, p) for p in range(common.PARTITIONS)]
        committed = self._committed(parts)
        self.next = {tp.partition: (tp.offset if tp.offset >= 0 else 0) for tp in committed}
        self.consumer.assign([TopicPartition(topic, p, self.next[p]) for p in self.next])

    def _committed(self, parts):
        """A freshly started broker may not serve group offsets for a few seconds (NOT_COORDINATOR)."""
        end = time.time() + 60
        while True:
            try:
                return self.consumer.committed(parts, timeout=10)
            except KafkaException as e:
                if time.time() > end:
                    raise
                time.sleep(1)

    def behind(self):
        for p, nxt in self.next.items():
            _, high = self.meta.get_watermark_offsets(TopicPartition(self.topic, p), timeout=5)
            if nxt < high:
                return True
        return False

    def drain(self, handler, commit=True):
        """Handle every record up to the current end. Returns how many were handled."""
        n = 0
        while self.behind():
            msg = self.consumer.poll(0.5)
            if msg is None:
                continue
            if msg.error():
                raise RuntimeError(msg.error())
            handler(msg)
            self.next[msg.partition()] = msg.offset() + 1
            n += 1
            if commit:
                self.consumer.commit(offsets=[TopicPartition(self.topic, msg.partition(), msg.offset() + 1)],
                                     asynchronous=False)
        return n

    def close(self):
        self.consumer.close()
        self.meta.close()
