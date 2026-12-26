"""Design doc 5.2: a flag change reaches SDKs within 5 seconds (p99), and so does the
kill switch. Real HTTP flag service (uvicorn), SSE + 3 s polling, 50 Python SDKs."""
import socket
import threading
import time

import fakeredis
import pytest
import uvicorn

from services.flag_service.app import create_app
from services.flag_service.store import ConfigStore
from services.flag_service.sync import Syncer
from tests.conftest import seed_basics
from trialrun_sdk.client import TrialRunClient


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def flag_server(platform):
    seed_basics(platform)
    store = ConfigStore(platform.signer.public_key_b64())
    aredis = fakeredis.aioredis.FakeRedis(server=platform.redis_server)
    syncer = Syncer(store, platform.keys, platform.db, aredis, reload_s=30)
    app = create_app(store, platform.keys, syncer, aredis, heartbeat_s=1.0)
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning",
                                           timeout_graceful_shutdown=1))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}", store
    server.should_exit = True


def measure(platform, base_url, n, stream, change):
    """Every client logs (version, arrival time); latency = first arrival of the new version."""
    log: dict[int, list[tuple[int, float]]] = {i: [] for i in range(n)}

    def watcher(i):
        return lambda version: log[i].append((version, time.time()))

    clients = [TrialRunClient(platform.boot.keys["growth/server-prod"], base_url, platform.signer.public_key_b64(),
                              stream=stream, poll_interval=3.0, send_events=False, on_config_change=watcher(i))
               for i in range(n)]
    try:
        assert all(c.config_version > 0 for c in clients)
        time.sleep(1.0)  # let streams connect
        t0 = time.time()
        target = change()
        deadline = t0 + 8
        while time.time() < deadline and not all(c.config_version >= target for c in clients):
            time.sleep(0.02)
        lat = sorted(min(t for v, t in log[i] if v >= target) - t0
                     for i in range(n) if any(v >= target for v, _ in log[i]))
        return lat, clients
    finally:
        for c in clients:
            c._stop.set()


def p99(lat):
    return lat[min(len(lat) - 1, int(0.99 * len(lat)))]


def test_flag_change_and_kill_reach_50_sdks_within_5s(platform, flag_server):
    base_url, _ = flag_server
    h = platform.h("growth/mgmt-prod")

    def change():
        r = platform.client.patch("/api/flags/new-checkout?environment=prod", json={"defaultValue": True}, headers=h)
        return r.json()["configVersion"]

    lat, clients = measure(platform, base_url, 50, True, change)
    assert len(lat) == 50 and p99(lat) < 5.0, lat
    assert all(c.evaluate("new-checkout", "u1").value is True for c in clients)

    def kill():
        return platform.client.post("/api/flags/new-checkout/kill", json={"reason": "test"}, headers=h).json()["configVersion"]

    lat, clients = measure(platform, base_url, 50, True, kill)
    assert len(lat) == 50 and p99(lat) < 5.0, lat
    assert all(c.evaluate("new-checkout", "u1").reason == "killed" for c in clients)


def test_polling_fallback_alone_is_within_5s(platform, flag_server):
    base_url, _ = flag_server
    h = platform.h("growth/mgmt-prod")

    def change():
        r = platform.client.patch("/api/flags/new-checkout?environment=prod", json={"enabled": False}, headers=h)
        return r.json()["configVersion"]

    lat, _ = measure(platform, base_url, 20, False, change)
    assert len(lat) == 20 and p99(lat) < 5.0, lat
