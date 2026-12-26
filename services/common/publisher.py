"""Publish a new signed config version (design doc 5.2, step 1).

1. Lock the (org, team, environment) config row, bump the version.
2. Build the config from committed state, sign it with Ed25519, store it.
3. After commit: SET the envelope in Redis and PUBLISH the version number.

Redis failures never fail the API call: flag services reload the latest
version from PostgreSQL every 30 s. The row lock makes versions strictly
increasing and guarantees the highest version reflects the latest state.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from . import bus
from .config_builder import build_config
from .db import Database
from .models import EnvConfig
from .signing import ConfigSigner

log = logging.getLogger("trialrun.publisher")


class Publisher:
    def __init__(self, db: Database, signer: ConfigSigner, redis=None):
        self.db = db
        self.signer = signer
        self.redis = redis

    def publish(self, org_id: int, team_id: int, environment: str) -> int:
        for attempt in range(3):
            try:
                version, envelope = self._publish_tx(org_id, team_id, environment)
                break
            except IntegrityError:  # two publishers created the first row at once
                if attempt == 2:
                    raise
        self._broadcast(org_id, team_id, environment, version, envelope)
        return version

    def _publish_tx(self, org_id: int, team_id: int, environment: str) -> tuple[int, dict]:
        with self.db.session() as s:
            row = s.scalar(select(EnvConfig).where(
                EnvConfig.org_id == org_id, EnvConfig.team_id == team_id,
                EnvConfig.environment == environment).with_for_update())
            if row is None:
                row = EnvConfig(org_id=org_id, team_id=team_id, environment=environment, version=0)
                s.add(row)
                s.flush()
            now = datetime.now(timezone.utc)
            version = row.version + 1
            config = build_config(s, org_id, team_id, environment, version, now)
            env = self.signer.envelope(config)
            row.version = version
            row.payload = env["payload"]
            row.signature = env["sig"]
            row.key_id = env["kid"]
            row.issued_at = now
            row.needs_publish = False
        return version, env

    def _broadcast(self, org: int, team: int, env: str, version: int, envelope: dict) -> None:
        if self.redis is None:
            return
        try:
            pipe = self.redis.pipeline()
            pipe.set(bus.config_key(org, team, env), json.dumps(envelope))
            pipe.publish(bus.CONFIG_CHANNEL, json.dumps(
                {"org": org, "team": team, "env": env, "version": version}))
            pipe.execute()
        except Exception as exc:  # pragma: no cover - exercised in integration
            log.warning("redis broadcast failed (services will reload from postgres): %s", exc)

    def fast_kill(self, org: int, team: int, env: str, flag_key: str, killed: bool = True) -> None:
        """Kill switch fast path: Redis first, before any database work."""
        if self.redis is None:
            return
        try:
            pipe = self.redis.pipeline()
            if killed:
                pipe.sadd(bus.killed_key(org, team, env), flag_key)
            else:
                pipe.srem(bus.killed_key(org, team, env), flag_key)
            pipe.publish(bus.KILL_CHANNEL, json.dumps(
                {"org": org, "team": team, "env": env, "flag": flag_key, "killed": killed}))
            pipe.execute()
        except Exception as exc:  # pragma: no cover
            log.warning("redis kill publish failed: %s", exc)

    def notify(self, channel: str, message: dict) -> None:
        if self.redis is None:
            return
        try:
            self.redis.publish(channel, json.dumps(message))
        except Exception as exc:  # pragma: no cover
            log.warning("redis publish failed: %s", exc)

    def publish_pending(self) -> int:
        """Safety sweep: publish every config marked needs_publish (lost Redis requests)."""
        with self.db.session() as s:
            rows = s.execute(select(EnvConfig.org_id, EnvConfig.team_id, EnvConfig.environment)
                             .where(EnvConfig.needs_publish.is_(True))).all()
        for org, team, env in rows:
            self.publish(org, team, env)
        return len(rows)


def mark_needs_publish(s: Session, org_id: int, team_id: int, environment: str) -> None:
    """Record, inside the caller's transaction, that this environment needs a new signed config."""
    row = s.scalar(select(EnvConfig).where(EnvConfig.org_id == org_id, EnvConfig.team_id == team_id,
                                           EnvConfig.environment == environment))
    if row is None:
        s.add(EnvConfig(org_id=org_id, team_id=team_id, environment=environment, version=0,
                        needs_publish=True))
    else:
        row.needs_publish = True


class RemotePublisher:
    """Used by services that do not hold the private key: asks the management API to publish."""

    def __init__(self, redis):
        self.redis = redis

    def publish(self, org_id: int, team_id: int, environment: str) -> None:
        try:
            self.redis.publish(bus.PUBLISH_CHANNEL, json.dumps(
                {"org": org_id, "team": team_id, "env": environment}))
        except Exception as exc:  # pragma: no cover - the 10 s sweep will catch it
            log.warning("publish request failed (sweep will retry): %s", exc)
