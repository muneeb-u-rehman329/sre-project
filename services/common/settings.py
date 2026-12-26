"""Service settings from environment variables (12-factor; Docker secrets for keys)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


def read_secret(path: str | None, env_fallback: str | None = None) -> str | None:
    if env_fallback and os.environ.get(env_fallback):
        return os.environ[env_fallback]
    if path and Path(path).exists():
        return Path(path).read_text().strip()
    return None


@dataclass(frozen=True)
class Settings:
    database_url: str = field(default_factory=lambda: _env(
        "TRIALRUN_DATABASE_URL", "postgresql+psycopg://trialrun_app:app@postgres:5432/trialrun"))
    worker_database_url: str = field(default_factory=lambda: _env(
        "TRIALRUN_WORKER_DATABASE_URL", "postgresql+psycopg://trialrun_worker:worker@postgres:5432/trialrun"))
    admin_database_url: str = field(default_factory=lambda: _env(
        "TRIALRUN_ADMIN_DATABASE_URL", "postgresql+psycopg://trialrun:trialrun@postgres:5432/trialrun"))
    redis_url: str = field(default_factory=lambda: _env("TRIALRUN_REDIS_URL", "redis://redis:6379/0"))
    kafka_bootstrap: str = field(default_factory=lambda: _env("TRIALRUN_KAFKA_BOOTSTRAP", "kafka:9092"))
    kafka_topic: str = field(default_factory=lambda: _env("TRIALRUN_KAFKA_TOPIC", "trialrun.events"))
    kafka_partitions: int = field(default_factory=lambda: int(_env("TRIALRUN_KAFKA_PARTITIONS", "6")))
    clickhouse_host: str = field(default_factory=lambda: _env("TRIALRUN_CLICKHOUSE_HOST", "clickhouse"))
    clickhouse_port: int = field(default_factory=lambda: int(_env("TRIALRUN_CLICKHOUSE_PORT", "8123")))
    clickhouse_user: str = field(default_factory=lambda: _env("TRIALRUN_CLICKHOUSE_USER", "default"))
    clickhouse_password: str = field(default_factory=lambda: _env("TRIALRUN_CLICKHOUSE_PASSWORD", ""))
    clickhouse_database: str = field(default_factory=lambda: _env("TRIALRUN_CLICKHOUSE_DB", "trialrun"))
    signing_key_file: str = field(default_factory=lambda: _env(
        "TRIALRUN_SIGNING_KEY_FILE", "/run/secrets/config_signing_key"))
    public_key_file: str = field(default_factory=lambda: _env(
        "TRIALRUN_PUBLIC_KEY_FILE", "/run/config/signing_key.pub"))
    jwt_secret_file: str = field(default_factory=lambda: _env("TRIALRUN_JWT_SECRET_FILE", "/run/secrets/jwt_secret"))
    late_limit_hours: float = field(default_factory=lambda: float(_env("TRIALRUN_LATE_LIMIT_HOURS", "48")))
    compute_interval_s: float = field(default_factory=lambda: float(_env("TRIALRUN_COMPUTE_INTERVAL_S", "300")))
    scheduler_interval_s: float = field(default_factory=lambda: float(_env("TRIALRUN_SCHEDULER_INTERVAL_S", "10")))
    config_reload_s: float = field(default_factory=lambda: float(_env("TRIALRUN_CONFIG_RELOAD_S", "30")))
    ingest_max_pending: int = field(default_factory=lambda: int(_env("TRIALRUN_INGEST_MAX_PENDING", "500000")))

    def public_key(self) -> str | None:
        return read_secret(self.public_key_file, "TRIALRUN_PUBLIC_KEY")

    def private_key_pem(self) -> str | None:
        return read_secret(self.signing_key_file, "TRIALRUN_SIGNING_KEY")

    def jwt_secret(self) -> str:
        return read_secret(self.jwt_secret_file, "TRIALRUN_JWT_SECRET") or "dev-only-insecure-secret"


@lru_cache
def get_settings() -> Settings:
    return Settings()
