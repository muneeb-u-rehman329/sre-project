"""Kafka -> ClickHouse batch writer.

At-least-once consumption + idempotent storage = exactly-once results:
offsets are committed only after a successful insert. After a crash the
last batch is delivered again and re-inserted; ReplacingMergeTree + FINAL
(dedupe by event_id) makes that harmless.
"""
from __future__ import annotations

import logging
import time

import orjson
from prometheus_client import Counter, Gauge, Histogram

log = logging.getLogger("trialrun.consumer")
INSERTED = Counter("trialrun_consumer_events_inserted_total", "Rows inserted into ClickHouse")
BATCHES = Counter("trialrun_consumer_batches_total", "Batches inserted")
POISON = Counter("trialrun_consumer_poison_total", "Unparseable messages skipped")
INSERT_SECONDS = Histogram("trialrun_consumer_insert_seconds", "ClickHouse insert time per batch",
                           buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2, 5))
LAG_SECONDS = Gauge("trialrun_consumer_lag_seconds", "Now minus ingest time of the newest inserted event")
LAG_EVENTS = Gauge("trialrun_consumer_lag_events", "Messages in Kafka not yet committed")


def parse(value: bytes) -> dict:
    d = orjson.loads(value)
    for k in ("event_id", "org_id", "environment", "user_id", "type", "name", "event_time", "ingest_time"):
        if k not in d:
            raise ValueError(f"missing {k}")
    return d


class BatchWorker:
    def __init__(self, source, store, batch_size: int = 10_000, timeout: float = 1.0):
        self.source = source
        self.store = store
        self.batch_size = batch_size
        self.timeout = timeout

    def run_once(self) -> int:
        msgs = self.source.poll_batch(self.batch_size, self.timeout)
        if not msgs:
            return 0
        rows = []
        for m in msgs:
            try:
                rows.append(parse(m.value))
            except Exception:
                POISON.inc()
                log.warning("skipping unparseable message p%s@%s", m.partition, m.offset)
        if rows:
            t0 = time.time()
            self.store.insert(rows)  # raises -> no commit -> redelivered after restart
            INSERT_SECONDS.observe(time.time() - t0)
            LAG_SECONDS.set(max(0.0, time.time() - max(r["ingest_time"] for r in rows) / 1000))
        self.source.commit()
        INSERTED.inc(len(rows))
        BATCHES.inc()
        return len(rows)

    def drain(self) -> int:
        total = 0
        while True:
            n = self.run_once()
            if n == 0:
                return total
            total += n
