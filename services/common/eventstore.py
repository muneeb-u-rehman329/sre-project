"""Event store: ClickHouse in production, an in-memory twin for fast unit tests.

Both implementations have identical semantics (tests/test_eventstore_parity.py
runs the real SQL on embedded ClickHouse and compares):

* Dedupe by event_id. The ReplacingMergeTree version column ``first_seen``
  keeps the *earliest-arriving* copy, and every query reads with FINAL, so
  duplicates that are not merged yet are never counted. Keeping the earliest
  copy (not the latest) means an SDK retry can never turn an on-time event
  into a late one, so a result is identical before and after merges.
* Late events: an event counts only if ingest_time - event_time <= late limit
  (default 48 h). Later ones are reported in the data-quality panel.
* Cutoff: results can be frozen at a data cutoff (max ingest_time seen), so a
  final result can be reproduced exactly.
* Exposures: a user's first exposure in [start, end) defines their variant
  (ties broken by variant key, then event id) and starts their metric window.
* Metric per user: events of the metric's name with
  first_exposure <= event_time < first_exposure + window (and < end).
* Pre-period per user (CUPED): same events in [start - pre_period_days, start).

Everything is recomputed from raw events on every run ("recompute, do not
increment"), so re-running can never double count.
"""
from __future__ import annotations

import json
import uuid
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Iterable, Protocol

FAR_FUTURE_MS = 4_102_444_800_000  # 2100-01-01
SEGMENT_DIMENSIONS = ("platform", "country", "sdk_version")
EVENT_COLUMNS = ["event_id", "org_id", "environment", "user_id", "type", "name", "variant", "value",
                 "event_time", "ingest_time", "platform", "country", "sdk_version"]

EVENTS_DDL = """
CREATE TABLE IF NOT EXISTS events (
    event_id     UUID,
    org_id       UInt32,
    environment  LowCardinality(String),
    user_id      String,
    type         LowCardinality(String),
    name         LowCardinality(String),
    variant      LowCardinality(String),
    value        Float64,
    event_time   DateTime64(3, 'UTC'),
    ingest_time  DateTime64(3, 'UTC'),
    platform     LowCardinality(String),
    country      LowCardinality(String),
    sdk_version  LowCardinality(String),
    first_seen   UInt64 DEFAULT toUInt64(4102444800000 - toUnixTimestamp64Milli(ingest_time))
) ENGINE = ReplacingMergeTree(first_seen)
PARTITION BY toYYYYMMDD(event_time)
ORDER BY (org_id, environment, name, user_id, event_id)
"""

# "Assignment" as a queryable entity: derived from exposure events, never stored separately.
ASSIGNMENTS_VIEW_DDL = """
CREATE VIEW IF NOT EXISTS assignments AS
SELECT org_id, environment, experiment, user_id, assigned AS variant, first_exposure, exposures
FROM (
    SELECT org_id, environment, name AS experiment, user_id,
           argMin(variant, (event_time, variant, toString(event_id))) AS assigned,
           min(event_time) AS first_exposure,
           count() AS exposures
    FROM events FINAL
    WHERE type = 'exposure'
    GROUP BY org_id, environment, name, user_id
)
"""


def to_ms(dt: datetime) -> int:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(round(dt.timestamp() * 1000))


def from_ms(ms: int) -> datetime:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc)


@dataclass(frozen=True)
class ExperimentQuery:
    org_id: int
    environment: str
    experiment_key: str
    start: datetime
    end: datetime | None = None        # analysis end (as-of time or experiment end)
    cutoff: datetime | None = None     # max ingest_time to include (frozen results)
    late_limit_hours: float = 48.0
    pre_period_days: int = 0

    def params(self) -> dict:
        start = to_ms(self.start)
        return {"org": self.org_id, "env": self.environment, "exp": self.experiment_key,
                "start_ms": start, "end_ms": to_ms(self.end) if self.end else FAR_FUTURE_MS,
                "cutoff_ms": to_ms(self.cutoff) if self.cutoff else FAR_FUTURE_MS,
                "late_ms": int(self.late_limit_hours * 3_600_000),
                "pre_start_ms": start - int(self.pre_period_days) * 86_400_000}


@dataclass(frozen=True)
class MetricSpec:
    key: str
    kind: str
    event_name: str
    window_hours: float = 0.0           # 0 = until the end of the analysis
    denominator_event: str | None = None

    @property
    def window_ms(self) -> int:
        return int(self.window_hours * 3_600_000) if self.window_hours > 0 else FAR_FUTURE_MS


@dataclass(frozen=True)
class UserRow:
    variant: str
    user_id: str
    value_sum: float
    value_count: int
    pre_sum: float
    pre_count: int
    den_count: int


class EventStore(Protocol):
    def insert(self, rows: list[dict]) -> None: ...
    def exposure_counts(self, q: ExperimentQuery) -> dict[str, int]: ...
    def exposure_segments(self, q: ExperimentQuery) -> dict[tuple[str, str], dict[str, int]]: ...
    def user_rows(self, q: ExperimentQuery, m: MetricSpec) -> list[UserRow]: ...
    def data_quality(self, q: ExperimentQuery, event_names: Iterable[str]) -> dict: ...


def normalize_row(r: dict) -> dict:
    """Coerce an event dict to the stored representation (ms-precision UTC times)."""
    def ts(v) -> datetime:
        if isinstance(v, (int, float)):
            return from_ms(int(v))
        if isinstance(v, str):
            v = datetime.fromisoformat(v.replace("Z", "+00:00"))
        if v.tzinfo is None:
            v = v.replace(tzinfo=timezone.utc)
        return from_ms(to_ms(v))
    return {"event_id": str(uuid.UUID(str(r["event_id"]))), "org_id": int(r["org_id"]),
            "environment": str(r["environment"]), "user_id": str(r["user_id"]),
            "type": str(r["type"]), "name": str(r["name"]), "variant": str(r.get("variant") or ""),
            "value": float(r.get("value") or 0.0), "event_time": ts(r["event_time"]),
            "ingest_time": ts(r["ingest_time"]), "platform": str(r.get("platform") or ""),
            "country": str(r.get("country") or ""), "sdk_version": str(r.get("sdk_version") or "")}


def _segments_from_rows(rows: Iterable[tuple]) -> dict[tuple[str, str], dict[str, int]]:
    seg: dict[tuple[str, str], dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for variant, platform, country, sdk, n in rows:
        for dim, val in zip(SEGMENT_DIMENSIONS, (platform, country, sdk)):
            seg[(dim, val or "unknown")][variant] += int(n)
    return {k: dict(v) for k, v in seg.items()}


# =============================================================== in-memory twin
class MemoryEventStore:
    """Same semantics as ClickHouse + ReplacingMergeTree + FINAL, in Python."""

    def __init__(self) -> None:
        self._rows: dict[tuple, dict] = {}
        self.raw_rows = 0

    def insert(self, rows: list[dict]) -> None:
        for raw in rows:
            r = normalize_row(raw)
            key = (r["org_id"], r["environment"], r["name"], r["user_id"], r["event_id"])
            cur = self._rows.get(key)
            if cur is None or r["ingest_time"] < cur["ingest_time"]:
                self._rows[key] = r
            self.raw_rows += 1

    def _ok(self, r: dict, p: dict) -> bool:
        ing, ev = to_ms(r["ingest_time"]), to_ms(r["event_time"])
        return ing <= p["cutoff_ms"] and ing - ev <= p["late_ms"]

    def _exposures(self, q: ExperimentQuery) -> dict[str, tuple]:
        p = q.params()
        best: dict[str, tuple] = {}
        for r in self._rows.values():
            if (r["org_id"] != q.org_id or r["environment"] != q.environment or r["type"] != "exposure"
                    or r["name"] != q.experiment_key):
                continue
            t = to_ms(r["event_time"])
            if not (p["start_ms"] <= t < p["end_ms"]) or not self._ok(r, p):
                continue
            cand = (t, r["variant"], r["event_id"], r)
            cur = best.get(r["user_id"])
            if cur is None or cand[:3] < cur[:3]:
                best[r["user_id"]] = cand
        return best

    def exposure_counts(self, q: ExperimentQuery) -> dict[str, int]:
        counts: dict[str, int] = defaultdict(int)
        for _, variant, _, _ in self._exposures(q).values():
            counts[variant] += 1
        return dict(counts)

    def exposure_segments(self, q: ExperimentQuery) -> dict[tuple[str, str], dict[str, int]]:
        grouped: dict[tuple, int] = defaultdict(int)
        for _, variant, _, r in self._exposures(q).values():
            grouped[(variant, r["platform"], r["country"], r["sdk_version"])] += 1
        return _segments_from_rows((*k, n) for k, n in grouped.items())

    def user_rows(self, q: ExperimentQuery, m: MetricSpec) -> list[UserRow]:
        p = q.params()
        exp = self._exposures(q)
        acc = {u: [0.0, 0, 0.0, 0, 0] for u in exp}
        names = {m.event_name, m.denominator_event or ""}
        for r in self._rows.values():
            if (r["org_id"] != q.org_id or r["environment"] != q.environment or r["type"] != "metric"
                    or r["name"] not in names or r["user_id"] not in acc):
                continue
            t = to_ms(r["event_time"])
            if not (p["pre_start_ms"] <= t < p["end_ms"]) or not self._ok(r, p):
                continue
            first = exp[r["user_id"]][0]
            in_window = first <= t < first + m.window_ms
            a = acc[r["user_id"]]
            if r["name"] == m.event_name:
                if in_window:
                    a[0] += r["value"]
                    a[1] += 1
                if p["pre_start_ms"] <= t < p["start_ms"]:
                    a[2] += r["value"]
                    a[3] += 1
            if m.denominator_event and r["name"] == m.denominator_event and in_window:
                a[4] += 1
        return sorted((UserRow(exp[u][1], u, a[0], a[1], a[2], a[3], a[4]) for u, a in acc.items()),
                      key=lambda x: (x.variant, x.user_id))

    def data_quality(self, q: ExperimentQuery, event_names: Iterable[str]) -> dict:
        p = q.params()
        names = set(event_names)
        unique = late = after_cutoff = 0
        max_ing = None
        for r in self._rows.values():
            if r["org_id"] != q.org_id or r["environment"] != q.environment:
                continue
            if not ((r["type"] == "exposure" and r["name"] == q.experiment_key)
                    or (r["type"] == "metric" and r["name"] in names)):
                continue
            t = to_ms(r["event_time"])
            if not (p["pre_start_ms"] <= t < p["end_ms"]):
                continue
            unique += 1
            ing = to_ms(r["ingest_time"])
            if ing > p["cutoff_ms"]:
                after_cutoff += 1
            elif ing - t > p["late_ms"]:
                late += 1
            else:
                max_ing = ing if max_ing is None else max(max_ing, ing)
        return {"uniqueEvents": unique, "lateExcluded": late, "afterCutoff": after_cutoff,
                "maxIngestMs": max_ing}

    def assignment(self, org_id: int, environment: str, experiment: str, user_id: str) -> dict | None:
        q = ExperimentQuery(org_id, environment, experiment, from_ms(0), late_limit_hours=1e9)
        e = self._exposures(q).get(user_id)
        return None if e is None else {"variant": e[1], "firstExposureMs": e[0]}


# ================================================================== ClickHouse
class ClickHouseExecutor(Protocol):
    def command(self, sql: str) -> None: ...
    def query(self, sql: str, params: dict) -> list[tuple]: ...
    def insert(self, table: str, columns: list[str], rows: list[list]) -> None: ...


class HttpExecutor:
    """clickhouse-connect over HTTP (production)."""

    def __init__(self, host: str, port: int, user: str, password: str, database: str):
        import clickhouse_connect
        boot = clickhouse_connect.get_client(host=host, port=port, username=user, password=password)
        boot.command(f"CREATE DATABASE IF NOT EXISTS {database}")
        # No session: ClickHouse refuses two queries at once in one session, and the API
        # serves requests on several threads. Nothing here uses session state.
        self.client = clickhouse_connect.get_client(host=host, port=port, username=user,
                                                    password=password, database=database,
                                                    compress=True, autogenerate_session_id=False)

    def command(self, sql: str) -> None:
        self.client.command(sql)

    def query(self, sql: str, params: dict) -> list[tuple]:
        return [tuple(r) for r in self.client.query(sql, parameters=params).result_rows]

    def insert(self, table: str, columns: list[str], rows: list[list]) -> None:
        self.client.insert(table, rows, column_names=columns)


class ChdbExecutor:
    """Embedded ClickHouse (chdb): runs the production SQL in tests without a server."""

    def __init__(self, path: str):
        from chdb import session
        self.session = session.Session(path)

    def command(self, sql: str) -> None:
        self.session.query(sql)

    def query(self, sql: str, params: dict) -> list[tuple]:
        res = self.session.query(sql, "JSONCompact", params=params)
        text = res.bytes().decode() if hasattr(res, "bytes") else str(res)
        if not text.strip():
            return []
        return [tuple(r) for r in json.loads(text)["data"]]

    def insert(self, table: str, columns: list[str], rows: list[list]) -> None:
        def enc(v):
            if isinstance(v, datetime):
                return v.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
            if isinstance(v, uuid.UUID):
                return str(v)
            return v
        body = "\n".join(json.dumps({c: enc(v) for c, v in zip(columns, row)}) for row in rows)
        self.session.query(f"INSERT INTO {table} ({', '.join(columns)}) FORMAT JSONEachRow\n{body}")

    def close(self) -> None:
        self.session.close()


_EXPOSURE_FILTER = """
    org_id = {org:UInt32} AND environment = {env:String}
    AND type = 'exposure' AND name = {exp:String}
    AND event_time >= fromUnixTimestamp64Milli({start_ms:Int64}, 'UTC')
    AND event_time <  fromUnixTimestamp64Milli({end_ms:Int64}, 'UTC')
    AND toUnixTimestamp64Milli(ingest_time) <= {cutoff_ms:Int64}
    AND toUnixTimestamp64Milli(ingest_time) - toUnixTimestamp64Milli(event_time) <= {late_ms:Int64}
"""

_TIEBREAK = "(event_time, variant, toString(event_id))"


class ClickHouseEventStore:
    def __init__(self, executor: ClickHouseExecutor):
        self.x = executor

    def ensure_schema(self) -> None:
        from .livedata import ensure_live_schema
        self.x.command(EVENTS_DDL)
        self.x.command(ASSIGNMENTS_VIEW_DDL)
        ensure_live_schema(self.x)   # the Live data page's small tables

    def insert(self, rows: list[dict]) -> None:
        if not rows:
            return
        out = []
        for raw in rows:
            r = normalize_row(raw)
            r["event_id"] = uuid.UUID(r["event_id"])
            out.append([r[c] for c in EVENT_COLUMNS])
        self.x.insert("events", EVENT_COLUMNS, out)

    def exposure_counts(self, q: ExperimentQuery) -> dict[str, int]:
        sql = f"""
            SELECT v, count() FROM (
                SELECT user_id, argMin(variant, {_TIEBREAK}) AS v
                FROM events FINAL WHERE {_EXPOSURE_FILTER} GROUP BY user_id)
            GROUP BY v"""
        return {str(v): int(n) for v, n in self.x.query(sql, q.params())}

    def exposure_segments(self, q: ExperimentQuery) -> dict[tuple[str, str], dict[str, int]]:
        sql = f"""
            SELECT v, plat, ctry, sdk, count() FROM (
                SELECT user_id,
                       argMin(variant, {_TIEBREAK}) AS v,
                       argMin(platform, {_TIEBREAK}) AS plat,
                       argMin(country, {_TIEBREAK}) AS ctry,
                       argMin(sdk_version, {_TIEBREAK}) AS sdk
                FROM events FINAL WHERE {_EXPOSURE_FILTER} GROUP BY user_id)
            GROUP BY v, plat, ctry, sdk"""
        return _segments_from_rows(self.x.query(sql, q.params()))

    def user_rows(self, q: ExperimentQuery, m: MetricSpec) -> list[UserRow]:
        params = q.params() | {"ev": m.event_name, "den": m.denominator_event or "",
                               "window_ms": m.window_ms}
        in_window = ("toUnixTimestamp64Milli(m.event_time) >= toUnixTimestamp64Milli(x.first_exposure) "
                     "AND toUnixTimestamp64Milli(m.event_time) < "
                     "toUnixTimestamp64Milli(x.first_exposure) + {window_ms:Int64}")
        in_pre = ("toUnixTimestamp64Milli(m.event_time) >= {pre_start_ms:Int64} "
                  "AND toUnixTimestamp64Milli(m.event_time) < {start_ms:Int64}")
        sql = f"""
            WITH
            x AS (
                SELECT user_id, argMin(variant, {_TIEBREAK}) AS xv,
                       min(event_time) AS first_exposure
                FROM events FINAL WHERE {_EXPOSURE_FILTER} GROUP BY user_id
            ),
            m AS (
                SELECT user_id, name, event_time, value
                FROM events FINAL
                WHERE org_id = {{org:UInt32}} AND environment = {{env:String}} AND type = 'metric'
                  AND name IN ({{ev:String}}, {{den:String}})
                  AND event_time >= fromUnixTimestamp64Milli({{pre_start_ms:Int64}}, 'UTC')
                  AND event_time <  fromUnixTimestamp64Milli({{end_ms:Int64}}, 'UTC')
                  AND toUnixTimestamp64Milli(ingest_time) <= {{cutoff_ms:Int64}}
                  AND toUnixTimestamp64Milli(ingest_time) - toUnixTimestamp64Milli(event_time)
                      <= {{late_ms:Int64}}
                  AND user_id IN (SELECT user_id FROM x)
            )
            SELECT x.xv, x.user_id,
                   sumIf(m.value, m.name = {{ev:String}} AND {in_window}),
                   countIf(m.name = {{ev:String}} AND {in_window}),
                   sumIf(m.value, m.name = {{ev:String}} AND {in_pre}),
                   countIf(m.name = {{ev:String}} AND {in_pre}),
                   countIf({{den:String}} != '' AND m.name = {{den:String}} AND {in_window})
            FROM x LEFT JOIN m ON m.user_id = x.user_id
            GROUP BY x.xv, x.user_id
            ORDER BY x.xv, x.user_id"""
        return [UserRow(str(v), str(u), float(vs), int(vc), float(ps), int(pc), int(dc))
                for v, u, vs, vc, ps, pc, dc in self.x.query(sql, params)]

    def data_quality(self, q: ExperimentQuery, event_names: Iterable[str]) -> dict:
        names = sorted(set(event_names)) or [""]
        params = q.params() | {"names": ",".join(names)}  # event names never contain commas
        sql = """
            SELECT count(),
                   countIf(toUnixTimestamp64Milli(ingest_time) > {cutoff_ms:Int64}),
                   countIf(toUnixTimestamp64Milli(ingest_time) <= {cutoff_ms:Int64}
                           AND toUnixTimestamp64Milli(ingest_time) - toUnixTimestamp64Milli(event_time)
                               > {late_ms:Int64}),
                   maxIf(toUnixTimestamp64Milli(ingest_time),
                         toUnixTimestamp64Milli(ingest_time) <= {cutoff_ms:Int64}
                         AND toUnixTimestamp64Milli(ingest_time) - toUnixTimestamp64Milli(event_time)
                             <= {late_ms:Int64}),
                   countIf(toUnixTimestamp64Milli(ingest_time) <= {cutoff_ms:Int64}
                           AND toUnixTimestamp64Milli(ingest_time) - toUnixTimestamp64Milli(event_time)
                               <= {late_ms:Int64})
            FROM events FINAL
            WHERE org_id = {org:UInt32} AND environment = {env:String}
              AND ((type = 'exposure' AND name = {exp:String})
                   OR (type = 'metric' AND has(splitByChar(',', {names:String}), name)))
              AND event_time >= fromUnixTimestamp64Milli({pre_start_ms:Int64}, 'UTC')
              AND event_time <  fromUnixTimestamp64Milli({end_ms:Int64}, 'UTC')"""
        rows = self.x.query(sql, params)
        unique, after_cutoff, late, max_ing, included = (rows[0] if rows else (0, 0, 0, 0, 0))
        return {"uniqueEvents": int(unique), "lateExcluded": int(late), "afterCutoff": int(after_cutoff),
                "maxIngestMs": int(max_ing) if int(included) > 0 else None}

    def assignment(self, org_id: int, environment: str, experiment: str, user_id: str) -> dict | None:
        rows = self.x.query(
            "SELECT variant, toUnixTimestamp64Milli(first_exposure) FROM assignments "
            "WHERE org_id = {org:UInt32} AND environment = {env:String} "
            "AND experiment = {exp:String} AND user_id = {uid:String}",
            {"org": org_id, "env": environment, "exp": experiment, "uid": user_id})
        return None if not rows else {"variant": str(rows[0][0]), "firstExposureMs": int(rows[0][1])}


def clickhouse_store_from_settings(settings) -> ClickHouseEventStore:
    store = ClickHouseEventStore(HttpExecutor(settings.clickhouse_host, settings.clickhouse_port,
                                              settings.clickhouse_user, settings.clickhouse_password,
                                              settings.clickhouse_database))
    store.ensure_schema()
    return store
