"""Event ingestion API: validate a batch (<= 1,000 events), write it to Kafka,
answer 202. No database work on the request path; 429 when the pipeline is full."""
from __future__ import annotations

import logging
import math
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Literal
from uuid import UUID

import orjson
from fastapi import FastAPI, Header, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, generate_latest
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, field_validator, model_validator
from pydantic.alias_generators import to_camel

from ..common.auth import bearer
from ..common.broker import Backpressure
from ..common.keycache import KeyCache

log = logging.getLogger("trialrun.ingest")
MAX_BATCH = 1000
EVENTS = Counter("trialrun_ingest_events_total", "Events accepted")
BATCHES = Counter("trialrun_ingest_batches_total", "Batches accepted")
REJECTED = Counter("trialrun_ingest_rejected_total", "Rejected batches", ["reason"])
PENDING = Gauge("trialrun_ingest_producer_pending", "Messages waiting in the Kafka producer queue")


class EventIn(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="ignore")
    event_id: UUID
    user_id: str = Field(min_length=1, max_length=256)
    type: Literal["exposure", "metric"]
    name: str = Field(min_length=1, max_length=120)
    variant: str | None = Field(default=None, max_length=64)
    value: float = 0.0
    time: datetime
    platform: str | None = Field(default=None, max_length=32)
    country: str | None = Field(default=None, max_length=8)
    sdk_version: str | None = Field(default=None, max_length=32)

    @field_validator("value")
    @classmethod
    def finite(cls, v: float) -> float:
        if not math.isfinite(v):
            raise ValueError("value must be finite")
        return v

    @model_validator(mode="after")
    def exposure_has_variant(self):
        if self.type == "exposure" and not self.variant:
            raise ValueError("exposure events need a variant")
        if "," in self.name:
            raise ValueError("event names cannot contain commas")
        return self


BATCH = TypeAdapter(list[EventIn])


def to_record(e: EventIn, org_id: int, environment: str, ingest_ms: int) -> tuple[bytes, bytes]:
    t = e.time if e.time.tzinfo else e.time.replace(tzinfo=timezone.utc)
    value = {"event_id": str(e.event_id), "org_id": org_id, "environment": environment,
             "user_id": e.user_id, "type": e.type, "name": e.name, "variant": e.variant or "",
             "value": e.value, "event_time": int(t.timestamp() * 1000), "ingest_time": ingest_ms,
             "platform": e.platform or "", "country": e.country or "", "sdk_version": e.sdk_version or ""}
    return e.user_id.encode(), orjson.dumps(value)


def create_app(keys: KeyCache, producer, key_reload_s: float | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_app):
        import asyncio

        async def reload_keys():
            while True:
                try:
                    await asyncio.to_thread(keys.reload)
                except Exception as exc:
                    log.warning("key reload failed: %s", exc)
                await asyncio.sleep(key_reload_s)
        task = asyncio.create_task(reload_keys()) if key_reload_s else None
        yield
        if task:
            task.cancel()

    app = FastAPI(title="TrialRun ingest API", lifespan=lifespan)
    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["POST"],
                       allow_headers=["Authorization", "Content-Type"])

    @app.get("/healthz")
    async def healthz():
        return {"ok": True}

    @app.get("/metrics")
    async def metrics():
        PENDING.set(producer.pending())
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    @app.post("/api/events", status_code=202)
    async def ingest(request: Request, authorization: str | None = Header(None)):
        info = keys.lookup(bearer(authorization))
        if info is None or info.kind not in ("SERVER", "CLIENT"):
            REJECTED.labels("auth").inc()
            return JSONResponse({"error": "missing or invalid SDK key"}, status_code=401)
        try:
            body = orjson.loads(await request.body())
        except orjson.JSONDecodeError:
            REJECTED.labels("json").inc()
            return JSONResponse({"error": "body is not JSON"}, status_code=400)
        if isinstance(body, dict):
            body = body.get("events")
        if not isinstance(body, list):
            return JSONResponse({"error": "expected a JSON array of events"}, status_code=422)
        if len(body) > MAX_BATCH:
            REJECTED.labels("too_large").inc()
            return JSONResponse({"error": f"at most {MAX_BATCH} events per request"}, status_code=413)
        try:
            events = BATCH.validate_python(body)
        except ValidationError as exc:
            REJECTED.labels("invalid").inc()
            return JSONResponse({"error": "invalid events",
                                 "details": exc.errors(include_url=False, include_input=False,
                                                        include_context=False)[:10]},
                                status_code=422)
        ingest_ms = int(time.time() * 1000)
        records = [to_record(e, info.org_id, info.environment, ingest_ms) for e in events]
        try:
            producer.send(records)
        except Backpressure:
            REJECTED.labels("backpressure").inc()
            return JSONResponse({"error": "pipeline is full, retry shortly"}, status_code=429,
                                headers={"Retry-After": "1"})
        EVENTS.inc(len(records))
        BATCHES.inc()
        return {"accepted": len(records)}

    return app


def create_app_from_env() -> FastAPI:  # pragma: no cover - container wiring
    from ..common.broker import KafkaProducer
    from ..common.db import Database
    from ..common.settings import get_settings

    logging.basicConfig(level=logging.INFO)
    s = get_settings()
    keys = KeyCache(Database(s.worker_database_url))
    return create_app(keys, KafkaProducer(s.kafka_bootstrap, s.kafka_topic, s.ingest_max_pending),
                      key_reload_s=s.config_reload_s)
