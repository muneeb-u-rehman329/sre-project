"""Seed the demo (design doc 9, step 1): metrics, flags, 4 layers, 10 experiments
with 2-3 variants each, all started; a gated rollout schedule; a flag in another
team and environment (isolation); and 14 days of pre-period history so CUPED has
something to work with.

Talks to the management API over HTTP with a MANAGEMENT key, like any client.
Idempotent: existing metrics, flags and experiments are left alone.

    python tools/seed.py --api http://localhost:8080 --keys /run/demo/keys.json
"""
from __future__ import annotations

import argparse
import json
import logging
import random
import sys
import time
import uuid
from datetime import datetime, timedelta, timezone

import httpx

sys.path.insert(0, ".")
from loadgen import model  # noqa: E402

log = logging.getLogger("trialrun.seed")

METRICS = [
    {"key": "purchase_conversion", "name": "Purchase conversion", "kind": "CONVERSION", "eventName": "purchase"},
    {"key": "revenue", "name": "Revenue per user", "kind": "SUM", "eventName": "purchase"},
    {"key": "revenue_per_session", "name": "Revenue per session", "kind": "RATIO", "eventName": "purchase",
     "denominatorEvent": "session"},
    {"key": "clicks", "name": "Clicks per user", "kind": "COUNT", "eventName": "click"},
    {"key": "searches", "name": "Searches per user", "kind": "COUNT", "eventName": "search"},
    {"key": "signup_conversion", "name": "Signup conversion", "kind": "CONVERSION", "eventName": "signup"},
    {"key": "page_load_ms", "name": "Page load time (ms)", "kind": "MEAN", "eventName": "page_load",
     "direction": "decrease"},
    {"key": "errors", "name": "Errors per user", "kind": "COUNT", "eventName": "error", "direction": "decrease"},
]

PAGE_LOAD_GUARD = {"metric": "page_load_ms", "maxRelativeDrop": 0.05, "minSamples": 1000, "action": "AUTO_STOP"}
ERROR_GUARD = {"metric": "errors", "maxRelativeDrop": 0.20, "minSamples": 1000, "action": "ALERT"}


def two(treatment: str = "treatment") -> list[dict]:
    return [{"key": "control", "allocationBp": 5000, "isControl": True}, {"key": treatment, "allocationBp": 5000}]


def three(a: str, b: str) -> list[dict]:
    return [{"key": "control", "allocationBp": 3400, "isControl": True},
            {"key": a, "allocationBp": 3300}, {"key": b, "allocationBp": 3300}]


# Order matters: the 7th experiment (onboarding-tour) is the SRM-injection target.
EXPERIMENTS = [
    {"key": "checkout-v2", "flag": "new-checkout", "layer": "checkout", "trafficPct": 40, "variants": two(),
     "hypothesis": "A one-page checkout raises purchase conversion.",
     "primaryMetric": "purchase_conversion", "secondaryMetrics": ["revenue", "revenue_per_session"],
     "guardrails": [PAGE_LOAD_GUARD], "test": {"type": "sequential", "alpha": 0.05, "cuped": True, "mde": 0.05}},
    {"key": "one-click-pay", "flag": "one-click-pay", "layer": "checkout", "trafficPct": 30,
     "variants": three("apple-pay", "card-first"), "hypothesis": "Showing a wallet first speeds up payment.",
     "primaryMetric": "purchase_conversion", "secondaryMetrics": ["revenue"],
     "test": {"type": "fixed", "alpha": 0.05, "cuped": True, "plannedSampleSize": 60000}},
    {"key": "checkout-widget", "flag": "checkout-widget", "layer": "checkout", "trafficPct": 30, "variants": two(),
     "hypothesis": "A recommendations widget on checkout adds revenue (it is slow: expect an auto-stop).",
     "primaryMetric": "purchase_conversion", "guardrails": [dict(PAGE_LOAD_GUARD, minSamples=500)],
     "test": {"type": "sequential", "alpha": 0.05, "cuped": True}},
    {"key": "search-ranking-ml", "flag": "search-ranking", "layer": "search", "trafficPct": 50, "variants": two(),
     "hypothesis": "Learned ranking increases result clicks.", "primaryMetric": "clicks",
     "secondaryMetrics": ["searches"], "guardrails": [ERROR_GUARD],
     "test": {"type": "sequential", "alpha": 0.05, "cuped": True, "mde": 0.03}},
    {"key": "search-autocomplete", "flag": "search-autocomplete", "layer": "search", "trafficPct": 30,
     "variants": two(), "hypothesis": "Autocomplete increases searches (the true effect is zero).",
     "primaryMetric": "searches", "test": {"type": "sequential", "alpha": 0.05, "cuped": True}},
    {"key": "search-filters", "flag": "search-filters", "layer": "search", "trafficPct": 20,
     "variants": three("chips", "sidebar"), "hypothesis": "Filter chips beat a sidebar.",
     "primaryMetric": "clicks", "secondaryMetrics": ["searches"],
     "test": {"type": "sequential", "alpha": 0.05, "cuped": True, "correction": "bh"}},
    {"key": "onboarding-tour", "flag": "onboarding-tour", "layer": "onboarding", "trafficPct": 60,
     "variants": two(), "hypothesis": "A guided tour raises signups.", "primaryMetric": "signup_conversion",
     "secondaryMetrics": ["clicks"], "test": {"type": "sequential", "alpha": 0.05, "cuped": True}},
    {"key": "signup-copy", "flag": "signup-copy", "layer": "onboarding", "trafficPct": 40, "variants": two("v2"),
     "hypothesis": "Benefit-led copy raises signups.", "primaryMetric": "signup_conversion",
     "test": {"type": "sequential", "alpha": 0.05, "cuped": False}},
    {"key": "pricing-bandit", "flag": "pricing-layout", "layer": "pricing", "trafficPct": 50, "mode": "bandit",
     "variants": three("annual-first", "monthly-first"), "stickyHours": 24,
     "hypothesis": "Send traffic to the pricing layout that converts best.",
     "primaryMetric": "purchase_conversion", "test": {"type": "sequential", "alpha": 0.05, "cuped": False}},
    {"key": "annual-discount", "flag": "annual-discount", "layer": "pricing", "trafficPct": 50, "variants": two(),
     "hypothesis": "An annual-plan discount raises revenue per user.", "primaryMetric": "revenue",
     "secondaryMetrics": ["purchase_conversion"], "guardrails": [ERROR_GUARD],
     "test": {"type": "sequential", "alpha": 0.05, "cuped": True, "mde": 0.05}},
]

STRING_FLAGS = {"one-click-pay": "control", "search-filters": "control", "pricing-layout": "control"}


class Api:
    def __init__(self, base: str, key: str):
        self.c = httpx.Client(base_url=base.rstrip("/"), headers={"Authorization": f"Bearer {key}"}, timeout=60)

    def call(self, method: str, path: str, ok=(200, 201), **kw):
        for attempt in range(60):
            try:
                r = self.c.request(method, path, **kw)
            except httpx.TransportError as exc:
                log.info("waiting for the management API (%s)", exc)
                time.sleep(2)
                continue
            if r.status_code in (502, 503, 504):
                time.sleep(2)
                continue
            if r.status_code in ok or r.status_code == 409:
                return r
            raise SystemExit(f"{method} {path} -> {r.status_code}: {r.text}")
        raise SystemExit("management API did not come up")


def seed_config(api: Api, env: str = "prod") -> None:
    have = {m["key"] for m in api.call("GET", f"/api/metrics?environment={env}").json()}
    for m in METRICS:
        if m["key"] not in have:
            api.call("POST", "/api/metrics", json={**m, "environment": env})
    flags = {f["key"] for f in api.call("GET", f"/api/flags?environment={env}").json()}
    for e in EXPERIMENTS:
        if e["flag"] not in flags:
            api.call("POST", "/api/flags", json={"key": e["flag"], "environment": env,
                                                 "description": f"Flag behind experiment {e['key']}",
                                                 "defaultValue": STRING_FLAGS.get(e["flag"], False)})
    if "dark-mode" not in flags:
        api.call("POST", "/api/flags", json={"key": "dark-mode", "environment": env, "defaultValue": False,
                                             "description": "Gradual rollout demo"})
        api.call("POST", "/api/rollouts", json={
            "flag": "dark-mode", "environment": env, "value": True, "gated": True,
            "steps": [{"percent": 1, "afterMinutes": 0}, {"percent": 10, "afterMinutes": 2},
                      {"percent": 50, "afterMinutes": 5}, {"percent": 100, "afterMinutes": 10}]})
    if "beta-banner" not in flags:
        api.call("POST", "/api/flags", json={
            "key": "beta-banner", "environment": env, "defaultValue": False,
            "description": "Targeting rules demo",
            "rules": [{"id": "staff", "conditions": {"op": "in", "attr": "email_domain", "value": ["acme.test"]},
                       "serve": {"value": True}},
                      {"id": "pk-pro", "conditions": {"all": [{"op": "eq", "attr": "country", "value": "PK"},
                                                              {"op": "eq", "attr": "plan", "value": "pro"}]},
                       "serve": {"rollout": {"percent": 50}}}]})


def seed_experiments(api: Api, env: str = "prod") -> None:
    existing = {e["key"]: e for e in api.call("GET", f"/api/experiments?environment={env}").json()}
    for spec in EXPERIMENTS:
        e = existing.get(spec["key"])
        if e is None:
            r = api.call("POST", "/api/experiments", json={**spec, "environment": env})
            e = r.json()
            log.info("created %s (%s) bucket range %s", e.get("id"), spec["key"], e.get("bucketRange"))
        if e.get("status") == "DRAFT":
            api.call("POST", f"/api/experiments/{e['id']}/start", params={"reason": "demo seed"})
            log.info("started %s", spec["key"])


def seed_other_tenants(keys: dict, api_base: str) -> None:
    """Flags owned by another team and another environment: the isolation demo."""
    if "payments/mgmt-prod" in keys:
        pay = Api(api_base, keys["payments/mgmt-prod"])
        pay.call("POST", "/api/flags", json={"key": "payments-retry", "environment": "prod", "defaultValue": True,
                                             "description": "Owned by the payments team"})
    if "growth/mgmt-staging" in keys:
        stg = Api(api_base, keys["growth/mgmt-staging"])
        stg.call("POST", "/api/flags", json={"key": "new-checkout", "environment": "staging", "defaultValue": True,
                                             "description": "Staging copy"})


HISTORY_MARKER = "_history_complete"


def backfill_pre_period(api: "Api", org_id: int, env: str = "prod", days: int = 14, seed: int = 7) -> int:
    """Historical events for the population (as if collected before the experiments began),
    so CUPED has a pre-period covariate. Written straight to ClickHouse with ingest_time just
    after event_time, like the pipeline would have stored them at the time.

    Resumable: a marker row is written only after a complete import. Without it, any
    partial import is removed first (rows older than the first experiment that were
    stored within a minute of happening, i.e. imported history, never live traffic)."""
    from services.common.eventstore import clickhouse_store_from_settings
    from services.common.settings import get_settings

    store = clickhouse_store_from_settings(get_settings())
    base = {"o": org_id, "e": env}
    done = store.x.query("SELECT count() FROM events WHERE org_id = {o:UInt32} AND environment = {e:String} "
                         f"AND name = '{HISTORY_MARKER}'", base)
    if done and int(done[0][0]) > 0:
        log.info("pre-period history already complete")
        return 0
    now = datetime.now(timezone.utc)
    starts = [datetime.fromisoformat(e["startAt"].replace("Z", "+00:00"))
              for e in api.call("GET", f"/api/experiments?environment={env}").json() if e.get("startAt")]
    boundary = min(starts + [now])
    partial = store.x.query(
        "SELECT count() FROM events WHERE org_id = {o:UInt32} AND environment = {e:String} AND type = 'metric' "
        "AND event_time < fromUnixTimestamp64Milli({b:Int64}, 'UTC') "
        "AND toUnixTimestamp64Milli(ingest_time) - toUnixTimestamp64Milli(event_time) < 60000",
        base | {"b": int(boundary.timestamp() * 1000)})
    if partial and int(partial[0][0]) > 0:
        log.info("removing %s rows of an incomplete earlier import", partial[0][0])
        store.x.command(
            f"ALTER TABLE events DELETE WHERE org_id = {int(org_id)} AND environment = '{env}' AND type = 'metric' "
            f"AND event_time < fromUnixTimestamp64Milli({int(boundary.timestamp() * 1000)}, 'UTC') "
            "AND toUnixTimestamp64Milli(ingest_time) - toUnixTimestamp64Milli(event_time) < 60000 "
            "SETTINGS mutations_sync = 1")
    rng = random.Random(seed)
    end = min(boundary, now) - timedelta(hours=3)
    start = end - timedelta(days=days) + timedelta(hours=3)
    span_ms = int((end - start).total_seconds() * 1000)
    start_ms = int(start.timestamp() * 1000)
    batch: list[dict] = []
    total = 0

    def row(e: dict, name: str | None = None, t_ms: int | None = None) -> dict:
        et = datetime.fromtimestamp((t_ms or e["timeMs"]) / 1000, timezone.utc)
        return {"event_id": e["eventId"], "org_id": org_id, "environment": env, "user_id": e["userId"],
                "type": "metric", "name": name or e["name"], "variant": "", "value": e["value"],
                "event_time": et, "ingest_time": et + timedelta(seconds=2), "platform": e["platform"],
                "country": e["country"], "sdk_version": e["sdkVersion"]}

    for n in range(model.POPULATION):
        u = model.user(n)
        for _ in range(model._poisson(rng, model.PRE_PERIOD_VISITS * u.engagement ** 0.5)):
            for e in model.visit_events(u, rng, {}, start_ms + rng.randrange(span_ms)):
                batch.append(row(e))
        if len(batch) >= 25_000:
            store.insert(batch)
            total += len(batch)
            batch = []
            if total // 25_000 % 20 == 0:
                log.info("pre-period history: %d events", total)
    batch.append(row({"eventId": str(uuid.uuid4()), "userId": "_seed", "value": float(model.POPULATION),
                      "platform": "", "country": "", "sdkVersion": ""}, HISTORY_MARKER, start_ms))
    store.insert(batch)
    total += len(batch)
    log.info("pre-period history done: %d events for %d users", total, model.POPULATION)
    return total


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    p = argparse.ArgumentParser()
    p.add_argument("--api", default="http://mgmt-api:8000")
    p.add_argument("--keys", default="/run/demo/keys.json")
    p.add_argument("--no-backfill", action="store_true")
    a = p.parse_args()
    info = json.load(open(a.keys))
    keys = info["keys"]
    api = Api(a.api, keys["growth/mgmt-prod"])
    seed_config(api)
    if not a.no_backfill:
        backfill_pre_period(api, int(info["org_id"]))
    seed_experiments(api)
    seed_other_tenants(keys, a.api)
    log.info("seed complete: %s", ", ".join(e["key"] for e in EXPERIMENTS))
    return 0


if __name__ == "__main__":
    sys.exit(main())
