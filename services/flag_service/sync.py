"""Background sync for the flag service (design doc 5.2).

* Redis pub/sub: a version message -> fetch the signed envelope from Redis ->
  verify -> swap. Kill messages flip the in-memory killed set immediately.
* Every 30 s and at startup: load the latest signed configs and API keys from
  PostgreSQL, so a missed message (e.g. Redis restart) heals itself.
"""
from __future__ import annotations

import asyncio
import json
import logging

from sqlalchemy import select

from ..common import bus
from ..common.db import Database
from ..common.keycache import KeyCache
from ..common.models import EnvConfig
from .store import ConfigStore

log = logging.getLogger("trialrun.flag_service.sync")


class Syncer:
    def __init__(self, store: ConfigStore, keys: KeyCache, db: Database | None, redis=None,
                 reload_s: float = 30.0):
        self.store = store
        self.keys = keys
        self.db = db
        self.redis = redis
        self.reload_s = reload_s
        self._tasks: list[asyncio.Task] = []

    def load_from_db(self) -> int:
        if self.db is None:
            return 0
        applied = 0
        with self.db.session() as s:
            for row in s.scalars(select(EnvConfig).where(EnvConfig.version > 0)).all():
                applied += self.store.apply(row.envelope())
        self.keys.reload()
        return applied

    async def load_killed(self) -> None:
        if self.redis is None:
            return
        for key in self.store.tenants():
            flags = await self.redis.smembers(bus.killed_key(*key))
            self.store.replace_killed(key, {f.decode() if isinstance(f, bytes) else f for f in flags})

    async def handle(self, channel: str, data: str) -> None:
        msg = json.loads(data)
        if channel == bus.CONFIG_CHANNEL:
            key = (int(msg["org"]), int(msg["team"]), msg["env"])
            current = self.store.get(key)
            if current and current.version >= int(msg["version"]):
                return
            env = await self.redis.get(bus.config_key(*key)) if self.redis else None
            if env is None or not self.store.apply(env):
                await asyncio.to_thread(self.load_from_db)
        elif channel == bus.KILL_CHANNEL:
            self.store.set_killed((int(msg["org"]), int(msg["team"]), msg["env"]), msg["flag"],
                                  bool(msg.get("killed", True)))
        elif channel == bus.KEYS_CHANNEL:
            await asyncio.to_thread(self.keys.reload)

    async def _pubsub_loop(self) -> None:
        backoff = 0.5
        while True:
            try:
                pubsub = self.redis.pubsub()
                await pubsub.subscribe(bus.CONFIG_CHANNEL, bus.KILL_CHANNEL, bus.KEYS_CHANNEL)
                await asyncio.to_thread(self.load_from_db)  # catch up on anything missed
                await self.load_killed()
                backoff = 0.5
                async for message in pubsub.listen():
                    if message.get("type") != "message":
                        continue
                    ch = message["channel"]
                    ch = ch.decode() if isinstance(ch, bytes) else ch
                    data = message["data"]
                    data = data.decode() if isinstance(data, bytes) else data
                    try:
                        await self.handle(ch, data)
                    except Exception:
                        log.exception("bad message on %s", ch)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("redis subscription lost (%s); retrying", exc)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 5.0)

    async def _periodic_loop(self) -> None:
        while True:
            await asyncio.sleep(self.reload_s)
            try:
                await asyncio.to_thread(self.load_from_db)
                await self.load_killed()
            except Exception as exc:
                log.warning("periodic reload failed: %s", exc)

    async def start(self) -> None:
        try:
            await asyncio.to_thread(self.load_from_db)
        except Exception as exc:
            log.warning("initial load failed: %s", exc)
        if self.redis is not None:
            self._tasks.append(asyncio.create_task(self._pubsub_loop()))
        if self.db is not None:
            self._tasks.append(asyncio.create_task(self._periodic_loop()))

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
