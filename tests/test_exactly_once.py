"""Design doc 5.4 proof: a known event set delivered (a) cleanly and in order, and
(b) with 20% duplicates, shuffled order, 5% late arrivals, events beyond the late
limit, and the consumer killed mid-batch, must give identical results."""
import random
import tempfile
from datetime import timedelta

import orjson
import pytest

from services.common.broker import MemoryBroker, MemorySource
from services.common.eventstore import ChdbExecutor, ClickHouseEventStore, MemoryEventStore, to_ms
from services.consumer.worker import BatchWorker
from services.stats_service.compute import Computer
from tests.helpers import generate, to_rows
from tests.test_stats_service import behaviour, config, start


def records(rows):
    out = []
    for r in rows:
        d = dict(r, event_time=to_ms(r["event_time"]), ingest_time=to_ms(r["ingest_time"]))
        out.append((d["user_id"].encode(), orjson.dumps(d)))
    return out


class CrashOnce:
    """Inserts half of a batch, then dies before the offset commit (consumer killed mid-batch)."""

    def __init__(self, inner):
        self.inner = inner
        self.crashed = False

    def insert(self, rows):
        if not self.crashed and len(rows) > 100:
            self.inner.insert(rows[: len(rows) // 2])
            self.crashed = True
            raise RuntimeError("consumer killed mid-batch")
        self.inner.insert(rows)


def make_store(kind):
    if kind == "memory":
        return MemoryEventStore(), None
    ex = ChdbExecutor(tempfile.mkdtemp(prefix="trialrun-eo-"))
    store = ClickHouseEventStore(ex)
    store.ensure_schema()
    return store, ex


def deliver_clean(store, rows):
    broker = MemoryBroker()
    broker.produce_many(records(rows))
    BatchWorker(MemorySource(broker), store, batch_size=2000).drain()


def deliver_messy(store, rows, seed=7):
    rng = random.Random(seed)
    messy = []
    for r in rows:
        r = dict(r)
        if rng.random() < 0.05:  # late arrival (phone back online), inside the 48 h limit
            r["ingest_time"] = r["event_time"] + timedelta(hours=rng.uniform(6, 40))
        messy.append(r)
    dupes = [dict(r, ingest_time=r["ingest_time"] + timedelta(seconds=rng.uniform(1, 200_000)))
             for r in rng.sample(messy, len(messy) // 5)]  # SDK retries: same event id
    too_late = [dict(r, event_id=f"{rng.getrandbits(128):032x}", ingest_time=r["event_time"] + timedelta(hours=60))
                for r in rng.sample([x for x in messy if x["name"] == "purchase"], 50)]
    allrows = messy + dupes + too_late
    rng.shuffle(allrows)
    broker = MemoryBroker()
    broker.produce_many(records(allrows))
    crashing = CrashOnce(store)
    with pytest.raises(RuntimeError):
        BatchWorker(MemorySource(broker), crashing, batch_size=2000).drain()
    assert broker.lag("trialrun-clickhouse") > 0          # the batch was not committed
    BatchWorker(MemorySource(broker), crashing, batch_size=2000).drain()  # restart from the committed offset
    assert broker.lag("trialrun-clickhouse") == 0
    return len(dupes), len(too_late)


def comparable(outcome):
    return [(m["metric"], m["variantKey"], m["n"], m["mean"], m["variance"], m.get("effect"), m.get("pValue"),
             m.get("ciLow"), m.get("ciHigh")) for m in outcome.metrics], outcome.srm["observed"]


@pytest.mark.parametrize("kind", ["memory", pytest.param("clickhouse", marks=pytest.mark.clickhouse)])
def test_exactly_once_results_identical(platform, kind):
    eid, t0 = start(platform, guardrails=[], secondaryMetrics=["revenue", "clicks"])
    events = generate(config(platform), "new-checkout", 4000,
                      behaviour({"control": 0.1, "treatment": 0.12}, {"control": 900, "treatment": 900}),
                      start=t0 + timedelta(seconds=1))
    rows = to_rows(events)
    results = {}
    for mode in ("clean", "messy"):
        store, ex = make_store(kind)
        if mode == "clean":
            deliver_clean(store, rows)
        else:
            n_dupes, n_late = deliver_messy(store, rows)
        out = Computer(platform.db, store, None, bayes_draws=2000, seed=1).compute(eid, persist=False)
        results[mode] = (comparable(out), out.data_quality)
        if ex is not None:
            ex.close()
    assert results["clean"][0] == results["messy"][0]
    assert results["messy"][1]["lateExcluded"] == n_late and results["clean"][1]["lateExcluded"] == 0
    assert n_dupes > 0.15 * len(rows)
