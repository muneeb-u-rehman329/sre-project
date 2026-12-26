"""One-shot initialisation of the Docker Compose stack (the `init` service).

Idempotent; safe to run on every `docker compose up`:
  1. signing key pair + JWT secret (private key only on the secrets volume, which
     only init and mgmt-api mount; the public key goes on a separate volume)
  2. PostgreSQL schema, roles, row-level security, append-only audit log
  3. ClickHouse events table and the assignments view
  4. Kafka topic with 6 partitions
  5. demo organisation, teams, users and API keys (raw keys written once to
     /run/demo/keys.json for the seed tool, loadgen and demo scripts)
"""
from __future__ import annotations

import base64
import json
import logging
import os
import secrets
import sys
import time
from pathlib import Path

log = logging.getLogger("trialrun.init")

SECRETS_DIR = Path(os.environ.get("TRIALRUN_SECRETS_DIR", "/run/secrets"))
PUBLIC_DIR = Path(os.environ.get("TRIALRUN_PUBLIC_DIR", "/run/config"))
DEMO_KEYS = Path(os.environ.get("TRIALRUN_DEMO_KEYS", "/run/demo/keys.json"))
ORG = os.environ.get("TRIALRUN_DEMO_ORG", "acme")
APP_PW = os.environ.get("TRIALRUN_APP_DB_PASSWORD", "app")
WORKER_PW = os.environ.get("TRIALRUN_WORKER_DB_PASSWORD", "worker")

TEAMS = {
    "growth": {
        "require_prod_approval": True,
        "users": [("admin@acme.test", "admin", True), ("ed@acme.test", "editor", False),
                  ("viewer@acme.test", "viewer", False)],
        "keys": [("mgmt-prod", "MANAGEMENT", "prod", True), ("mgmt-staging", "MANAGEMENT", "staging", False),
                 ("server-prod", "SERVER", "prod", False), ("client-prod", "CLIENT", "prod", False),
                 ("server-staging", "SERVER", "staging", False)],
    },
    "payments": {
        "require_prod_approval": True,
        "users": [("pay@acme.test", "admin", True)],
        "keys": [("mgmt-prod", "MANAGEMENT", "prod", True), ("server-prod", "SERVER", "prod", False)],
    },
}


def retry(what: str, fn, attempts: int = 90, delay: float = 2.0):
    for i in range(attempts):
        try:
            return fn()
        except Exception as exc:  # noqa: BLE001 - waiting for a dependency to come up
            if i == attempts - 1:
                raise
            log.info("waiting for %s (%s)", what, str(exc).splitlines()[0][:120])
            time.sleep(delay)


def ensure_keys() -> None:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

    priv_path = SECRETS_DIR / "config_signing_key"
    pub_path = PUBLIC_DIR / "signing_key.pub"
    jwt_path = SECRETS_DIR / "jwt_secret"
    if not priv_path.exists():
        key = Ed25519PrivateKey.generate()
        pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.NoEncryption())
        priv_path.write_bytes(pem)
        priv_path.chmod(0o600)
        log.info("generated a new Ed25519 config signing key")
    key = serialization.load_pem_private_key(priv_path.read_bytes(), password=None)
    raw = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    pub_path.write_text(base64.b64encode(raw).decode() + "\n")
    if not jwt_path.exists():
        jwt_path.write_text(secrets.token_urlsafe(48))
        jwt_path.chmod(0o600)


def ensure_postgres(settings) -> None:
    from sqlalchemy import text

    from services.common.db import Database
    from services.common.schema import create_schema

    admin = Database(settings.admin_database_url)
    retry("postgres", lambda: admin.engine.connect().execute(text("SELECT 1")).close())
    create_schema(admin.engine, APP_PW, WORKER_PW)
    admin.dispose()
    log.info("postgres schema, roles and row-level security ready")


def ensure_clickhouse(settings) -> None:
    from services.common.eventstore import clickhouse_store_from_settings
    retry("clickhouse", lambda: clickhouse_store_from_settings(settings))
    log.info("clickhouse events table ready")


def ensure_kafka(settings) -> None:
    from confluent_kafka.admin import AdminClient, NewTopic

    admin = AdminClient({"bootstrap.servers": settings.kafka_bootstrap})
    retry("kafka", lambda: admin.list_topics(timeout=5))
    if settings.kafka_topic in admin.list_topics(timeout=10).topics:
        log.info("kafka topic %s exists", settings.kafka_topic)
        return
    fut = admin.create_topics([NewTopic(settings.kafka_topic, num_partitions=settings.kafka_partitions,
                                        replication_factor=1,
                                        config={"compression.type": "producer", "retention.ms": "86400000"})])
    for f in fut.values():
        try:
            f.result(30)
        except Exception as exc:  # already created by a concurrent run
            if "TOPIC_ALREADY_EXISTS" not in str(exc):
                raise
    log.info("kafka topic %s created with %d partitions", settings.kafka_topic, settings.kafka_partitions)


def ensure_org(settings) -> None:
    from sqlalchemy import select

    from services.common.bootstrap import bootstrap
    from services.common.db import Database
    from services.common.models import Org

    worker = Database(settings.worker_database_url)
    with worker.session() as s:
        exists = s.scalar(select(Org.id).where(Org.name == ORG)) is not None
    if exists and DEMO_KEYS.exists():
        log.info("organisation %r already set up; keys in %s", ORG, DEMO_KEYS)
        return
    if exists:
        log.warning("organisation exists but %s is missing; adding a fresh set of demo keys", DEMO_KEYS)
    out = bootstrap(worker, ORG, TEAMS)
    DEMO_KEYS.parent.mkdir(parents=True, exist_ok=True)
    DEMO_KEYS.write_text(json.dumps({"org_id": out.org_id, "teams": out.teams, "keys": out.keys}, indent=2))
    log.info("created organisation %r with teams %s; dashboard login admin@acme.test / trialrun",
             ORG, ", ".join(out.teams))
    worker.dispose()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    from services.common.settings import get_settings
    settings = get_settings()
    ensure_keys()
    ensure_postgres(settings)
    ensure_clickhouse(settings)
    ensure_kafka(settings)
    ensure_org(settings)
    log.info("init complete")
    return 0


if __name__ == "__main__":
    sys.exit(main())
