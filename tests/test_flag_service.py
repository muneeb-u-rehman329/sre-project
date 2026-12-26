"""Flag service: verified in-memory configs, evaluate endpoint, key scoping, kill fast path."""
import asyncio
import json

import fakeredis
from fastapi.testclient import TestClient
from sqlalchemy import select

from services.common.models import EnvConfig
from services.flag_service.app import create_app
from services.flag_service.store import ConfigStore
from services.flag_service.sync import Syncer
from tests.conftest import DOC_EXPERIMENT, seed_basics


def flag_client(platform):
    store = ConfigStore(platform.signer.public_key_b64())
    syncer = Syncer(store, platform.keys, platform.db)
    syncer.load_from_db()
    return store, syncer, TestClient(create_app(store, platform.keys))


def test_evaluate_matches_design_doc_shape(platform):
    seed_basics(platform)
    h = platform.h("growth/mgmt-prod")
    platform.client.post("/api/experiments", json={**DOC_EXPERIMENT, "trafficPct": 100}, headers=h)
    platform.client.post("/api/experiments/e-1/start", headers=h)
    _, _, fc = flag_client(platform)
    r = fc.get("/api/flags/new-checkout/evaluate?user_id=u-42&country=PK&plan=pro",
               headers=platform.h("growth/server-prod"))
    assert r.status_code == 200, r.text
    body = r.json()
    assert set(body) >= {"flag", "value", "variant", "reason", "configVersion"}
    assert body["reason"] == "experiment:checkout-v2" and body["value"] == (body["variant"] == "treatment")
    # client keys may evaluate but not read rules
    assert fc.get("/api/flags/new-checkout/evaluate?user_id=u-42", headers=platform.h("growth/client-prod")).status_code == 200
    assert fc.get("/api/config", headers=platform.h("growth/client-prod")).status_code == 403


def test_cross_environment_and_cross_team_keys_rejected(platform):
    seed_basics(platform)
    _, _, fc = flag_client(platform)
    r = fc.get("/api/flags/new-checkout/evaluate?user_id=u1&environment=staging",
               headers=platform.h("growth/server-prod"))
    assert r.status_code == 403
    assert fc.get("/api/flags/new-checkout/evaluate?user_id=u1", headers=platform.h("growth/server-staging")).status_code in (404, 503)
    assert fc.get("/api/flags/new-checkout/evaluate?user_id=u1", headers=platform.h("payments/server-prod")).status_code in (404, 503)
    assert fc.get("/api/flags/new-checkout/evaluate?user_id=u1").status_code == 401


def test_config_etag_and_tampered_or_older_configs_rejected(platform):
    seed_basics(platform)
    store, _, fc = flag_client(platform)
    r = fc.get("/api/config", headers=platform.h("growth/server-prod"))
    etag = r.headers["etag"]
    assert r.status_code == 200 and r.headers["cache-control"] == "public, max-age=1"
    assert fc.get("/api/config", headers={**platform.h("growth/server-prod"), "If-None-Match": etag}).status_code == 304
    good = json.loads(r.text)
    raw = bytearray(good["payload"].encode())
    raw[raw.index(b'"defaultValue":false') + len('"defaultValue":')] ^= 0x01  # one flipped byte
    tampered = {**good, "payload": raw.decode(), }
    bumped = json.loads(good["payload"])
    bumped["version"] += 100
    forged = {**good, "payload": json.dumps(bumped)}  # newer version, old signature
    key = (1, platform.boot.teams["growth"], "prod")
    before = store.get(key).version
    assert not store.apply(tampered) and not store.apply(forged) and not store.apply(good)
    assert store.get(key).version == before


def test_kill_message_applies_before_signed_config(platform):
    seed_basics(platform)
    store, syncer, fc = flag_client(platform)
    team = platform.boot.teams["growth"]
    asyncio.run(syncer.handle("trialrun:kill", json.dumps({"org": 1, "team": team, "env": "prod",
                                                           "flag": "new-checkout", "killed": True})))
    r = fc.get("/api/flags/new-checkout/evaluate?user_id=u1", headers=platform.h("growth/server-prod"))
    assert r.json()["reason"] == "killed"


def test_redis_config_message_swaps_config(platform):
    seed_basics(platform)
    server = platform.redis_server
    store = ConfigStore(platform.signer.public_key_b64())
    syncer = Syncer(store, platform.keys, platform.db, fakeredis.aioredis.FakeRedis(server=server))
    syncer.load_from_db()
    team = platform.boot.teams["growth"]
    v0 = store.get((1, team, "prod")).version
    platform.client.patch("/api/flags/new-checkout?environment=prod", json={"enabled": False},
                          headers=platform.h("growth/mgmt-prod"))
    with platform.db.session() as s:
        v1 = s.scalar(select(EnvConfig.version).where(EnvConfig.team_id == team, EnvConfig.environment == "prod"))
    asyncio.run(syncer.handle("trialrun:config", json.dumps({"org": 1, "team": team, "env": "prod", "version": v1})))
    assert store.get((1, team, "prod")).version == v1 > v0
