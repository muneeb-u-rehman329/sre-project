"""The Live data page's queries, on embedded ClickHouse (the production SQL)."""
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from services.common.livedata import LiveData
from tests.conftest import make_event

pytestmark = pytest.mark.clickhouse


def now_dt():
    return datetime.fromtimestamp(time.time(), tz=timezone.utc)


def visit(user, t, exps=(), ctx=None, **values):
    ctx = ctx or {"platform": "web", "country": "PK", "sdk_version": "2.4.0"}
    out = [make_event(user, "exposure", exp, t, variant=variant, **ctx) for exp, variant in exps]
    out.append(make_event(user, "metric", "session", t, value=1, **ctx))
    for name, value in values.items():
        out.append(make_event(user, "metric", name, t + timedelta(milliseconds=5), value=value, **ctx))
    return out


@pytest.fixture
def live(chdb_store):
    return LiveData(chdb_store.x), chdb_store


def test_rates_count_arrivals_per_second_and_skip_the_filling_seconds(live):
    data, store = live
    now = now_dt()
    events = []
    for i in range(30):   # 30 visits 10 s ago: 30 exposures + 30 sessions + 30 clicks
        events += visit(f"u-{i}", now - timedelta(seconds=10), [("exp-a", "control")], click=1)
    events += visit("u-99", now - timedelta(milliseconds=200), click=1)   # still filling: left out
    store.insert([dict(e, ingest_time=e["event_time"]) for e in events])
    r = data.rates(1, "prod", ["exp-a"], now_ms=int(now.timestamp() * 1000))
    assert len(r["series"]) == 24 and r["bucketSeconds"] == 5     # 2 minutes in 5-second buckets
    assert sum(p["exposure"] for p in r["series"]) * 5 == pytest.approx(30)   # values are events/s
    assert sum(p["metric"] for p in r["series"]) * 5 == pytest.approx(60)
    assert r["perSecond"]["total"] == pytest.approx(90 / 60)
    assert {(x["type"], x["name"]) for x in r["byName"]} == {("exposure", "exp-a"), ("metric", "session"),
                                                             ("metric", "click")}


def test_exposures_of_other_teams_experiments_are_hidden(live):
    data, store = live
    now = now_dt()
    store.insert(visit("u-1", now - timedelta(seconds=5), [("mine", "treatment"), ("theirs", "control")]))
    names = {(e["type"], e["name"]) for e in data.recent(1, "prod", ["mine"])}
    assert names == {("exposure", "mine"), ("metric", "session")}
    r = data.rates(1, "prod", ["mine"], lag_s=0, now_ms=int(time.time() * 1000) + 1000)
    assert sum(p["exposure"] for p in r["series"]) * 5 == pytest.approx(1)


def test_population_counts_each_user_once_and_breaks_down_traits(live):
    data, store = live
    now = now_dt()
    events = []
    for i in range(10):
        ctx = {"platform": "ios" if i < 3 else "web", "country": "PK", "sdk_version": "2.3.1"}
        events += visit(f"u-{i}", now - timedelta(minutes=2), ctx=ctx)
        events += visit(f"u-{i}", now - timedelta(minutes=1), ctx=ctx)        # a second visit
    events += visit("u-old", now - timedelta(days=3))                         # history only
    events.append(make_event("_seed", "metric", "_history_complete", now))    # internal marker
    store.insert(events)
    pop = data.population(1, "prod", [])
    assert pop["users"] == 11 and pop["activeLastHour"] == 10 and pop["activeLast5Min"] == 10
    assert pop["eventsStored"] == 21
    assert {s["value"]: s["users"] for s in pop["segments"]["platform"]} == {"web": 7, "ios": 3}
    assert pop["segments"]["sdkVersion"] == [{"value": "2.3.1", "users": 10}]


def test_recent_returns_newest_first_once_per_event_id_with_filters(live):
    data, store = live
    now = now_dt()
    first = visit("u-1", now - timedelta(seconds=30), purchase=40.0)
    second = visit("u-2", now - timedelta(seconds=10), click=1)
    retry = [dict(e, ingest_time=e["ingest_time"] + timedelta(seconds=3)) for e in second]  # batch sent twice
    store.insert(first + second + retry)
    rows = data.recent(1, "prod", [], limit=10)
    assert [r["userId"] for r in rows] == ["u-2", "u-2", "u-1", "u-1"]
    assert len({r["eventId"] for r in rows}) == len(rows)
    buys = data.recent(1, "prod", [], name="purchase")
    assert len(buys) == 1 and buys[0]["value"] == 40.0
    assert [r["userId"] for r in data.recent(1, "prod", [], user_id="u-1")] == ["u-1", "u-1"]


def test_user_view_dedupes_and_assigns_the_first_exposure(live):
    data, store = live
    t = now_dt() - timedelta(hours=1)
    ctx = {"platform": "android", "country": "DE", "sdk_version": "2.4.0"}
    events = visit("u-42", t, [("exp-a", "treatment")], ctx=ctx, purchase=30.0)
    events += visit("u-42", t + timedelta(minutes=5), [("exp-a", "treatment")], ctx=ctx, purchase=20.0)
    late = make_event("u-42", "metric", "click", t - timedelta(hours=60), t, value=1, **ctx)
    dupe = dict(events[1], ingest_time=events[1]["ingest_time"] + timedelta(seconds=9))
    store.insert(events + [late])
    store.insert([dupe])     # a retry arrives in a later batch (one batch is deduped on insert)
    u = data.user(1, "prod", ["exp-a"], "u-42")
    assert u["found"] and u["traits"] == {"platform": "android", "country": "DE", "sdkVersion": "2.4.0"}
    assert u["events"] == 7 and u["duplicateCopies"] == 1 and u["lateEvents"] == 1 and u["visits"] == 2
    assert u["experiments"] == [{"experiment": "exp-a", "variant": "treatment",
                                 "firstExposureMs": int(t.timestamp() * 1000), "exposures": 2}]
    buys = next(x for x in u["totals"] if x["name"] == "purchase")
    assert buys["count"] == 2 and buys["sum"] == 50.0
    assert u["timeline"][0]["eventTimeMs"] >= u["timeline"][-1]["eventTimeMs"]
    assert data.user(1, "prod", ["exp-a"], "u-nobody") == {"userId": "u-nobody", "found": False}


def test_api_endpoints(platform, chdb_store):
    from tests.conftest import DOC_EXPERIMENT, seed_basics
    c, h = platform.client, platform.h("growth/mgmt-prod")
    assert c.get("/api/live/summary", headers=h).status_code == 503       # in-memory store: no SQL
    platform.domain.event_store = chdb_store
    seed_basics(platform)
    assert c.post("/api/experiments", json=DOC_EXPERIMENT, headers=h).status_code == 201
    chdb_store.insert(visit("u-7", now_dt() - timedelta(seconds=20), [("checkout-v2", "control")], click=1))
    s = c.get("/api/live/summary", headers=h).json()
    assert s["population"]["users"] == 1 and s["experiments"][0]["key"] == "checkout-v2"
    ev = c.get("/api/live/events", params={"type": "exposure"}, headers=h).json()
    assert [e["name"] for e in ev] == ["checkout-v2"]
    assert c.get("/api/live/users/u-7", headers=h).json()["experiments"][0]["variant"] == "control"
    # the payments team sees the shared metric events but not growth's exposures
    pay = platform.h("payments/mgmt-prod")
    assert c.get("/api/live/events", params={"type": "exposure"}, headers=pay).json() == []
    assert c.get("/api/live/users/u-7", headers=pay).json()["experiments"] == []
    assert c.get("/api/live/events", params={"type": "bogus"}, headers=h).status_code == 422
    staging = platform.h("growth/mgmt-staging")
    assert c.get("/api/live/summary", headers=staging).status_code == 403   # key scoped to staging
