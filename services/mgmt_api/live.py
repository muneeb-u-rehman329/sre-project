"""GET /api/live/*: the Live data page (raw events as they arrive, users, experiments).

Results are cached for a few seconds per (org, team, environment), and one
request computes while the others wait, so ten open tabs cost one query.
"""
from __future__ import annotations

import threading
import time
from typing import Callable

from sqlalchemy import select

from ..common.auth import Principal
from ..common.livedata import LiveData
from ..common.models import Experiment, Layer
from .results_view import latest_run
from .service import ApiError, Domain, iso

TTL_RATES_S = 2.0
TTL_POPULATION_S = 30.0
TTL_EXPERIMENTS_S = 5.0
TTL_EVENTS_S = 1.0


class TtlCache:
    def __init__(self):
        self._lock = threading.Lock()
        self._keys: dict[tuple, threading.Lock] = {}
        self._values: dict[tuple, tuple[float, object]] = {}

    def get(self, key: tuple, ttl: float, compute: Callable[[], object]) -> tuple[object, float]:
        """Returns (value, time it was computed)."""
        with self._lock:
            hit = self._values.get(key)
            if hit and time.time() - hit[0] < ttl:
                return hit[1], hit[0]
            lock = self._keys.setdefault(key, threading.Lock())
        with lock:
            hit = self._values.get(key)
            if hit and time.time() - hit[0] < ttl:
                return hit[1], hit[0]
            value = compute()
            at = time.time()
            with self._lock:
                if len(self._values) > 500:
                    self._values.clear()
                self._values[key] = (at, value)
            return value, at


class LiveView:
    def __init__(self, domain: Domain):
        self.domain = domain
        self.cache = TtlCache()

    def _live(self) -> LiveData:
        store = self.domain.event_store
        executor = getattr(store, "x", None)
        if executor is None:
            raise ApiError(503, "the event store (ClickHouse) is not connected to this API")
        return LiveData(executor)

    def _run(self, fn):
        try:
            return fn()
        except ApiError:
            raise
        except Exception as exc:  # ClickHouse busy or restarting: say so, do not crash the page
            raise ApiError(503, f"event store query failed: {str(exc).splitlines()[0][:300]}") from exc

    def experiments(self, p: Principal, env: str) -> list[dict]:
        """The team's experiments with users per variant from the latest computation."""
        def compute():
            out = []
            with self.domain.db.session(p.tenant) as s:
                rows = s.scalars(select(Experiment).where(Experiment.org_id == p.org_id,
                                                          Experiment.team_id == p.team_id,
                                                          Experiment.environment == env)
                                 .order_by(Experiment.id)).all()
                for e in rows:
                    run = latest_run(s, e)
                    srm = (run.srm or {}) if run else {}
                    observed = srm.get("observed") or {}
                    layer = s.get(Layer, e.layer_id)
                    variants = sorted(e.variants, key=lambda v: v.position)
                    total = sum(int(n) for n in observed.values()) if observed else None
                    out.append({
                        "id": f"e-{e.id}", "key": e.key, "status": e.status, "health": e.health,
                        "mode": e.mode, "layer": layer.key if layer else None, "trafficPct": e.traffic_pct,
                        "startAt": iso(e.start_at), "computedAt": iso(run.computed_at) if run else None,
                        "decision": run.decision if run else None, "users": total,
                        "srmPValue": srm.get("pValue"), "srmOk": run.srm_ok if run else None,
                        "variants": [{"key": v.key, "isControl": v.is_control, "allocationBp": v.allocation_bp,
                                      "users": observed.get(v.key)} for v in variants]})
            return out
        value, _ = self.cache.get(("experiments", p.org_id, p.team_id, env), TTL_EXPERIMENTS_S, compute)
        return value

    def _exposure_names(self, p: Principal, env: str) -> list[str]:
        return [e["key"] for e in self.experiments(p, env)]

    def summary(self, p: Principal, env: str) -> dict:
        p.require_environment(env)
        live = self._live()
        exps = self.experiments(p, env)
        names = [e["key"] for e in exps]
        base = (p.org_id, p.team_id, env)
        rates, _ = self._run(lambda: self.cache.get(("rates", *base), TTL_RATES_S,
                                                    lambda: live.rates(p.org_id, env, names)))
        pop, pop_at = self._run(lambda: self.cache.get(("population", *base), TTL_POPULATION_S,
                                                       lambda: live.population(p.org_id, env, names)))
        starts = [e["startAt"] for e in exps if e["startAt"]]
        return {"environment": env, "nowMs": int(time.time() * 1000), "rates": rates,
                "population": {**pop, "computedAtMs": int(pop_at * 1000)},
                "experiments": exps, "experimentsStartAt": min(starts) if starts else None}

    def events(self, p: Principal, env: str, limit: int, type_: str, name: str, user_id: str) -> list[dict]:
        p.require_environment(env)
        if type_ not in ("", "exposure", "metric"):
            raise ApiError(422, "type must be exposure or metric")
        live = self._live()
        names = self._exposure_names(p, env)
        key = ("events", p.org_id, p.team_id, env, limit, type_, name, user_id)
        value, _ = self._run(lambda: self.cache.get(key, TTL_EVENTS_S, lambda: live.recent(
            p.org_id, env, names, limit=limit, type_=type_, name=name, user_id=user_id)))
        return value

    def user(self, p: Principal, env: str, user_id: str) -> dict:
        p.require_environment(env)
        user_id = user_id.strip()
        if not user_id or len(user_id) > 200:
            raise ApiError(422, "give a user id, e.g. u-42")
        live = self._live()
        names = self._exposure_names(p, env)
        return self._run(lambda: live.user(p.org_id, env, names, user_id))
