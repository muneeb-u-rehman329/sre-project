"""PostgreSQL data model (design doc section 3).

Every tenant table carries org_id, team_id and environment; queries filter on
them and PostgreSQL row-level security enforces the same filter (rls.sql).

Assignment is deliberately *not* a table: a user's variant is the pure
function in trialrun_sdk.evaluate. What is stored is the exposure *event*
(ClickHouse ``events``), and the ``assignments`` ClickHouse view derives each
user's recorded assignment from those exposures.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (JSON, BigInteger, Boolean, DateTime, Float, ForeignKey, Integer, String,
                        Text, UniqueConstraint)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

JSONType = JSON().with_variant(JSONB(), "postgresql")
BigId = BigInteger().with_variant(Integer(), "sqlite")


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class TenantMixin:
    org_id: Mapped[int] = mapped_column(Integer, index=True)
    team_id: Mapped[int] = mapped_column(Integer, index=True)
    environment: Mapped[str] = mapped_column(String(32), index=True)


# ------------------------------------------------------------------ identity
class Org(Base):
    __tablename__ = "org"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), unique=True)


class Team(Base):
    __tablename__ = "team"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("org.id"))
    name: Mapped[str] = mapped_column(String(200))
    require_prod_approval: Mapped[bool] = mapped_column(Boolean, default=True)
    __table_args__ = (UniqueConstraint("org_id", "name"),)


class User(Base):
    __tablename__ = "app_user"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    org_id: Mapped[int] = mapped_column(ForeignKey("org.id"))
    team_id: Mapped[int] = mapped_column(ForeignKey("team.id"))
    email: Mapped[str] = mapped_column(String(320), unique=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    password_hash: Mapped[str] = mapped_column(String(300))
    role: Mapped[str] = mapped_column(String(16), default="viewer")  # viewer | editor | admin
    prod_approver: Mapped[bool] = mapped_column(Boolean, default=False)


class ApiKey(Base, TenantMixin):
    __tablename__ = "api_key"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    kind: Mapped[str] = mapped_column(String(16))  # SERVER | CLIENT | MANAGEMENT
    prefix: Mapped[str] = mapped_column(String(24))
    hash: Mapped[str] = mapped_column(String(64), unique=True)
    scope: Mapped[dict] = mapped_column(JSONType, default=dict)
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ------------------------------------------------------------------- config
class EnvConfig(Base):
    """The latest signed config per (org, team, environment)."""
    __tablename__ = "env_config"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    org_id: Mapped[int] = mapped_column(Integer)
    team_id: Mapped[int] = mapped_column(Integer)
    environment: Mapped[str] = mapped_column(String(32))
    version: Mapped[int] = mapped_column(Integer, default=0)
    payload: Mapped[str] = mapped_column(Text, default="")
    signature: Mapped[str] = mapped_column(Text, default="")
    key_id: Mapped[str] = mapped_column(String(32), default="")
    issued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Set by services without the signing key (stats service) in the same transaction as
    # their change; the management API publishes it (Redis request + 10 s safety sweep).
    needs_publish: Mapped[bool] = mapped_column(Boolean, default=False)
    __table_args__ = (UniqueConstraint("org_id", "team_id", "environment"),)

    def envelope(self) -> dict:
        return {"alg": "Ed25519", "kid": self.key_id, "payload": self.payload, "sig": self.signature}


class Flag(Base, TenantMixin):
    __tablename__ = "flag"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(120))
    salt: Mapped[str] = mapped_column(String(64))
    description: Mapped[str] = mapped_column(Text, default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    killed: Mapped[bool] = mapped_column(Boolean, default=False)
    default_value: Mapped[object] = mapped_column(JSONType, nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    rules: Mapped[list["Rule"]] = relationship(back_populates="flag", order_by="Rule.position",
                                               cascade="all, delete-orphan")
    __table_args__ = (UniqueConstraint("org_id", "environment", "key"),)


class Rule(Base, TenantMixin):
    __tablename__ = "rule"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    flag_id: Mapped[int] = mapped_column(ForeignKey("flag.id", ondelete="CASCADE"), index=True)
    rule_key: Mapped[str] = mapped_column(String(64))
    position: Mapped[int] = mapped_column(Integer, default=0)
    conditions: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    serve: Mapped[dict] = mapped_column(JSONType)  # {"value": v} | {"rollout": {"percent": p, "value": v}}
    schedule_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    flag: Mapped[Flag] = relationship(back_populates="rules")


class Layer(Base, TenantMixin):
    __tablename__ = "layer"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(120))
    salt: Mapped[str] = mapped_column(String(64))
    bucket_count: Mapped[int] = mapped_column(Integer, default=10_000)
    __table_args__ = (UniqueConstraint("org_id", "environment", "key"),)


class Metric(Base, TenantMixin):
    __tablename__ = "metric"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(120))
    name: Mapped[str] = mapped_column(String(200), default="")
    kind: Mapped[str] = mapped_column(String(16))  # CONVERSION | COUNT | SUM | MEAN | RATIO
    event_name: Mapped[str] = mapped_column(String(120))
    value_field: Mapped[str] = mapped_column(String(64), default="value")
    aggregation: Mapped[str] = mapped_column(String(16), default="sum")
    window_hours: Mapped[float] = mapped_column(Float, default=0.0)  # 0 = until the experiment ends
    direction: Mapped[str] = mapped_column(String(16), default="increase")  # which way is good
    denominator_event: Mapped[str | None] = mapped_column(String(120), nullable=True)
    __table_args__ = (UniqueConstraint("org_id", "environment", "key"),)


class Experiment(Base, TenantMixin):
    __tablename__ = "experiment"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key: Mapped[str] = mapped_column(String(120))
    flag_id: Mapped[int] = mapped_column(ForeignKey("flag.id"), index=True)
    layer_id: Mapped[int] = mapped_column(ForeignKey("layer.id"), index=True)
    # DRAFT | RUNNING | PAUSED | STOPPED | COMPLETED
    status: Mapped[str] = mapped_column(String(16), default="DRAFT")
    health: Mapped[str] = mapped_column(String(24), default="HEALTHY")  # HEALTHY | SRM_DETECTED | GUARDRAIL_BREACHED
    hypothesis: Mapped[str] = mapped_column(Text, default="")
    salt: Mapped[str] = mapped_column(String(64))
    traffic_pct: Mapped[float] = mapped_column(Float, default=100.0)
    start_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    end_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    primary_metric_id: Mapped[int] = mapped_column(ForeignKey("metric.id"))
    test_type: Mapped[str] = mapped_column(String(16), default="sequential")  # fixed | sequential
    alpha: Mapped[float] = mapped_column(Float, default=0.05)
    pre_period_days: Mapped[int] = mapped_column(Integer, default=14)
    cuped: Mapped[bool] = mapped_column(Boolean, default=True)
    mde: Mapped[float] = mapped_column(Float, default=0.05)  # relative MDE; sets the mSPRT tau^2
    planned_sample_size: Mapped[int | None] = mapped_column(Integer, nullable=True)
    correction: Mapped[str] = mapped_column(String(8), default="holm")  # holm | bh
    mode: Mapped[str] = mapped_column(String(8), default="ab")  # ab | bandit
    sticky_hours: Mapped[float] = mapped_column(Float, default=24.0)
    srm_action: Mapped[str] = mapped_column(String(8), default="ALERT")  # ALERT | PAUSE
    late_limit_hours: Mapped[float] = mapped_column(Float, default=48.0)
    created_by: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    variants: Mapped[list["Variant"]] = relationship(back_populates="experiment",
                                                     order_by="Variant.position",
                                                     cascade="all, delete-orphan")
    __table_args__ = (UniqueConstraint("org_id", "environment", "key"),)


class Variant(Base, TenantMixin):
    __tablename__ = "variant"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    experiment_id: Mapped[int] = mapped_column(ForeignKey("experiment.id", ondelete="CASCADE"), index=True)
    key: Mapped[str] = mapped_column(String(64))
    position: Mapped[int] = mapped_column(Integer, default=0)
    allocation_bp: Mapped[int] = mapped_column(Integer)          # live split (bandit / auto-stop change it)
    planned_bp: Mapped[int] = mapped_column(Integer, default=0)   # configured split, used by the SRM check
    is_control: Mapped[bool] = mapped_column(Boolean, default=False)
    payload: Mapped[dict] = mapped_column(JSONType, default=dict)
    experiment: Mapped[Experiment] = relationship(back_populates="variants")


class ExperimentMetric(Base, TenantMixin):
    """Secondary metrics of an experiment (the primary one is on the experiment)."""
    __tablename__ = "experiment_metric"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    experiment_id: Mapped[int] = mapped_column(ForeignKey("experiment.id", ondelete="CASCADE"), index=True)
    metric_id: Mapped[int] = mapped_column(ForeignKey("metric.id"))


class LayerAllocation(Base, TenantMixin):
    __tablename__ = "layer_allocation"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    experiment_id: Mapped[int] = mapped_column(ForeignKey("experiment.id", ondelete="CASCADE"), unique=True)
    layer_id: Mapped[int] = mapped_column(ForeignKey("layer.id"), index=True)
    bucket_from: Mapped[int] = mapped_column(Integer)
    bucket_to: Mapped[int] = mapped_column(Integer)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class Guardrail(Base, TenantMixin):
    __tablename__ = "guardrail"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    experiment_id: Mapped[int] = mapped_column(ForeignKey("experiment.id", ondelete="CASCADE"), index=True)
    metric_id: Mapped[int] = mapped_column(ForeignKey("metric.id"))
    max_relative_drop: Mapped[float] = mapped_column(Float)
    min_samples: Mapped[int] = mapped_column(Integer, default=1000)
    action: Mapped[str] = mapped_column(String(12), default="ALERT")  # ALERT | AUTO_STOP
    alpha: Mapped[float] = mapped_column(Float, default=0.01)  # one-sided, stricter than the primary


class AnalysisRun(Base, TenantMixin):
    """One computation of one experiment: health checks plus pointers to its result rows."""
    __tablename__ = "analysis_run"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    experiment_id: Mapped[int] = mapped_column(ForeignKey("experiment.id", ondelete="CASCADE"), index=True)
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    as_of: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    data_cutoff: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    is_final: Mapped[bool] = mapped_column(Boolean, default=False)
    srm_p_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    srm_ok: Mapped[bool] = mapped_column(Boolean, default=True)
    srm: Mapped[dict] = mapped_column(JSONType, default=dict)
    guardrails: Mapped[list] = mapped_column(JSONType, default=list)
    data_quality: Mapped[dict] = mapped_column(JSONType, default=dict)
    bandit: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    decision: Mapped[str] = mapped_column(String(40), default="keep_running")
    warnings: Mapped[list] = mapped_column(JSONType, default=list)


class Result(Base, TenantMixin):
    """One row per metric and variant for each computation run (design doc table)."""
    __tablename__ = "result"
    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    experiment_id: Mapped[int] = mapped_column(ForeignKey("experiment.id", ondelete="CASCADE"), index=True)
    run_id: Mapped[int] = mapped_column(ForeignKey("analysis_run.id", ondelete="CASCADE"), index=True)
    metric_id: Mapped[int] = mapped_column(ForeignKey("metric.id"))
    variant_id: Mapped[int] = mapped_column(ForeignKey("variant.id"))
    role: Mapped[str] = mapped_column(String(12), default="PRIMARY")  # PRIMARY | SECONDARY | GUARDRAIL
    computed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    n: Mapped[int] = mapped_column(Integer, default=0)
    mean: Mapped[float | None] = mapped_column(Float, nullable=True)
    variance: Mapped[float | None] = mapped_column(Float, nullable=True)
    effect: Mapped[float | None] = mapped_column(Float, nullable=True)
    rel_effect: Mapped[float | None] = mapped_column(Float, nullable=True)
    ci_low: Mapped[float | None] = mapped_column(Float, nullable=True)
    ci_high: Mapped[float | None] = mapped_column(Float, nullable=True)
    rel_ci_low: Mapped[float | None] = mapped_column(Float, nullable=True)
    rel_ci_high: Mapped[float | None] = mapped_column(Float, nullable=True)
    p_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    p_value_adjusted: Mapped[float | None] = mapped_column(Float, nullable=True)
    srm_p_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    method: Mapped[str] = mapped_column(String(40), default="")
    status: Mapped[str] = mapped_column(String(16), default="OK")
    variance_reduction: Mapped[float | None] = mapped_column(Float, nullable=True)
    var_raw: Mapped[float | None] = mapped_column(Float, nullable=True)
    var_adjusted: Mapped[float | None] = mapped_column(Float, nullable=True)
    seq_state: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    bayes: Mapped[dict | None] = mapped_column(JSONType, nullable=True)
    data_cutoff: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    is_final: Mapped[bool] = mapped_column(Boolean, default=False)


class RolloutSchedule(Base, TenantMixin):
    __tablename__ = "rollout_schedule"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    flag_id: Mapped[int] = mapped_column(ForeignKey("flag.id", ondelete="CASCADE"), index=True)
    rule_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    steps: Mapped[list] = mapped_column(JSONType)  # [{"at": iso, "percent": 10, "applied": false}, ...]
    gated: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String(12), default="ACTIVE")  # ACTIVE | BLOCKED | DONE
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuditLog(Base, TenantMixin):
    """Append-only, hash-chained per (org, team). The app role has no UPDATE/DELETE."""
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(BigId, primary_key=True, autoincrement=True)
    actor: Mapped[str] = mapped_column(String(200))
    entity: Mapped[str] = mapped_column(String(40))
    entity_id: Mapped[str] = mapped_column(String(120))
    action: Mapped[str] = mapped_column(String(40))
    before: Mapped[object] = mapped_column(JSONType, nullable=True)
    after: Mapped[object] = mapped_column(JSONType, nullable=True)
    reason: Mapped[str] = mapped_column(Text, default="")
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    prev_hash: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64))


class Notification(Base, TenantMixin):
    __tablename__ = "notification"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    experiment_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    kind: Mapped[str] = mapped_column(String(32))
    message: Mapped[str] = mapped_column(Text)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


TENANT_TABLES = [
    "api_key", "flag", "rule", "layer", "metric", "experiment", "variant", "experiment_metric",
    "layer_allocation", "guardrail", "analysis_run", "result", "rollout_schedule", "audit_log",
    "notification",
]
