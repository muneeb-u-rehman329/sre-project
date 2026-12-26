"""Flag evaluation service (FastAPI).

GET /api/flags/{key}/evaluate   evaluate one flag for a user context (server or client key)
GET /api/config                 signed environment config for server SDKs (ETag = version)
GET /api/flags/{key}/config     the signed config containing that flag (server keys)
GET /api/stream                 server-sent events: pushes each new signed config

No database call happens on any request path: configs and API keys are in memory.
"""
from __future__ import annotations

import asyncio
import json
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse
from prometheus_client import CONTENT_TYPE_LATEST, Counter, generate_latest

from ..common import bus
from ..common.auth import bearer
from ..common.keycache import KeyCache, KeyInfo
from .store import ConfigStore, TenantKey

log = logging.getLogger("trialrun.flag_service")
EVALS = Counter("trialrun_flag_evaluations_total", "Flag evaluations", ["reason"])
RESERVED_PARAMS = {"user_id", "environment"}


def create_app(store: ConfigStore, keys: KeyCache, syncer=None, redis=None,
               heartbeat_s: float = 15.0) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if syncer is not None:
            await syncer.start()
        yield
        if syncer is not None:
            await syncer.stop()

    app = FastAPI(title="TrialRun flag service", lifespan=lifespan)
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["GET"],
                       allow_headers=["Authorization", "If-None-Match"], expose_headers=["ETag"])
    app.state.store = store
    app.state.keys = keys

    def authenticate(authorization: str | None, environment: str | None = None,
                     server_only: bool = False) -> KeyInfo:
        info = keys.lookup(bearer(authorization))
        if info is None or info.kind not in ("SERVER", "CLIENT"):
            raise HTTPException(401, "missing or invalid SDK key")
        if environment is not None and environment != info.environment:
            raise HTTPException(403, f"key is scoped to environment {info.environment!r}")
        if server_only and info.kind != "SERVER":
            raise HTTPException(403, "client keys cannot read flag rules; use /evaluate")
        return info

    def tenant(info: KeyInfo) -> TenantKey:
        return (info.org_id, info.team_id, info.environment)

    async def sticky(info: KeyInfo, snap_config: dict, flag: str, ev, uid: str):
        """Bandit mode: a user who saw a variant keeps it for sticky_hours (Redis)."""
        if redis is None or not ev.in_experiment or not ev.sticky_hours:
            return ev
        k = bus.sticky_key(info.org_id, info.environment, ev.experiment, uid)
        try:
            held = await redis.get(k)
            held = held.decode() if isinstance(held, bytes) else held
            if held and held != ev.variant:
                for v in snap_config["flags"][flag]["experiment"]["variants"]:
                    if v["key"] == held:
                        ev.variant, ev.value = held, v.get("value")
                        return ev
            if not held:
                await redis.set(k, ev.variant, ex=int(ev.sticky_hours * 3600), nx=True)
        except Exception as exc:  # stickiness is best-effort; evaluation must not fail
            log.debug("sticky lookup failed: %s", exc)
        return ev

    @app.get("/healthz")
    async def healthz():
        return {"ok": True, "tenants": len(store.tenants())}

    @app.get("/metrics")
    async def metrics():
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.get("/api/flags/{key}/evaluate")
    async def evaluate(key: str, request: Request, user_id: str | None = None,
                       environment: str | None = None, authorization: str | None = Header(None)):
        info = authenticate(authorization, environment)
        ctx = {k: v for k, v in request.query_params.items() if k not in RESERVED_PARAMS}
        ctx["user_id"] = user_id
        t = tenant(info)
        snap = store.get(t)
        if snap is None:
            raise HTTPException(503, "config not loaded yet for this environment")
        ev = store.evaluate(t, key, ctx)
        if ev.reason == "flag_not_found":
            raise HTTPException(404, f"flag {key!r} not found in {info.environment}")
        if user_id:
            ev = await sticky(info, snap.config, key, ev, user_id)
        EVALS.labels(ev.reason.split(":")[0]).inc()
        return ev.to_dict()

    def config_response(info: KeyInfo, if_none_match: str | None, flag: str | None = None):
        snap = store.get(tenant(info))
        if snap is None:
            raise HTTPException(503, "config not loaded yet for this environment")
        if flag is not None and flag not in snap.config.get("flags", {}):
            raise HTTPException(404, f"flag {flag!r} not found")
        etag = f'"{snap.version}"'
        headers = {"ETag": etag, "Cache-Control": "public, max-age=1", "Vary": "Authorization"}
        if if_none_match == etag:
            return Response(status_code=304, headers=headers)
        return Response(snap.envelope_json, media_type="application/json", headers=headers)

    @app.get("/api/config")
    async def config(authorization: str | None = Header(None), if_none_match: str | None = Header(None)):
        return config_response(authenticate(authorization, server_only=True), if_none_match)

    @app.get("/api/flags/{key}/config")
    async def flag_config(key: str, authorization: str | None = Header(None),
                          if_none_match: str | None = Header(None)):
        # The signature covers the whole environment config; the SDK verifies it and reads the flag.
        return config_response(authenticate(authorization, server_only=True), if_none_match, flag=key)

    @app.get("/api/stream")
    async def stream(request: Request, authorization: str | None = Header(None)):
        info = authenticate(authorization)
        t = tenant(info)
        q = store.subscribe(t)

        def frame(snap) -> str:
            if info.kind == "SERVER":
                return f"event: config\ndata: {snap.envelope_json}\n\n"
            return f"event: version\ndata: {json.dumps({'version': snap.version})}\n\n"

        async def gen():
            try:
                snap = store.get(t)
                if snap is not None:
                    yield frame(snap)
                while True:
                    if await request.is_disconnected():
                        break
                    try:
                        snap = await asyncio.wait_for(q.get(), timeout=heartbeat_s)
                        yield frame(snap)
                    except asyncio.TimeoutError:
                        yield ": ping\n\n"
            finally:
                store.unsubscribe(t, q)

        return StreamingResponse(gen(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.exception_handler(HTTPException)
    async def http_error(_req, exc: HTTPException):
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)

    return app


def create_app_from_env() -> FastAPI:  # pragma: no cover - wiring for the container
    import redis.asyncio as aioredis

    from ..common.db import Database
    from ..common.settings import get_settings
    from .sync import Syncer

    logging.basicConfig(level=logging.INFO)
    settings = get_settings()
    public_key = settings.public_key()
    if not public_key:
        raise SystemExit("no public key: set TRIALRUN_PUBLIC_KEY or TRIALRUN_PUBLIC_KEY_FILE")
    store = ConfigStore(public_key)
    db = Database(settings.worker_database_url)
    keys = KeyCache(db)
    redis = aioredis.from_url(settings.redis_url)
    syncer = Syncer(store, keys, db, redis, settings.config_reload_s)
    return create_app(store, keys, syncer, redis)


__all__ = ["create_app", "create_app_from_env", "PlainTextResponse"]
