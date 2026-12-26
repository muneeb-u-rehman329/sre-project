"""In-memory config store of the flag service.

Holds the verified config of every (org, team, environment). Swapping in a new
config is one dict assignment; requests never wait for a database. Configs
are accepted only with a valid Ed25519 signature and a version newer than the
one held, so late, repeated or forged messages are harmless.
"""
from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from datetime import datetime

from prometheus_client import Counter, Gauge, Histogram

from trialrun_sdk.evaluate import Evaluation, evaluate_flag
from trialrun_sdk.signing import InvalidConfig, load_public_key, verify_envelope

TenantKey = tuple[int, int, str]

APPLIED = Counter("trialrun_flag_config_applied_total", "Configs swapped in")
REJECTED = Counter("trialrun_flag_config_rejected_total", "Configs rejected (bad signature/format)")
VERSION = Gauge("trialrun_flag_config_version", "Config version held", ["org", "team", "env"])
PROPAGATION = Histogram("trialrun_flag_propagation_seconds", "Time from signing to swap-in",
                        buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2, 3, 5, 10, 30))


@dataclass
class Snapshot:
    version: int
    config: dict
    envelope_json: str
    applied_at: float = field(default_factory=time.time)


class ConfigStore:
    def __init__(self, public_key) -> None:
        self.public_key = load_public_key(public_key)
        self._snapshots: dict[TenantKey, Snapshot] = {}
        self._killed: dict[TenantKey, set[str]] = {}
        self._listeners: dict[TenantKey, set[asyncio.Queue]] = {}

    @staticmethod
    def key_of(config: dict) -> TenantKey:
        return int(config["orgId"]), int(config["teamId"]), str(config["environment"])

    def apply(self, envelope: dict | str | bytes) -> bool:
        try:
            config = verify_envelope(envelope, self.public_key)
            key = self.key_of(config)
        except (InvalidConfig, KeyError, ValueError):
            REJECTED.inc()
            return False
        current = self._snapshots.get(key)
        if current is not None and config["version"] <= current.version:
            return False
        env_json = envelope if isinstance(envelope, str) else (
            envelope.decode() if isinstance(envelope, bytes) else json.dumps(envelope))
        snap = Snapshot(config["version"], config, env_json)
        self._snapshots[key] = snap
        APPLIED.inc()
        VERSION.labels(str(key[0]), str(key[1]), key[2]).set(snap.version)
        try:
            issued = datetime.fromisoformat(config["issuedAt"].replace("Z", "+00:00")).timestamp()
            PROPAGATION.observe(max(0.0, time.time() - issued))
        except (KeyError, ValueError):
            pass
        for q in list(self._listeners.get(key, ())):
            try:
                q.put_nowait(snap)
            except asyncio.QueueFull:
                pass
        return True

    def get(self, key: TenantKey) -> Snapshot | None:
        return self._snapshots.get(key)

    def tenants(self) -> list[TenantKey]:
        return list(self._snapshots)

    # ---- kill switch fast path (set from Redis before the signed config arrives)
    def set_killed(self, key: TenantKey, flag: str, killed: bool) -> None:
        s = self._killed.setdefault(key, set())
        (s.add if killed else s.discard)(flag)

    def replace_killed(self, key: TenantKey, flags: set[str]) -> None:
        self._killed[key] = set(flags)

    def is_killed(self, key: TenantKey, flag: str) -> bool:
        return flag in self._killed.get(key, ())

    def evaluate(self, key: TenantKey, flag: str, ctx: dict) -> Evaluation | None:
        snap = self._snapshots.get(key)
        if snap is None:
            return None
        return evaluate_flag(snap.config, flag, ctx, killed_override=self.is_killed(key, flag))

    # ---- SSE listeners
    def subscribe(self, key: TenantKey) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=16)
        self._listeners.setdefault(key, set()).add(q)
        return q

    def unsubscribe(self, key: TenantKey, q: asyncio.Queue) -> None:
        self._listeners.get(key, set()).discard(q)
