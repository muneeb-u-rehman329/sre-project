"""Build the environment config that SDKs and the flag service evaluate.

Percentages become integer basis points here, once, with ROUND_HALF_UP, so no
SDK ever rounds a float (Python and JavaScript round halves differently).
"""
from __future__ import annotations

from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import Experiment, Flag, Layer, LayerAllocation

SCHEMA_VERSION = 1


def percent_to_bp(percent: Any) -> int:
    bp = int((Decimal(str(percent)) * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    return max(0, min(10_000, bp))


def normalize_conditions(cond: dict | None) -> dict | None:
    if not cond:
        return None
    if "all" in cond:
        return {"all": [normalize_conditions(c) or {} for c in cond["all"]]}
    if "any" in cond:
        return {"any": [normalize_conditions(c) or {} for c in cond["any"]]}
    if cond.get("op") == "pct":
        return {"op": "pct", "bp": percent_to_bp(cond.get("value", cond.get("percent", 0)))}
    return {"attr": cond.get("attr"), "op": cond.get("op"), "value": cond.get("value")}


def normalize_serve(serve: dict) -> dict:
    if "rollout" in serve and serve["rollout"] is not None:
        r = serve["rollout"]
        return {"rollout": {"bp": percent_to_bp(r.get("percent", 0)), "value": r.get("value")}}
    return {"value": serve.get("value")}


def variant_value(payload: dict | None, is_control: bool, key: str, flag_default: Any) -> Any:
    """Value served by a variant. Explicit payload.value wins; otherwise control serves
    the flag default and, for boolean flags, other variants serve its negation."""
    payload = payload or {}
    if "value" in payload:
        return payload["value"]
    if is_control:
        return flag_default
    if isinstance(flag_default, bool):
        return not flag_default
    return key


def experiment_config(exp: Experiment, layer: Layer, alloc: LayerAllocation | None, flag: Flag) -> dict:
    return {
        "key": exp.key,
        "salt": exp.salt,
        "status": exp.status,
        "mode": exp.mode,
        "stickyHours": exp.sticky_hours if exp.mode == "bandit" else None,
        "layer": {"key": layer.key, "salt": layer.salt},
        "ranges": [[alloc.bucket_from, alloc.bucket_to]] if alloc and alloc.active else [],
        "variants": [{"key": v.key, "allocationBp": int(v.allocation_bp),
                      "value": variant_value(v.payload, v.is_control, v.key, flag.default_value)}
                     for v in sorted(exp.variants, key=lambda v: v.position)],
    }


def build_config(session: Session, org_id: int, team_id: int, environment: str, version: int,
                 issued_at: datetime) -> dict:
    flags = session.scalars(select(Flag).where(
        Flag.org_id == org_id, Flag.team_id == team_id, Flag.environment == environment
    ).order_by(Flag.key)).all()
    running = session.scalars(select(Experiment).where(
        Experiment.org_id == org_id, Experiment.team_id == team_id,
        Experiment.environment == environment, Experiment.status == "RUNNING")).all()
    by_flag = {e.flag_id: e for e in running}
    out: dict[str, dict] = {}
    for f in flags:
        exp_cfg = None
        exp = by_flag.get(f.id)
        if exp is not None:
            layer = session.get(Layer, exp.layer_id)
            alloc = session.scalar(select(LayerAllocation).where(LayerAllocation.experiment_id == exp.id))
            exp_cfg = experiment_config(exp, layer, alloc, f)
        out[f.key] = {
            "key": f.key,
            "salt": f.salt,
            "enabled": bool(f.enabled),
            "killed": bool(f.killed),
            "defaultValue": f.default_value,
            "version": f.version,
            "rules": [{"id": r.rule_key, "conditions": normalize_conditions(r.conditions),
                       "serve": normalize_serve(r.serve)} for r in sorted(f.rules, key=lambda r: r.position)],
            "experiment": exp_cfg,
        }
    return {"schema": SCHEMA_VERSION, "orgId": org_id, "teamId": team_id, "environment": environment,
            "version": version, "issuedAt": issued_at.isoformat().replace("+00:00", "Z"), "flags": out}
