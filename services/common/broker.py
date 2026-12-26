"""Kafka producer/consumer wrappers plus in-memory twins with the same semantics
(partitioned log, per-group committed offsets) for tests and the exactly-once proof."""
from __future__ import annotations

import threading
from collections import defaultdict
from dataclasses import dataclass

from trialrun_sdk.murmur3 import murmur3_32


class Backpressure(Exception):
    """The pipeline is full; the client should retry later (HTTP 429)."""


@dataclass
class Message:
    partition: int
    offset: int
    key: bytes
    value: bytes


# ------------------------------------------------------------------ in-memory
class MemoryBroker:
    def __init__(self, partitions: int = 6, capacity: int | None = None):
        self.partitions = partitions
        self.log: list[list[Message]] = [[] for _ in range(partitions)]
        self.committed: dict[str, list[int]] = defaultdict(lambda: [0] * partitions)
        self.capacity = capacity
        self._lock = threading.Lock()

    def produce_many(self, records: list[tuple[bytes, bytes]]) -> None:
        with self._lock:
            if self.capacity is not None and self.size() + len(records) > self.capacity:
                raise Backpressure("broker full")
            for key, value in records:
                p = murmur3_32(key) % self.partitions
                self.log[p].append(Message(p, len(self.log[p]), key, value))

    def size(self) -> int:
        return sum(len(p) for p in self.log)

    def lag(self, group: str) -> int:
        return sum(len(self.log[p]) - self.committed[group][p] for p in range(self.partitions))


class MemorySource:
    """A consumer-group member: starts from the group's committed offsets, like Kafka after a restart."""

    def __init__(self, broker: MemoryBroker, group: str = "trialrun-clickhouse"):
        self.broker = broker
        self.group = group
        self.positions = list(broker.committed[group])

    def poll_batch(self, max_messages: int, timeout: float = 0.0) -> list[Message]:
        out: list[Message] = []
        progressed = True
        while len(out) < max_messages and progressed:
            progressed = False
            for p in range(self.broker.partitions):
                if self.positions[p] < len(self.broker.log[p]) and len(out) < max_messages:
                    out.append(self.broker.log[p][self.positions[p]])
                    self.positions[p] += 1
                    progressed = True
        return out

    def commit(self) -> None:
        self.broker.committed[self.group] = list(self.positions)


class MemoryProducer:
    def __init__(self, broker: MemoryBroker):
        self.broker = broker

    def send(self, records: list[tuple[bytes, bytes]]) -> None:
        self.broker.produce_many(records)

    def pending(self) -> int:
        return 0


# ---------------------------------------------------------------------- Kafka
class KafkaProducer:  # pragma: no cover - needs a broker
    def __init__(self, bootstrap: str, topic: str, max_pending: int = 500_000):
        from confluent_kafka import Producer
        self.topic = topic
        self.max_pending = max_pending
        self.p = Producer({"bootstrap.servers": bootstrap, "linger.ms": 20, "compression.type": "lz4",
                           "batch.num.messages": 10_000, "queue.buffering.max.messages": max_pending,
                           "enable.idempotence": True, "acks": "all"})
        self.failed = 0
        self._stop = threading.Event()
        threading.Thread(target=self._poll, daemon=True).start()

    def _poll(self) -> None:
        while not self._stop.is_set():
            self.p.poll(0.1)

    def _on_delivery(self, err, _msg) -> None:
        if err is not None:
            self.failed += 1

    def pending(self) -> int:
        return len(self.p)

    def send(self, records: list[tuple[bytes, bytes]]) -> None:
        if len(self.p) + len(records) > self.max_pending:
            raise Backpressure("producer queue full")
        for key, value in records:
            try:
                self.p.produce(self.topic, value, key=key, on_delivery=self._on_delivery)
            except BufferError as exc:
                # Part of the batch may be queued: the client retries the whole batch with the
                # same event ids, and storage dedupes them.
                raise Backpressure("producer queue full") from exc

    def close(self) -> None:
        self._stop.set()
        self.p.flush(10)


class KafkaSource:  # pragma: no cover - needs a broker
    def __init__(self, bootstrap: str, topic: str, group: str = "trialrun-clickhouse"):
        from confluent_kafka import Consumer
        self.topic = topic
        self.c = Consumer({"bootstrap.servers": bootstrap, "group.id": group, "enable.auto.commit": False,
                           "auto.offset.reset": "earliest", "max.poll.interval.ms": 300_000,
                           "fetch.min.bytes": 1, "queued.max.messages.kbytes": 262_144})
        self.c.subscribe([topic])

    def poll_batch(self, max_messages: int, timeout: float = 1.0) -> list[Message]:
        out = []
        for m in self.c.consume(num_messages=max_messages, timeout=timeout):
            if m.error() is None:
                out.append(Message(m.partition(), m.offset(), m.key() or b"", m.value()))
        return out

    def commit(self) -> None:
        self.c.commit(asynchronous=False)

    def lag(self) -> int | None:
        """Messages not yet consumed. None while a partition has no position yet (right after
        a restart): counting from the low watermark would report the whole topic as lag."""
        total = 0
        for tp in self.c.assignment():
            _lo, hi = self.c.get_watermark_offsets(tp, timeout=1.0, cached=True)
            pos = self.c.position([tp])[0].offset
            if pos < 0:
                return None
            total += max(0, hi - pos)
        return total
