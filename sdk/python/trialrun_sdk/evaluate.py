"""Flag evaluation: a pure function of (environment config, flag key, user context).

Order (design doc 5.1): killed -> targeting rules -> experiment -> default.
There is no stored assignment: a user's bucket is

    bucket(salt, user_id) = murmur3_32(salt + ":" + user_id) mod 10000

Layers: the *layer* salt decides which experiment of the layer (if any) a
user belongs to (non-overlapping bucket ranges); the *experiment* salt then
picks the variant against cumulative allocations in basis points.

Percentages appear in the config as integer basis points ("bp"), converted
once by the server, so no SDK ever has to round a float.

The JavaScript SDK (sdk/javascript/src/evaluate.js) mirrors this file line by
line, and both are checked against sdk/test_vectors.json.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from typing import Any, Mapping

from .murmur3 import murmur3_32

BUCKETS = 10_000


def bucket(salt: str, user_id: str) -> int:
    return murmur3_32(f"{salt}:{user_id}") % BUCKETS


@dataclass
class Evaluation:
    flag: str
    value: Any
    variant: str | None
    reason: str
    config_version: int
    experiment: str | None = None
    in_experiment: bool = False
    sticky_hours: float | None = None
    extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        d = {"flag": self.flag, "value": self.value, "variant": self.variant,
             "reason": self.reason, "configVersion": self.config_version}
        if self.experiment:
            d["experiment"] = self.experiment
        return d


# ---------------------------------------------------------------- conditions
# One strict numeric syntax for both SDKs (Python's float() and JavaScript's
# Number() disagree on inputs such as "1_000" or "0x10").
_NUMERIC = re.compile(r"^[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?$")


def canonical_str(value: Any) -> str | None:
    """String form used for equality of non-numeric values."""
    if value is None:
        return None
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def to_number(value: Any) -> float | None:
    """Numeric value of an int, float or strictly numeric string; else None."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value) if math.isfinite(value) else None
    s = str(value).strip()
    if not _NUMERIC.match(s):
        return None
    f = float(s)
    return f if math.isfinite(f) else None


def values_equal(a: Any, b: Any) -> bool:
    x, y = to_number(a), to_number(b)
    if x is not None and y is not None:
        return x == y
    return canonical_str(a) == canonical_str(b)


def match_condition(cond: Mapping | None, ctx: Mapping[str, Any], salt: str) -> bool:
    if not cond:
        return True
    if "all" in cond:
        return all(match_condition(c, ctx, salt) for c in cond["all"])
    if "any" in cond:
        return any(match_condition(c, ctx, salt) for c in cond["any"])
    op = cond.get("op")
    if op == "pct":
        uid = ctx.get("user_id")
        if uid is None or uid == "":
            return False
        return bucket(salt, str(uid)) < int(cond.get("bp", 0))
    attr = cond.get("attr")
    actual = ctx.get(attr) if attr else None
    if actual is None:
        return False
    expected = cond.get("value")
    if op == "eq":
        return values_equal(actual, expected)
    if op == "in":
        return any(values_equal(actual, v) for v in (expected or []))
    if op == "gt":
        x, y = to_number(actual), to_number(expected)
        return x is not None and y is not None and x > y
    return False


# ---------------------------------------------------------------- evaluation
def evaluate_flag(config: Mapping, flag_key: str, ctx: Mapping[str, Any],
                  killed_override: bool = False) -> Evaluation:
    version = int(config.get("version", 0))
    flag = config.get("flags", {}).get(flag_key)
    if flag is None:
        return Evaluation(flag_key, None, None, "flag_not_found", version)
    default = flag.get("defaultValue")
    if flag.get("killed") or killed_override:
        return Evaluation(flag_key, default, None, "killed", version)
    if not flag.get("enabled", True):
        return Evaluation(flag_key, default, None, "disabled", version)

    uid = ctx.get("user_id")
    uid = None if uid is None or uid == "" else str(uid)
    salt = flag.get("salt", flag_key)

    for rule in flag.get("rules", []):
        if not match_condition(rule.get("conditions"), ctx, salt):
            continue
        serve = rule.get("serve", {})
        rollout = serve.get("rollout")
        if rollout is not None:
            if uid is None:
                continue
            if bucket(salt, uid) < int(rollout.get("bp", 0)):
                return Evaluation(flag_key, rollout.get("value"), None,
                                  f"rollout:{rule.get('id')}", version)
            continue
        return Evaluation(flag_key, serve.get("value"), None, f"rule:{rule.get('id')}", version)

    exp = flag.get("experiment")
    if exp and uid is not None and exp.get("status", "RUNNING") == "RUNNING":
        layer = exp.get("layer") or {}
        lb = bucket(layer.get("salt", exp["key"]), uid)
        if any(lo <= lb <= hi for lo, hi in exp.get("ranges", [])):
            vb = bucket(exp["salt"], uid)
            cumulative = 0
            for variant in exp.get("variants", []):
                cumulative += int(variant.get("allocationBp", 0))
                if vb < cumulative:
                    return Evaluation(flag_key, variant.get("value"), variant["key"],
                                      f"experiment:{exp['key']}", version, experiment=exp["key"],
                                      in_experiment=True, sticky_hours=exp.get("stickyHours"))
    return Evaluation(flag_key, default, None, "default", version)
