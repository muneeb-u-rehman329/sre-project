"""Stats service: computes every running experiment every 5 minutes, and at once
when asked on the ``trialrun:compute`` Redis channel (experiment stopped, demo)."""
from __future__ import annotations

import json
import logging
import threading
import time

from prometheus_client import Counter, Gauge, Histogram, start_http_server

from ..common import bus
from ..common.db import Database
from ..common.eventstore import clickhouse_store_from_settings
from ..common.publisher import RemotePublisher
from ..common.settings import get_settings
from .compute import Computer

log = logging.getLogger("trialrun.stats.main")
RUNS = Counter("trialrun_stats_computations_total", "Experiment computations", ["outcome"])
DURATION = Histogram("trialrun_stats_computation_seconds", "Time per experiment computation")
SRM = Gauge("trialrun_stats_srm_detected", "1 if the experiment has SRM", ["experiment"])
SRM_P = Gauge("trialrun_stats_srm_p_value", "Latest SRM p-value", ["experiment"])


def run_once(computer: Computer, ids: list[int] | None = None) -> None:
    for eid in ids if ids is not None else computer.due_experiments():
        t0 = time.time()
        try:
            out = computer.compute(eid)
            RUNS.labels("ok").inc()
            SRM.labels(str(eid)).set(0 if out.srm.get("ok", True) else 1)
            if out.srm.get("pValue") is not None:
                SRM_P.labels(str(eid)).set(out.srm["pValue"])
            log.info("experiment %s: decision=%s actions=%s", eid, out.decision, out.actions)
        except Exception:
            RUNS.labels("error").inc()
            log.exception("computation failed for experiment %s", eid)
        DURATION.observe(time.time() - t0)


def listen_for_requests(computer: Computer, redis_url: str, lock: threading.Lock) -> None:
    import redis
    while True:
        try:
            r = redis.Redis.from_url(redis_url)
            ps = r.pubsub()
            ps.subscribe(bus.COMPUTE_CHANNEL)
            for msg in ps.listen():
                if msg.get("type") != "message":
                    continue
                eid = int(json.loads(msg["data"])["experiment_id"])
                with lock:
                    run_once(computer, [eid])
        except Exception as exc:
            log.warning("compute listener error: %s; retrying", exc)
            time.sleep(2)


def main() -> None:  # pragma: no cover - container entry point
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = get_settings()
    import redis
    db = Database(settings.worker_database_url)
    # No private key here: config changes (auto-stop, bandit) are signed by the management API.
    publisher = RemotePublisher(redis.Redis.from_url(settings.redis_url))
    computer = Computer(db, clickhouse_store_from_settings(settings), publisher)
    start_http_server(9101)
    lock = threading.Lock()
    threading.Thread(target=listen_for_requests, args=(computer, settings.redis_url, lock), daemon=True).start()
    while True:
        with lock:
            run_once(computer)
        time.sleep(settings.compute_interval_s)


if __name__ == "__main__":
    main()
