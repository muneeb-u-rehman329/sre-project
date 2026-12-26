"""Request bodies of the management API (camelCase on the wire, as in the design doc)."""
from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator
from pydantic.alias_generators import to_camel

KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,119}$")
ENVIRONMENTS = ("dev", "staging", "prod")


class Model(BaseModel):
    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True, extra="forbid")


def _key(v: str) -> str:
    if not KEY_RE.match(v):
        raise ValueError("keys are lowercase letters, digits, '-', '_' or '.' (max 120)")
    return v


class LoginIn(Model):
    email: str
    password: str


class RuleIn(Model):
    id: str | None = None
    conditions: dict | None = None
    serve: dict

    @field_validator("serve")
    @classmethod
    def _serve(cls, v: dict) -> dict:
        if "rollout" in v:
            r = v["rollout"]
            if not isinstance(r, dict) or not 0 <= float(r.get("percent", -1)) <= 100:
                raise ValueError("rollout.percent must be between 0 and 100")
        elif "value" not in v:
            raise ValueError("serve needs 'value' or 'rollout'")
        return v

    @field_validator("conditions")
    @classmethod
    def _conditions(cls, v: dict | None) -> dict | None:
        def check(c: dict) -> None:
            if not c:
                return
            if "all" in c or "any" in c:
                for sub in c.get("all", c.get("any")):
                    check(sub)
                return
            op = c.get("op")
            if op not in ("eq", "in", "gt", "pct"):
                raise ValueError("operators: eq, in, gt, pct (combine with all/any)")
            if op == "pct":
                if not 0 <= float(c.get("value", -1)) <= 100:
                    raise ValueError("pct value must be between 0 and 100")
            elif not c.get("attr"):
                raise ValueError(f"{op} needs an attr")
            if op == "in" and not isinstance(c.get("value"), list):
                raise ValueError("in needs a list value")
        check(v or {})
        return v


class FlagIn(Model):
    key: str
    environment: Literal["dev", "staging", "prod"]
    description: str = ""
    enabled: bool = True
    default_value: Any = False
    rules: list[RuleIn] = Field(default_factory=list)
    @field_validator("key")
    @classmethod
    def check_key(cls, v: str) -> str:
        return _key(v)


class FlagPatch(Model):
    enabled: bool | None = None
    default_value: Any = None
    description: str | None = None
    rules: list[RuleIn] | None = None
    reason: str = ""


class KillIn(Model):
    reason: str = ""
    environments: list[Literal["dev", "staging", "prod"]] | None = None


class LayerIn(Model):
    key: str
    environment: Literal["dev", "staging", "prod"]
    @field_validator("key")
    @classmethod
    def check_key(cls, v: str) -> str:
        return _key(v)


class MetricIn(Model):
    key: str
    environment: Literal["dev", "staging", "prod"]
    name: str = ""
    kind: Literal["CONVERSION", "COUNT", "SUM", "MEAN", "RATIO"]
    event_name: str
    value_field: str = "value"
    aggregation: str = "sum"
    window_hours: float = 0.0
    direction: Literal["increase", "decrease"] = "increase"
    denominator_event: str | None = None
    @field_validator("key")
    @classmethod
    def check_key(cls, v: str) -> str:
        return _key(v)

    @field_validator("event_name", "denominator_event")
    @classmethod
    def _event(cls, v: str | None) -> str | None:
        if v is not None and ("," in v or not v.strip()):
            raise ValueError("event names must be non-empty and contain no commas")
        return v


class VariantIn(Model):
    key: str
    allocation_bp: int = Field(ge=0, le=10_000)
    is_control: bool = False
    value: Any = None
    payload: dict | None = None


class GuardrailIn(Model):
    metric: str
    max_relative_drop: float = Field(gt=0, lt=10)
    min_samples: int = Field(default=1000, ge=2)
    action: Literal["ALERT", "AUTO_STOP"] = "ALERT"
    alpha: float = Field(default=0.01, gt=0, lt=0.5)


class TestIn(Model):
    type: Literal["fixed", "sequential"] = "sequential"
    alpha: float = Field(default=0.05, gt=0, lt=0.5)
    cuped: bool = True
    pre_period_days: int = Field(default=14, ge=0, le=90)
    mde: float = Field(default=0.05, gt=0)
    planned_sample_size: int | None = None
    correction: Literal["holm", "bh"] = "holm"


class ExperimentIn(Model):
    key: str
    flag: str
    environment: Literal["dev", "staging", "prod"] = "prod"
    layer: str
    traffic_pct: float = Field(default=100.0, gt=0, le=100)
    hypothesis: str = ""
    variants: list[VariantIn]
    primary_metric: str
    secondary_metrics: list[str] = Field(default_factory=list)
    guardrails: list[GuardrailIn] = Field(default_factory=list)
    test: TestIn = Field(default_factory=TestIn)
    mode: Literal["ab", "bandit"] = "ab"
    sticky_hours: float = Field(default=24.0, ge=0)
    srm_action: Literal["ALERT", "PAUSE"] = "ALERT"
    late_limit_hours: float = Field(default=48.0, gt=0)
    @field_validator("key")
    @classmethod
    def check_key(cls, v: str) -> str:
        return _key(v)


class ExperimentPatch(Model):
    traffic_pct: float | None = Field(default=None, gt=0, le=100)
    hypothesis: str | None = None
    reason: str = ""


class RolloutStepIn(Model):
    percent: float = Field(ge=0, le=100)
    after_hours: float | None = None
    after_minutes: float | None = None
    after_seconds: float | None = None
    at: str | None = None


class RolloutIn(Model):
    flag: str
    environment: Literal["dev", "staging", "prod"]
    value: Any = True
    steps: list[RolloutStepIn]
    gated: bool = True


class KeyIn(Model):
    kind: Literal["SERVER", "CLIENT", "MANAGEMENT"]
    environment: Literal["dev", "staging", "prod"]
    name: str = ""
    prod_approver: bool = False


class SimulationIn(Model):
    runs: int = Field(default=1000, ge=10, le=5000)
    n_per_arm: int = Field(default=2000, ge=20, le=50_000)
    dist: Literal["normal", "revenue", "conversion"] = "normal"
    days: int = Field(default=20, ge=2, le=60)
    per_day: int = Field(default=400, ge=10, le=10_000)
    seed: int = 1
