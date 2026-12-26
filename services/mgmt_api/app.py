"""Management API (FastAPI): flags, experiments, metrics, layers, rollouts, keys,
audit, results (read) and simulations. OpenAPI docs at /docs."""
from __future__ import annotations

import json
import logging
import threading
import time
from contextlib import asynccontextmanager
from dataclasses import asdict

from fastapi import Body, Depends, FastAPI, Header, Query, Request
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, generate_latest
from sqlalchemy import select

from stats import simulation as sim

from ..common import bus
from ..common.auth import (AuthError, Forbidden, Principal, bearer, issue_token, principal_from_token,
                           verify_password)
from ..common.keycache import KeyCache
from ..common.models import Experiment, Team, User
from . import schemas
from .live import LiveView
from .results_view import health_payload, history_payload, latest_run, results_payload
from .service import ApiError, Domain

log = logging.getLogger("trialrun.mgmt")
REQUESTS = Counter("trialrun_mgmt_requests_total", "Management API requests", ["status"])


def create_app(domain: Domain, keys: KeyCache, jwt_secret: str, *, redis=None,
               scheduler_interval_s: float | None = None) -> FastAPI:
    stop = threading.Event()

    def scheduler_loop() -> None:
        while not stop.wait(scheduler_interval_s):
            try:
                domain.apply_due_rollouts()
                domain.publisher.publish_pending()
                keys.reload()
            except Exception:
                log.exception("scheduler tick failed")

    def publish_listener() -> None:
        while not stop.is_set():
            try:
                ps = redis.pubsub()
                ps.subscribe(bus.PUBLISH_CHANNEL)
                for msg in ps.listen():
                    if stop.is_set():
                        return
                    if msg.get("type") == "message":
                        m = json.loads(msg["data"])
                        domain.publisher.publish(int(m["org"]), int(m["team"]), m["env"])
            except Exception as exc:
                log.warning("publish listener error: %s", exc)
                time.sleep(2)

    @asynccontextmanager
    async def lifespan(_app):
        try:
            keys.reload()
        except Exception as exc:
            log.warning("key cache load failed: %s", exc)
        threads = []
        if scheduler_interval_s:
            threads.append(threading.Thread(target=scheduler_loop, daemon=True, name="rollout-scheduler"))
        if redis is not None:
            threads.append(threading.Thread(target=publish_listener, daemon=True, name="publish-listener"))
        for t in threads:
            t.start()
        yield
        stop.set()

    app = FastAPI(title="TrialRun management API", version="1.0.0", lifespan=lifespan)
    last_reload = [0.0]

    # ------------------------------------------------------------- auth
    def principal(authorization: str | None = Header(None)) -> Principal:
        raw = bearer(authorization)
        if not raw:
            raise AuthError("missing bearer token")
        if raw.startswith("tr_"):
            info = keys.lookup(raw)
            if info is None and time.time() - last_reload[0] > 2:
                last_reload[0] = time.time()
                keys.reload()  # a key created a moment ago
                info = keys.lookup(raw)
            if info is None or info.kind != "MANAGEMENT":
                raise AuthError("invalid management key")
            return Principal(actor=f"key:{info.prefix}", org_id=info.org_id, team_id=info.team_id,
                             role="admin", prod_approver=info.prod_approver, kind="key",
                             environment=info.environment)
        return principal_from_token(raw, jwt_secret)

    @app.exception_handler(ApiError)
    async def api_error(_r: Request, exc: ApiError):
        body = {"error": exc.message}
        if exc.details:
            body["details"] = exc.details
        return JSONResponse(body, status_code=exc.status)

    @app.exception_handler(Forbidden)
    async def forbidden(_r: Request, exc: Forbidden):
        return JSONResponse({"error": str(exc)}, status_code=403)

    @app.exception_handler(AuthError)
    async def unauthorized(_r: Request, exc: AuthError):
        return JSONResponse({"error": str(exc)}, status_code=401)

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    @app.get("/metrics")
    def metrics():
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.post("/api/auth/login")
    def login(body: schemas.LoginIn):
        with domain.worker_db.session() as s:
            u = s.scalar(select(User).where(User.email == body.email.lower()))
            if u is None or not verify_password(body.password, u.password_hash):
                raise ApiError(401, "wrong email or password")
            team = s.get(Team, u.team_id)
            token = issue_token(user_id=u.id, email=u.email, org_id=u.org_id, team_id=u.team_id, role=u.role,
                                prod_approver=u.prod_approver, secret=jwt_secret)
            return {"token": token, "user": {"email": u.email, "name": u.name, "role": u.role,
                                             "prodApprover": u.prod_approver, "team": team.name if team else None}}

    @app.get("/api/auth/me")
    def me(p: Principal = Depends(principal)):
        return {"actor": p.actor, "orgId": p.org_id, "teamId": p.team_id, "role": p.role,
                "prodApprover": p.prod_approver, "environment": p.environment}

    # ------------------------------------------------------------ flags
    @app.get("/api/flags")
    def list_flags(environment: str = "prod", p: Principal = Depends(principal)):
        return domain.list_flags(p, environment)

    @app.post("/api/flags", status_code=201)
    def create_flag(body: schemas.FlagIn, p: Principal = Depends(principal)):
        return domain.create_flag(p, body)

    @app.get("/api/flags/{key}")
    def get_flag(key: str, environment: str = "prod", p: Principal = Depends(principal)):
        return domain.get_flag(p, environment, key)

    @app.patch("/api/flags/{key}")
    def patch_flag(key: str, body: schemas.FlagPatch, environment: str = "prod",
                   p: Principal = Depends(principal)):
        return domain.update_flag(p, environment, key, body)

    @app.put("/api/flags/{key}/rules")
    def put_rules(key: str, rules: list[schemas.RuleIn], environment: str = "prod", reason: str = "",
                  p: Principal = Depends(principal)):
        return domain.update_flag(p, environment, key, schemas.FlagPatch(rules=rules, reason=reason))

    @app.post("/api/flags/{key}/kill")
    def kill(key: str, body: schemas.KillIn = Body(default_factory=schemas.KillIn),
             p: Principal = Depends(principal)):
        return domain.kill(p, key, body, killed=True)

    @app.post("/api/flags/{key}/unkill")
    def unkill(key: str, body: schemas.KillIn = Body(default_factory=schemas.KillIn),
               p: Principal = Depends(principal)):
        return domain.kill(p, key, body, killed=False)

    # ---------------------------------------------------- layers, metrics
    @app.get("/api/layers")
    def list_layers(environment: str = "prod", p: Principal = Depends(principal)):
        return domain.list_layers(p, environment)

    @app.post("/api/layers", status_code=201)
    def create_layer(body: schemas.LayerIn, p: Principal = Depends(principal)):
        return domain.create_layer(p, body)

    @app.get("/api/metrics")
    def list_metrics(environment: str = "prod", p: Principal = Depends(principal)):
        return domain.list_metrics(p, environment)

    @app.post("/api/metrics", status_code=201)
    def create_metric(body: schemas.MetricIn, p: Principal = Depends(principal)):
        return domain.create_metric(p, body)

    # ------------------------------------------------------- experiments
    @app.get("/api/experiments")
    def list_experiments(environment: str | None = None, p: Principal = Depends(principal)):
        return domain.list_experiments(p, environment)

    @app.post("/api/experiments", status_code=201)
    def create_experiment(body: schemas.ExperimentIn, p: Principal = Depends(principal)):
        return domain.create_experiment(p, body)

    @app.get("/api/experiments/{exp_id}")
    def get_experiment(exp_id: str, p: Principal = Depends(principal)):
        return domain.get_experiment(p, exp_id)

    @app.patch("/api/experiments/{exp_id}")
    def patch_experiment(exp_id: str, body: schemas.ExperimentPatch, p: Principal = Depends(principal)):
        return domain.update_experiment(p, exp_id, body)

    for action in ("start", "stop", "pause", "resume"):
        def make(action: str):
            def handler(exp_id: str, reason: str = "", p: Principal = Depends(principal)):
                return domain.transition(p, exp_id, action, reason)
            handler.__name__ = f"{action}_experiment"
            return handler
        app.post(f"/api/experiments/{{exp_id}}/{action}")(make(action))

    @app.post("/api/experiments/{exp_id}/compute")
    def compute(exp_id: str, p: Principal = Depends(principal)):
        return domain.request_compute(p, exp_id)

    def load(p: Principal, exp_id: str, fn):
        with domain.db.session(p.tenant) as s:
            e = domain._experiment(s, p, exp_id)
            return fn(s, e)

    @app.get("/api/experiments/{exp_id}/results")
    def results(exp_id: str, p: Principal = Depends(principal)):
        return load(p, exp_id, results_payload)

    @app.get("/api/experiments/{exp_id}/health")
    def health(exp_id: str, p: Principal = Depends(principal)):
        return load(p, exp_id, lambda s, e: health_payload(e, latest_run(s, e)))

    @app.get("/api/experiments/{exp_id}/results/history")
    def history(exp_id: str, p: Principal = Depends(principal)):
        return load(p, exp_id, history_payload)

    @app.get("/api/experiments/{exp_id}/assignment")
    def assignment(exp_id: str, request: Request, user_id: str = Query(...),
                   p: Principal = Depends(principal)):
        attrs = {k: v for k, v in request.query_params.items() if k != "user_id"}
        return domain.assignment(p, exp_id, user_id, attrs)

    # ------------------------------------------- rollouts, keys, audit
    @app.post("/api/rollouts", status_code=201)
    def create_rollout(body: schemas.RolloutIn, p: Principal = Depends(principal)):
        return domain.create_rollout(p, body)

    @app.get("/api/rollouts")
    def list_rollouts(environment: str = "prod", p: Principal = Depends(principal)):
        return domain.list_rollouts(p, environment)

    @app.post("/api/keys", status_code=201)
    def create_key(body: schemas.KeyIn, p: Principal = Depends(principal)):
        return domain.create_key(p, body)

    @app.get("/api/keys")
    def list_keys(p: Principal = Depends(principal)):
        return domain.list_keys(p)

    @app.get("/api/audit")
    def audit_log(entity: str | None = None, entity_id: str | None = None, limit: int = 200,
                  p: Principal = Depends(principal)):
        return domain.list_audit(p, entity, entity_id, limit)

    @app.get("/api/audit/verify")
    def audit_verify(p: Principal = Depends(principal)):
        return domain.verify_audit(p)

    @app.get("/api/notifications")
    def notifications(p: Principal = Depends(principal)):
        return domain.notifications(p)

    # ---------------------------------------------------------- live data
    live = LiveView(domain)

    @app.get("/api/live/summary")
    def live_summary(environment: str = "prod", p: Principal = Depends(principal)):
        """Events per second right now, users, and users per experiment."""
        return live.summary(p, environment)

    @app.get("/api/live/events")
    def live_events(environment: str = "prod", limit: int = Query(50, ge=1, le=500), type: str = "",
                    name: str = "", user_id: str = "", p: Principal = Depends(principal)):
        """The newest events as they arrive (exposures only for your team's experiments)."""
        return live.events(p, environment, limit, type, name, user_id)

    @app.get("/api/live/users/{user_id}")
    def live_user(user_id: str, environment: str = "prod", p: Principal = Depends(principal)):
        """Everything one user did: traits, experiments, totals and a timeline."""
        return live.user(p, environment, user_id)

    # -------------------------------------------------------- simulations
    @app.post("/api/simulations/{kind}")
    def simulations(kind: str, body: schemas.SimulationIn = Body(default_factory=schemas.SimulationIn),
                    p: Principal = Depends(principal)):
        if kind == "aa":
            fixed = sim.aa_fixed(body.runs, body.n_per_arm, body.dist, seed=body.seed)
            peek_runs = min(body.runs, 1000)
            naive = sim.aa_peeking(peek_runs, body.per_day, body.days, body.dist, "naive", seed=body.seed)
            seq = sim.aa_peeking(peek_runs, body.per_day, body.days, body.dist, "sequential", seed=body.seed)
            return {"fixed": fixed.to_dict(), "naivePeeking": naive.to_dict(with_plots=False),
                    "sequentialPeeking": seq.to_dict(with_plots=False)}
        if kind == "cuped":
            return {"sweep": [asdict(r) for r in sim.cuped_sweep(runs=min(body.runs, 200))],
                    "aa": sim.cuped_aa(min(body.runs, 1000), seed=body.seed).to_dict(with_plots=False)}
        if kind == "bayes":
            agree = sim.bayes_vs_frequentist(min(body.runs, 1000), seed=body.seed)
            peek = sim.aa_peeking(min(body.runs, 500), body.per_day, body.days, body.dist, "bayes", seed=body.seed)
            return {"agreement": asdict(agree), "bayesPeeking": peek.to_dict(with_plots=False)}
        if kind == "bandit":
            return sim.bandit_comparison(seed=body.seed)
        if kind == "power":
            return asdict(sim.power_check(min(body.runs, 1000), seed=body.seed))
        if kind == "srm":
            return sim.srm_false_alarms(runs=max(body.runs, 1000), seed=body.seed)
        raise ApiError(404, f"unknown simulation {kind!r}; use aa, cuped, bayes, bandit, power or srm")

    @app.middleware("http")
    async def count(request: Request, call_next):
        response = await call_next(request)
        REQUESTS.labels(str(response.status_code)).inc()
        return response

    return app


def create_app_from_env() -> FastAPI:  # pragma: no cover - container wiring
    import redis

    from ..common.db import Database
    from ..common.eventstore import clickhouse_store_from_settings
    from ..common.publisher import Publisher
    from ..common.settings import get_settings
    from ..common.signing import ConfigSigner

    logging.basicConfig(level=logging.INFO)
    settings = get_settings()
    pem = settings.private_key_pem()
    if not pem:
        raise SystemExit("no signing key: mount the config_signing_key secret")
    worker = Database(settings.worker_database_url)
    r = redis.Redis.from_url(settings.redis_url)
    publisher = Publisher(worker, ConfigSigner.from_pem(pem), r)
    try:
        store = clickhouse_store_from_settings(settings)
    except Exception as exc:
        log.warning("clickhouse unavailable for assignment lookups: %s", exc)
        store = None
    domain = Domain(Database(settings.database_url), publisher, worker, store)
    return create_app(domain, KeyCache(worker), settings.jwt_secret(), redis=r,
                      scheduler_interval_s=settings.scheduler_interval_s)


__all__ = ["create_app", "create_app_from_env", "Experiment"]
