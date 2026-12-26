"""Ingest API: 202 on a valid batch, 401/422/413 on bad input, 429 when the pipeline is full."""
import uuid

from fastapi.testclient import TestClient

from services.common.broker import MemoryBroker, MemoryProducer
from services.consumer.worker import parse
from services.ingest_api.app import create_app

DOC_BATCH = [
    {"eventId": str(uuid.uuid4()), "userId": "u-42", "type": "exposure", "name": "checkout-v2",
     "variant": "treatment", "time": "2026-12-13T10:15:02.120Z"},
    {"eventId": str(uuid.uuid4()), "userId": "u-42", "type": "metric", "name": "purchase", "value": 59.0,
     "time": "2026-12-13T10:17:40.000Z"},
]


def test_ingest_accepts_doc_example(platform):
    broker = MemoryBroker()
    c = TestClient(create_app(platform.keys, MemoryProducer(broker)))
    r = c.post("/api/events", json=DOC_BATCH, headers=platform.h("growth/client-prod"))
    assert r.status_code == 202 and r.json() == {"accepted": 2}
    rows = [parse(m.value) for p in broker.log for m in p]
    assert {r["environment"] for r in rows} == {"prod"} and {r["org_id"] for r in rows} == {1}
    assert any(r["type"] == "exposure" and r["variant"] == "treatment" for r in rows)


def test_ingest_rejects_bad_requests(platform):
    broker = MemoryBroker(capacity=3)
    c = TestClient(create_app(platform.keys, MemoryProducer(broker)))
    h = platform.h("growth/server-prod")
    assert c.post("/api/events", json=DOC_BATCH).status_code == 401
    assert c.post("/api/events", json=DOC_BATCH, headers=platform.h("growth/mgmt-prod")).status_code == 401
    bad = [{**DOC_BATCH[0], "variant": None}]
    assert c.post("/api/events", json=bad, headers=h).status_code == 422
    assert c.post("/api/events", json=[DOC_BATCH[1]] * 1001, headers=h).status_code == 413
    assert c.post("/api/events", json=DOC_BATCH, headers=h).status_code == 202
    r = c.post("/api/events", json=DOC_BATCH, headers=h)  # capacity 3: pipeline full
    assert r.status_code == 429 and r.headers["retry-after"] == "1"
