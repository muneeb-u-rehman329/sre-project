import os
import tempfile
import uuid
from datetime import datetime, timedelta, timezone

import pytest

os.environ.setdefault("TRIALRUN_JWT_SECRET", "test-secret-0123456789-abcdefghijklmnop")


@pytest.fixture
def chdb_store():
    """The production ClickHouse SQL on embedded ClickHouse (chdb)."""
    from services.common.eventstore import ChdbExecutor, ClickHouseEventStore
    path = tempfile.mkdtemp(prefix="trialrun-chdb-")
    ex = ChdbExecutor(path)
    store = ClickHouseEventStore(ex)
    store.ensure_schema()
    yield store
    ex.close()


T0 = datetime(2026, 12, 1, tzinfo=timezone.utc)


def make_event(user, type_, name, t, ingest=None, variant="", value=0.0, eid=None, **extra):
    return {"event_id": eid or str(uuid.uuid4()), "org_id": 1, "environment": "prod",
            "user_id": user, "type": type_, "name": name, "variant": variant, "value": value,
            "event_time": t, "ingest_time": ingest or t + timedelta(seconds=1), **extra}


# --------------------------------------------------------------------- platform
@pytest.fixture
def platform(tmp_path):
    """Management API + publisher + key cache on SQLite and fake Redis."""
    from types import SimpleNamespace

    import fakeredis
    from fastapi.testclient import TestClient

    from services.common.bootstrap import bootstrap
    from services.common.db import Database
    from services.common.eventstore import MemoryEventStore
    from services.common.keycache import KeyCache
    from services.common.publisher import Publisher
    from services.common.schema import create_schema
    from services.common.signing import ConfigSigner
    from services.mgmt_api.app import create_app
    from services.mgmt_api.service import Domain

    db = Database(f"sqlite+pysqlite:///{tmp_path}/trialrun.db")
    create_schema(db.engine)
    server = fakeredis.FakeServer()
    redis = fakeredis.FakeRedis(server=server)
    signer = ConfigSigner.generate()
    publisher = Publisher(db, signer, redis)
    boot = bootstrap(db, "acme", {
        "growth": {"users": [("admin@acme.test", "admin", True), ("ed@acme.test", "editor", False),
                             ("viewer@acme.test", "viewer", False)],
                   "keys": [("mgmt-prod", "MANAGEMENT", "prod", True), ("mgmt-staging", "MANAGEMENT", "staging", False),
                            ("server-prod", "SERVER", "prod", False), ("client-prod", "CLIENT", "prod", False),
                            ("server-staging", "SERVER", "staging", False)]},
        "payments": {"users": [("pay@acme.test", "admin", True)],
                     "keys": [("mgmt-prod", "MANAGEMENT", "prod", True), ("server-prod", "SERVER", "prod", False)]},
    })
    store = MemoryEventStore()
    domain = Domain(db, publisher, db, store)
    keys = KeyCache(db)
    keys.reload()
    app = create_app(domain, keys, "test-secret-0123456789-abcdefghijklmnop")
    client = TestClient(app)

    def h(name: str) -> dict:
        return {"Authorization": f"Bearer {boot.keys[name]}"}

    def login(email: str) -> dict:
        r = client.post("/api/auth/login", json={"email": email, "password": "trialrun"})
        assert r.status_code == 200, r.text
        return {"Authorization": f"Bearer {r.json()['token']}"}

    return SimpleNamespace(db=db, redis=redis, redis_server=server, signer=signer, publisher=publisher,
                           boot=boot, domain=domain, keys=keys, app=app, client=client, store=store,
                           h=h, login=login)


def seed_basics(p, env="prod", key="growth/mgmt-prod"):
    """Metrics and a flag used by many tests (design doc examples)."""
    c, h = p.client, p.h(key)
    for body in ({"key": "purchase_conversion", "kind": "CONVERSION", "eventName": "purchase"},
                 {"key": "revenue", "kind": "SUM", "eventName": "purchase"},
                 {"key": "clicks", "kind": "COUNT", "eventName": "click"},
                 {"key": "page_load_ms", "kind": "MEAN", "eventName": "page_load", "direction": "decrease"}):
        r = c.post("/api/metrics", json={**body, "environment": env}, headers=h)
        assert r.status_code == 201, r.text
    r = c.post("/api/flags", json={"key": "new-checkout", "environment": env, "defaultValue": False}, headers=h)
    assert r.status_code == 201, r.text


DOC_EXPERIMENT = {
    "key": "checkout-v2", "flag": "new-checkout", "layer": "checkout", "trafficPct": 50,
    "variants": [{"key": "control", "allocationBp": 5000, "isControl": True},
                 {"key": "treatment", "allocationBp": 5000}],
    "primaryMetric": "purchase_conversion",
    "guardrails": [{"metric": "page_load_ms", "maxRelativeDrop": 0.05, "action": "AUTO_STOP"}],
    "test": {"type": "sequential", "alpha": 0.05, "cuped": True},
}
