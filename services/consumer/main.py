"""Consumer entry point: one member of the ``trialrun-clickhouse`` consumer group."""
from __future__ import annotations

import logging
import sys
import time

from prometheus_client import start_http_server

from ..common.broker import KafkaSource
from ..common.eventstore import clickhouse_store_from_settings
from ..common.settings import get_settings
from .worker import LAG_EVENTS, BatchWorker

log = logging.getLogger("trialrun.consumer.main")


def main() -> None:  # pragma: no cover - container entry point
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    s = get_settings()
    start_http_server(9100)
    store = clickhouse_store_from_settings(s)
    source = KafkaSource(s.kafka_bootstrap, s.kafka_topic)
    worker = BatchWorker(source, store, batch_size=10_000, timeout=1.0)
    last_lag = 0.0
    while True:
        try:
            worker.run_once()
        except Exception:
            # Do not commit; exit so the container restarts from the last committed offset.
            log.exception("insert failed; exiting without commit")
            sys.exit(1)
        if time.time() - last_lag > 5:
            try:
                lag = source.lag()
                if lag is not None:
                    LAG_EVENTS.set(lag)
            except Exception:
                pass
            last_lag = time.time()


if __name__ == "__main__":
    main()
