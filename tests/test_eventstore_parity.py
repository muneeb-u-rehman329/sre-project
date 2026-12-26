"""The in-memory twin and the real ClickHouse SQL (embedded chdb) agree exactly."""
import random
from datetime import timedelta

import pytest

from services.common.eventstore import ExperimentQuery, MemoryEventStore, MetricSpec
from tests.conftest import T0, make_event

pytestmark = pytest.mark.clickhouse


def random_events(seed=1, users=400):
    rng = random.Random(seed)
    events = []
    for u in range(users):
        uid = f"u{u}"
        variant = rng.choice(["control", "treatment"])
        first = T0 + timedelta(hours=rng.uniform(0, 72))
        ctx = {"platform": rng.choice(["web", "ios"]), "country": rng.choice(["PK", "US"]),
               "sdk_version": rng.choice(["2.4.0", "2.3.1"])}
        for _ in range(rng.randint(1, 3)):
            lag = rng.choice([1, 1, 1, 3600 * 30, 3600 * 60])  # some late, some too late
            t = first + timedelta(minutes=rng.uniform(0, 600))
            events.append(make_event(uid, "exposure", "exp-a", t, t + timedelta(seconds=lag),
                                     variant=variant, **ctx))
        for _ in range(rng.randint(0, 5)):
            t = first + timedelta(hours=rng.uniform(-24 * 10, 24 * 6))
            lag = rng.choice([1, 2, 3600 * 50])
            name = rng.choice(["purchase", "purchase", "session"])
            events.append(make_event(uid, "metric", name, t, t + timedelta(seconds=lag),
                                     value=round(rng.uniform(1, 100), 2)))
    dupes = [dict(e, ingest_time=e["ingest_time"] + timedelta(hours=rng.uniform(0, 80)))
             for e in rng.sample(events, len(events) // 5)]
    allev = events + dupes
    rng.shuffle(allev)
    return allev


@pytest.mark.parametrize("window_hours,pre_days,cutoff_h", [(0, 0, None), (48, 7, None), (24, 3, 70)])
def test_memory_and_clickhouse_agree(chdb_store, window_hours, pre_days, cutoff_h):
    events = random_events()
    mem = MemoryEventStore()
    mem.insert(events)
    for i in range(0, len(events), 500):
        chdb_store.insert(events[i:i + 500])
    q = ExperimentQuery(1, "prod", "exp-a", start=T0, end=T0 + timedelta(days=5),
                        cutoff=T0 + timedelta(hours=cutoff_h) if cutoff_h else None,
                        late_limit_hours=48, pre_period_days=pre_days)
    m = MetricSpec("revenue_per_session", "RATIO", "purchase", window_hours, "session")
    assert mem.exposure_counts(q) == chdb_store.exposure_counts(q)
    assert mem.exposure_segments(q) == chdb_store.exposure_segments(q)
    rows_mem, rows_ch = mem.user_rows(q, m), chdb_store.user_rows(q, m)
    assert len(rows_mem) > 100
    assert [(r.variant, r.user_id, r.value_count, r.pre_count, r.den_count) for r in rows_mem] == \
           [(r.variant, r.user_id, r.value_count, r.pre_count, r.den_count) for r in rows_ch]
    for a, b in zip(rows_mem, rows_ch):
        assert a.value_sum == pytest.approx(b.value_sum) and a.pre_sum == pytest.approx(b.pre_sum)
    dq_m, dq_c = mem.data_quality(q, ["purchase", "session"]), chdb_store.data_quality(q, ["purchase", "session"])
    assert dq_m == dq_c and dq_m["lateExcluded"] > 0


def test_duplicates_keep_earliest_arrival_so_retries_never_become_late(chdb_store):
    e = make_event("u1", "exposure", "exp-a", T0, T0 + timedelta(seconds=1), variant="control")
    retry = dict(e, ingest_time=T0 + timedelta(hours=100))  # same id, re-sent days later
    chdb_store.insert([e])
    chdb_store.insert([retry])
    q = ExperimentQuery(1, "prod", "exp-a", start=T0 - timedelta(hours=1), late_limit_hours=48)
    assert chdb_store.exposure_counts(q) == {"control": 1}
    chdb_store.x.command("OPTIMIZE TABLE events FINAL")  # force the merge: same answer
    assert chdb_store.exposure_counts(q) == {"control": 1}
    assert chdb_store.assignment(1, "prod", "exp-a", "u1")["variant"] == "control"
