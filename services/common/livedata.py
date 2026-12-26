"""Live view of the event stream, for the dashboard's Live data page.

The experiment analysis (eventstore.py) reads the ``events`` table, which is
sorted by (org, environment, event name, user). That order is right for "all
purchases of the users in experiment 7", but wrong for "what arrived in the
last minute": such a question would read all of today's events, and gets
slower every hour.

So the live page reads three small tables that ClickHouse fills by itself on
every insert into ``events`` (materialized views):

* ``live_rates``   events per second by type and name (2 hours kept)
* ``live_recent``  the events of the last ~15 minutes, sorted by arrival time
* ``live_users``   one row per user: first and last visit, traits

Their cost stays the same however big ``events`` grows. Only events that
arrive now feed the first two, so importing history never fills them; the user
table is built from existing ``session`` events when it is first created, and
inserting the same visit twice changes nothing (min / max / any).

Counting rules: rates and the event list show arrivals as the ingest API
accepted them, so a batch sent twice appears twice in the rate (the list shows
each event id once). The user view reads ``events`` itself and keeps the
earliest-arriving copy of each event, the rule the analysis uses.

Tenancy: an event belongs to an org and environment, not to a team. Metric
events (sessions, clicks, purchases …) are shared by the org's teams, as the
analysis shares them. An exposure names one experiment, which belongs to one
team, so exposures are shown only for the caller's own experiments.
"""
from __future__ import annotations

import time

VISIT_EVENT = "session"
LATE_MS = 48 * 3_600_000            # the default late limit of an experiment
SETTINGS = " SETTINGS max_execution_time = 15, max_memory_usage = 400000000"

LIVE_TABLES_DDL = [
    """CREATE TABLE IF NOT EXISTS live_rates (
        org_id UInt32, environment LowCardinality(String), second DateTime('UTC'),
        type LowCardinality(String), name LowCardinality(String), events UInt64
    ) ENGINE = SummingMergeTree
    PARTITION BY toStartOfHour(second)
    ORDER BY (org_id, environment, second, type, name)
    TTL second + INTERVAL 2 HOUR
    SETTINGS ttl_only_drop_parts = 1, merge_with_ttl_timeout = 600""",
    """CREATE TABLE IF NOT EXISTS live_recent (
        event_id UUID, org_id UInt32, environment LowCardinality(String), user_id String,
        type LowCardinality(String), name LowCardinality(String), variant LowCardinality(String),
        value Float64, event_time DateTime64(3, 'UTC'), ingest_time DateTime64(3, 'UTC'),
        platform LowCardinality(String), country LowCardinality(String), sdk_version LowCardinality(String)
    ) ENGINE = MergeTree
    PARTITION BY toStartOfFiveMinutes(ingest_time)
    ORDER BY (org_id, environment, ingest_time)
    TTL toDateTime(ingest_time) + INTERVAL 15 MINUTE
    SETTINGS ttl_only_drop_parts = 1, merge_with_ttl_timeout = 300""",
    """CREATE TABLE IF NOT EXISTS live_users (
        org_id UInt32, environment LowCardinality(String), user_id String,
        first_visit SimpleAggregateFunction(min, DateTime64(3, 'UTC')),
        last_visit SimpleAggregateFunction(max, DateTime64(3, 'UTC')),
        platform SimpleAggregateFunction(anyLast, String),
        country SimpleAggregateFunction(anyLast, String),
        sdk_version SimpleAggregateFunction(anyLast, String)
    ) ENGINE = AggregatingMergeTree
    ORDER BY (org_id, environment, user_id)""",
]

# Only events arriving now feed the rate and recent tables. A history import (old
# ingest times) or a test with future ones would otherwise touch hundreds of
# 5-minute partitions in one insert, and ClickHouse would refuse the insert into
# `events` itself. Bounded on both sides, one insert touches at most 5 partitions.
_RECENT_ONLY = ("ingest_time >= now64(3, 'UTC') - INTERVAL 10 MINUTE "
                "AND ingest_time < now64(3, 'UTC') + INTERVAL 10 MINUTE")
_USERS_SELECT = f"""
    SELECT org_id, environment, user_id, min(event_time) AS first_visit, max(event_time) AS last_visit,
           anyLast(toString(platform)) AS platform, anyLast(toString(country)) AS country,
           anyLast(toString(sdk_version)) AS sdk_version
    FROM events WHERE name = '{VISIT_EVENT}'
    GROUP BY org_id, environment, user_id"""

LIVE_VIEWS_DDL = [
    f"""CREATE MATERIALIZED VIEW IF NOT EXISTS live_rates_mv TO live_rates AS
    SELECT org_id, environment, toDateTime(ingest_time, 'UTC') AS second, type, name, count() AS events
    FROM events WHERE {_RECENT_ONLY}
    GROUP BY org_id, environment, second, type, name""",
    f"""CREATE MATERIALIZED VIEW IF NOT EXISTS live_recent_mv TO live_recent AS
    SELECT event_id, org_id, environment, user_id, type, name, variant, value, event_time, ingest_time,
           platform, country, sdk_version
    FROM events WHERE {_RECENT_ONLY}""",
    f"CREATE MATERIALIZED VIEW IF NOT EXISTS live_users_mv TO live_users AS {_USERS_SELECT}",
]


def ensure_live_schema(executor) -> None:
    """Create the live tables and their views; build live_users from history the first time."""
    existed = executor.query("SELECT count() FROM system.tables WHERE database = currentDatabase() "
                             "AND name = 'live_users_mv'", {})
    for ddl in LIVE_TABLES_DDL + LIVE_VIEWS_DDL:
        executor.command(ddl)
    if not int(existed[0][0]):
        executor.command(f"INSERT INTO live_users {_USERS_SELECT} SETTINGS max_memory_usage = 600000000")


_BASE = """org_id = {org:UInt32} AND environment = {env:String}
    AND NOT startsWith(name, '_')
    AND (type != 'exposure' OR has(splitByChar(',', {exps:String}), name))"""

_EVENT_COLUMNS = """toString(event_id), user_id, type, name, variant, value,
    toUnixTimestamp64Milli(event_time), toUnixTimestamp64Milli(ingest_time),
    platform, country, sdk_version"""


def _now_ms() -> int:
    return int(time.time() * 1000)


def _event(row: tuple) -> dict:
    eid, uid, type_, name, variant, value, ev_ms, ing_ms, platform, country, sdk = row
    ev_ms, ing_ms = int(ev_ms), int(ing_ms)
    return {"eventId": str(eid), "userId": str(uid), "type": str(type_), "name": str(name),
            "variant": str(variant) or None, "value": float(value), "eventTimeMs": ev_ms,
            "ingestTimeMs": ing_ms, "delayMs": ing_ms - ev_ms, "late": ing_ms - ev_ms > LATE_MS,
            "platform": str(platform) or None, "country": str(country) or None,
            "sdkVersion": str(sdk) or None}


class LiveData:
    def __init__(self, executor):
        self.x = executor

    def _q(self, sql: str, params: dict) -> list[tuple]:
        return self.x.query(sql + SETTINGS, params)

    @staticmethod
    def _params(org: int, env: str, exps: list[str], **extra) -> dict:
        return {"org": int(org), "env": env, "exps": ",".join(sorted(set(exps))), **extra}

    # ----------------------------------------------------------- arrivals
    def rates(self, org: int, env: str, exps: list[str], *, seconds: int = 120, bucket_s: int = 5,
              lag_s: int = 2, now_ms: int | None = None) -> dict:
        """Events per second by arrival time over the last `seconds`, in `bucket_s` buckets.

        SDKs send events in batches (up to 1,000), so single seconds jump between
        e.g. 3 and 5 batches; each point is the average over its bucket. Seconds
        newer than `lag_s` are left out: the consumer stores events about a second
        after they arrive, so those are still filling up.
        """
        now = now_ms or _now_ms()
        end_s = (now // 1000 - lag_s) // bucket_s * bucket_s      # exclusive, on a bucket boundary
        start_s = end_s - seconds
        rows = self._q(f"""
            SELECT toUnixTimestamp(second) AS s, type, name, sum(events)
            FROM live_rates
            WHERE {_BASE}
              AND second >= toDateTime({{start_s:UInt32}}, 'UTC') AND second < toDateTime({{end_s:UInt32}}, 'UTC')
            GROUP BY s, type, name""",
            self._params(org, env, exps, start_s=start_s, end_s=end_s))
        buckets = {t: {"t": t * 1000, "exposure": 0.0, "metric": 0.0} for t in range(start_s, end_s, bucket_s)}
        window_s = min(60, seconds)
        last_minute = end_s - window_s
        totals = {"exposure": 0, "metric": 0}
        by_name: dict[tuple[str, str], int] = {}
        for s, type_, name, n in rows:
            s, n, type_ = int(s), int(n), str(type_)
            b = buckets.get(start_s + (s - start_s) // bucket_s * bucket_s)
            if b is not None and type_ in totals:
                b[type_] += n / bucket_s
            if s >= last_minute:
                if type_ in totals:
                    totals[type_] += n
                by_name[(type_, str(name))] = by_name.get((type_, str(name)), 0) + n
        exposure, metric = totals["exposure"] / window_s, totals["metric"] / window_s
        return {"startMs": start_s * 1000, "endMs": end_s * 1000, "windowSeconds": window_s,
                "bucketSeconds": bucket_s,
                "perSecond": {"total": exposure + metric, "exposure": exposure, "metric": metric},
                "series": [buckets[t] for t in sorted(buckets)],
                "byName": sorted(({"type": t, "name": n, "perSecond": c / window_s}
                                  for (t, n), c in by_name.items()), key=lambda r: -r["perSecond"])}

    # --------------------------------------------------------------- users
    def population(self, org: int, env: str, exps: list[str], *, now_ms: int | None = None) -> dict:
        """Who the users are: totals, how many are active, and their traits."""
        now = now_ms or _now_ms()
        p = self._params(org, env, exps, h1=now - 3_600_000, m5=now - 300_000)
        rows = self._q("""
            SELECT platform, country, sdk_version, count(),
                   countIf(last >= fromUnixTimestamp64Milli({h1:Int64}, 'UTC')),
                   countIf(last >= fromUnixTimestamp64Milli({m5:Int64}, 'UTC')),
                   toUnixTimestamp64Milli(min(first))
            FROM (
                SELECT user_id, min(first_visit) AS first, max(last_visit) AS last,
                       anyLast(platform) AS platform, anyLast(country) AS country,
                       anyLast(sdk_version) AS sdk_version
                FROM live_users WHERE org_id = {org:UInt32} AND environment = {env:String}
                GROUP BY user_id)
            GROUP BY platform, country, sdk_version""", p)
        total = int(self._q(f"SELECT count() FROM events WHERE {_BASE}", p)[0][0])
        segments: dict[str, dict[str, int]] = {"platform": {}, "country": {}, "sdkVersion": {}}
        users = active_1h = active_5m = 0
        first_ms = None
        for platform, country, sdk, n, n1h, n5m, first in rows:
            users, active_1h, active_5m = users + int(n), active_1h + int(n1h), active_5m + int(n5m)
            first_ms = int(first) if first_ms is None else min(first_ms, int(first))
            if int(n1h):   # traits of the users active in the last hour
                for dim, val in (("platform", platform), ("country", country), ("sdkVersion", sdk)):
                    key = str(val) or "unknown"
                    segments[dim][key] = segments[dim].get(key, 0) + int(n1h)
        return {"eventsStored": total, "firstEventMs": first_ms, "users": users,
                "activeLastHour": active_1h, "activeLast5Min": active_5m,
                "segments": {dim: [{"value": k, "users": v} for k, v in sorted(vals.items(), key=lambda kv: -kv[1])]
                             for dim, vals in segments.items()}}

    # -------------------------------------------------------------- events
    def recent(self, org: int, env: str, exps: list[str], *, limit: int = 50, type_: str = "",
               name: str = "", user_id: str = "") -> list[dict]:
        """The newest arrivals (last ~15 minutes), one row per event id."""
        limit = max(1, min(int(limit), 500))
        p = self._params(org, env, exps, fetch=limit * 2 + 20, type=type_, name=name, uid=user_id)
        where = [_BASE]
        if type_:
            where.append("type = {type:String}")
        if name:
            where.append("name = {name:String}")
        if user_id:
            where.append("user_id = {uid:String}")
        rows = self._q(f"""
            SELECT {_EVENT_COLUMNS} FROM live_recent
            WHERE {' AND '.join(where)}
            ORDER BY ingest_time DESC
            LIMIT {{fetch:UInt32}}""", p)
        out, seen = [], set()
        for r in rows:   # a retried batch can put the same event id here twice
            e = _event(r)
            if e["eventId"] not in seen:
                seen.add(e["eventId"])
                out.append(e)
        return out[:limit]

    def user(self, org: int, env: str, exps: list[str], user_id: str, *, timeline: int = 200,
             cap: int = 50_000) -> dict:
        """Everything one user did: traits, experiments, totals per event and a timeline."""
        p = self._params(org, env, exps, uid=user_id, cap=cap)
        rows = self._q(f"SELECT {_EVENT_COLUMNS} FROM events WHERE {_BASE} AND user_id = {{uid:String}} "
                       "LIMIT {cap:UInt32}", p)
        best: dict[str, dict] = {}
        copies = 0
        for r in rows:
            e = _event(r)
            cur = best.get(e["eventId"])
            if cur is None:
                best[e["eventId"]] = e
            else:
                copies += 1
                if e["ingestTimeMs"] < cur["ingestTimeMs"]:
                    best[e["eventId"]] = e
        events = sorted(best.values(), key=lambda e: (e["eventTimeMs"], e["eventId"]))
        if not events:
            return {"userId": user_id, "found": False}
        experiments: dict[str, dict] = {}
        totals: dict[tuple[str, str], dict] = {}
        for e in events:
            if e["type"] == "exposure":
                x = experiments.get(e["name"])
                key = (e["eventTimeMs"], e["variant"] or "", e["eventId"])
                if x is None or key < x["_key"]:
                    experiments[e["name"]] = {"experiment": e["name"], "variant": e["variant"],
                                              "firstExposureMs": e["eventTimeMs"],
                                              "exposures": x["exposures"] if x else 0, "_key": key}
                experiments[e["name"]]["exposures"] += 1
            t = totals.setdefault((e["type"], e["name"]), {"type": e["type"], "name": e["name"], "count": 0,
                                                            "sum": 0.0, "late": 0})
            t["count"] += 1
            t["sum"] += e["value"]
            t["late"] += int(e["late"])
        latest = max(events, key=lambda e: e["ingestTimeMs"])
        return {"userId": user_id, "found": True, "truncated": len(rows) >= cap,
                "traits": {"platform": latest["platform"], "country": latest["country"],
                           "sdkVersion": latest["sdkVersion"]},
                "firstSeenMs": events[0]["eventTimeMs"], "lastSeenMs": events[-1]["eventTimeMs"],
                "events": len(events), "duplicateCopies": copies,
                "lateEvents": sum(1 for e in events if e["late"]),
                "visits": sum(1 for e in events if e["type"] == "metric" and e["name"] == VISIT_EVENT),
                "experiments": sorted(({k: v for k, v in x.items() if k != "_key"} for x in experiments.values()),
                                      key=lambda x: x["firstExposureMs"]),
                "totals": sorted(totals.values(), key=lambda t: (t["type"], -t["count"])),
                "timeline": list(reversed(events[-timeline:]))}
