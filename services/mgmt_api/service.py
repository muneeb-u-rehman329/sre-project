"""Management domain logic: flags, rules, kill switch, layers, metrics,
experiments, guardrails, rollouts, keys and audit.

Every change writes an audit row in the *same transaction* and, after commit,
publishes a new signed config for the affected environment(s).
"""
from __future__ import annotations

import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from trialrun_sdk.evaluate import evaluate_flag

from ..common import audit, bus
from ..common.auth import Forbidden, Principal, new_api_key
from ..common.config_builder import build_config
from ..common.db import Database
from ..common.models import (AnalysisRun, ApiKey, AuditLog, Experiment, ExperimentMetric, Flag,
                             Guardrail, Layer, LayerAllocation, Metric, Notification, RolloutSchedule,
                             Rule, Team, Variant)
from ..common.publisher import Publisher
from . import schemas
from .allocation import extend_range, find_range, taken_ranges

SYSTEM = Principal(actor="system:scheduler", org_id=0, team_id=0, role="admin", kind="system")


class ApiError(Exception):
    def __init__(self, status: int, message: str, details: Any = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.details = details


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def aware(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def iso(dt: datetime | None) -> str | None:
    dt = aware(dt)
    return dt.isoformat().replace("+00:00", "Z") if dt else None


def new_salt(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(8)}"


def parse_experiment_id(raw: str | int) -> int:
    s = str(raw)
    if s.startswith("e-"):
        s = s[2:]
    if not s.isdigit():
        raise ApiError(404, f"experiment {raw!r} not found")
    return int(s)


# ------------------------------------------------------------- serializers
def flag_dict(f: Flag) -> dict:
    return {"key": f.key, "environment": f.environment, "description": f.description,
            "enabled": f.enabled, "killed": f.killed, "defaultValue": f.default_value,
            "version": f.version, "updatedAt": iso(f.updated_at),
            "rules": [{"id": r.rule_key, "position": r.position, "conditions": r.conditions,
                       "serve": r.serve} for r in sorted(f.rules, key=lambda r: r.position)]}


def metric_dict(m: Metric) -> dict:
    return {"key": m.key, "environment": m.environment, "name": m.name, "kind": m.kind,
            "eventName": m.event_name, "valueField": m.value_field, "aggregation": m.aggregation,
            "windowHours": m.window_hours, "direction": m.direction,
            "denominatorEvent": m.denominator_event}


def experiment_dict(s: Session, e: Experiment) -> dict:
    flag = s.get(Flag, e.flag_id)
    layer = s.get(Layer, e.layer_id)
    alloc = s.scalar(select(LayerAllocation).where(LayerAllocation.experiment_id == e.id))
    primary = s.get(Metric, e.primary_metric_id)
    secondary = s.scalars(select(Metric).join(ExperimentMetric, ExperimentMetric.metric_id == Metric.id)
                          .where(ExperimentMetric.experiment_id == e.id)).all()
    guards = s.execute(select(Guardrail, Metric).join(Metric, Metric.id == Guardrail.metric_id)
                       .where(Guardrail.experiment_id == e.id)).all()
    return {
        "id": f"e-{e.id}", "key": e.key, "environment": e.environment, "flag": flag.key,
        "layer": layer.key, "status": e.status, "health": e.health, "hypothesis": e.hypothesis,
        "trafficPct": e.traffic_pct, "bucketRange": [alloc.bucket_from, alloc.bucket_to] if alloc else None,
        "bucketRangeActive": bool(alloc and alloc.active),
        "startAt": iso(e.start_at), "endAt": iso(e.end_at), "mode": e.mode, "stickyHours": e.sticky_hours,
        "variants": [{"key": v.key, "allocationBp": v.allocation_bp, "plannedBp": v.planned_bp,
                      "isControl": v.is_control, "payload": v.payload}
                     for v in sorted(e.variants, key=lambda v: v.position)],
        "primaryMetric": primary.key, "secondaryMetrics": [m.key for m in secondary],
        "guardrails": [{"metric": m.key, "maxRelativeDrop": g.max_relative_drop,
                        "minSamples": g.min_samples, "action": g.action, "alpha": g.alpha}
                       for g, m in guards],
        "test": {"type": e.test_type, "alpha": e.alpha, "cuped": e.cuped,
                 "prePeriodDays": e.pre_period_days, "mde": e.mde,
                 "plannedSampleSize": e.planned_sample_size, "correction": e.correction},
        "srmAction": e.srm_action, "lateLimitHours": e.late_limit_hours,
        "createdBy": e.created_by, "createdAt": iso(e.created_at),
    }


class Domain:
    def __init__(self, db: Database, publisher: Publisher, worker_db: Database | None = None,
                 event_store=None):
        self.db = db
        self.publisher = publisher
        self.worker_db = worker_db or db
        self.event_store = event_store

    # ------------------------------------------------------------- helpers
    def _audit(self, s: Session, p: Principal, environment: str, entity: str, entity_id: Any,
               action: str, before: Any = None, after: Any = None, reason: str = "",
               org_id: int | None = None, team_id: int | None = None) -> None:
        audit.record(s, org_id=org_id if org_id is not None else p.org_id,
                     team_id=team_id if team_id is not None else p.team_id, environment=environment,
                     actor=p.actor, entity=entity, entity_id=entity_id, action=action,
                     before=before, after=after, reason=reason)

    @staticmethod
    def _check_prod_approval(s: Session, p: Principal, environment: str) -> None:
        if environment != "prod" or p.kind == "system":
            return
        team = s.get(Team, p.team_id)
        if team is not None and team.require_prod_approval and not p.prod_approver:
            raise ApiError(403, "changing production requires the prod-approver role")

    @staticmethod
    def _flag(s: Session, p: Principal, environment: str, key: str) -> Flag:
        f = s.scalar(select(Flag).where(Flag.org_id == p.org_id, Flag.team_id == p.team_id,
                                        Flag.environment == environment, Flag.key == key))
        if f is None:
            raise ApiError(404, f"flag {key!r} not found in {environment}")
        return f

    @staticmethod
    def _metric(s: Session, p: Principal, environment: str, key: str) -> Metric:
        m = s.scalar(select(Metric).where(Metric.org_id == p.org_id, Metric.team_id == p.team_id,
                                          Metric.environment == environment, Metric.key == key))
        if m is None:
            raise ApiError(422, f"metric {key!r} does not exist in {environment}")
        return m

    def _experiment(self, s: Session, p: Principal, exp_id: str | int) -> Experiment:
        e = s.get(Experiment, parse_experiment_id(exp_id))
        if e is None or e.org_id != p.org_id or e.team_id != p.team_id:
            raise ApiError(404, f"experiment {exp_id!r} not found")
        p.require_environment(e.environment)
        return e

    @staticmethod
    def _tenant(p: Principal) -> dict:
        return {"org_id": p.org_id, "team_id": p.team_id}

    def _set_rules(self, s: Session, p: Principal, f: Flag, rules: list[schemas.RuleIn]) -> None:
        keep_rollouts = [r for r in f.rules if r.schedule_id is not None]
        for r in list(f.rules):
            if r.schedule_id is None:
                f.rules.remove(r)
        s.flush()
        for i, r in enumerate(rules):
            f.rules.append(Rule(**self._tenant(p), environment=f.environment,
                                rule_key=r.id or f"r{i + 1}", position=i,
                                conditions=r.conditions, serve=r.serve))
        for j, r in enumerate(keep_rollouts):  # scheduled rollout rules stay last
            r.position = len(rules) + j
        keys = [r.rule_key for r in f.rules]
        if len(keys) != len(set(keys)):
            raise ApiError(422, "rule ids must be unique within a flag")

    # --------------------------------------------------------------- flags
    def list_flags(self, p: Principal, environment: str) -> list[dict]:
        p.require_environment(environment)
        with self.db.session(p.tenant) as s:
            flags = s.scalars(select(Flag).where(Flag.org_id == p.org_id, Flag.team_id == p.team_id,
                                                 Flag.environment == environment).order_by(Flag.key)).all()
            out = []
            for f in flags:
                d = flag_dict(f)
                exp = s.scalar(select(Experiment).where(Experiment.flag_id == f.id,
                                                        Experiment.status == "RUNNING"))
                d["runningExperiment"] = {"id": f"e-{exp.id}", "key": exp.key} if exp else None
                out.append(d)
            return out

    def get_flag(self, p: Principal, environment: str, key: str) -> dict:
        p.require_environment(environment)
        with self.db.session(p.tenant) as s:
            return flag_dict(self._flag(s, p, environment, key))

    def create_flag(self, p: Principal, body: schemas.FlagIn) -> dict:
        p.require("editor")
        p.require_environment(body.environment)
        with self.db.session(p.tenant) as s:
            self._check_prod_approval(s, p, body.environment)
            if s.scalar(select(Flag.id).where(Flag.org_id == p.org_id, Flag.environment == body.environment,
                                              Flag.key == body.key)):
                raise ApiError(409, f"flag {body.key!r} already exists in {body.environment}")
            f = Flag(**self._tenant(p), environment=body.environment, key=body.key, salt=new_salt("f"),
                     description=body.description, enabled=body.enabled, default_value=body.default_value)
            s.add(f)
            s.flush()
            self._set_rules(s, p, f, body.rules)
            s.flush()
            after = flag_dict(f)
            self._audit(s, p, body.environment, "flag", body.key, "create", None, after)
        after["configVersion"] = self.publisher.publish(p.org_id, p.team_id, body.environment)
        return after

    def update_flag(self, p: Principal, environment: str, key: str, body: schemas.FlagPatch) -> dict:
        p.require("editor")
        p.require_environment(environment)
        with self.db.session(p.tenant) as s:
            self._check_prod_approval(s, p, environment)
            f = self._flag(s, p, environment, key)
            before = flag_dict(f)
            if body.enabled is not None:
                f.enabled = body.enabled
            if "default_value" in body.model_fields_set:
                f.default_value = body.default_value
            if body.description is not None:
                f.description = body.description
            if body.rules is not None:
                self._set_rules(s, p, f, body.rules)
            f.version += 1
            f.updated_at = utcnow()
            s.flush()
            after = flag_dict(f)
            self._audit(s, p, environment, "flag", key, "update", before, after, body.reason)
        after["configVersion"] = self.publisher.publish(p.org_id, p.team_id, environment)
        return after

    def kill(self, p: Principal, key: str, body: schemas.KillIn, killed: bool = True) -> dict:
        """Kill switch. Redis fast path first, then the audited, signed config."""
        p.require("editor")  # emergency action: allowed without prod approval
        envs = body.environments or ([p.environment] if p.environment else None)
        for env in envs or []:
            p.require_environment(env)
        with self.db.session(p.tenant) as s:
            q = select(Flag.environment).where(Flag.org_id == p.org_id, Flag.team_id == p.team_id,
                                               Flag.key == key)
            if envs:
                q = q.where(Flag.environment.in_(envs))
            targets = sorted(set(s.scalars(q).all()))
        if not targets:
            raise ApiError(404, f"flag {key!r} not found")
        for env in targets:
            self.publisher.fast_kill(p.org_id, p.team_id, env, key, killed)
        with self.db.session(p.tenant) as s:
            for env in targets:
                f = self._flag(s, p, env, key)
                before = flag_dict(f)
                f.killed = killed
                f.version += 1
                f.updated_at = utcnow()
                s.flush()
                self._audit(s, p, env, "flag", key, "kill" if killed else "unkill", before,
                            flag_dict(f), body.reason)
        versions = {env: self.publisher.publish(p.org_id, p.team_id, env) for env in targets}
        return {"flag": key, "killed": killed, "configVersion": max(versions.values()),
                "environments": versions}

    # ------------------------------------------------------- layers/metrics
    def list_layers(self, p: Principal, environment: str) -> list[dict]:
        p.require_environment(environment)
        with self.db.session(p.tenant) as s:
            layers = s.scalars(select(Layer).where(Layer.org_id == p.org_id, Layer.team_id == p.team_id,
                                                   Layer.environment == environment).order_by(Layer.key)).all()
            out = []
            for layer in layers:
                rows = s.execute(select(LayerAllocation, Experiment)
                                 .join(Experiment, Experiment.id == LayerAllocation.experiment_id)
                                 .where(LayerAllocation.layer_id == layer.id)).all()
                out.append({"key": layer.key, "environment": layer.environment,
                            "bucketCount": layer.bucket_count,
                            "allocations": [{"experiment": e.key, "id": f"e-{e.id}", "status": e.status,
                                             "from": a.bucket_from, "to": a.bucket_to, "active": a.active}
                                            for a, e in sorted(rows, key=lambda r: r[0].bucket_from)]})
            return out

    def _get_or_create_layer(self, s: Session, p: Principal, environment: str, key: str) -> Layer:
        layer = s.scalar(select(Layer).where(Layer.org_id == p.org_id, Layer.environment == environment,
                                             Layer.key == key))
        if layer is not None and layer.team_id != p.team_id:
            raise ApiError(409, f"layer {key!r} belongs to another team")
        if layer is None:
            layer = Layer(**self._tenant(p), environment=environment, key=key, salt=new_salt("l"))
            s.add(layer)
            s.flush()
            self._audit(s, p, environment, "layer", key, "create", None, {"key": key})
        return layer

    def create_layer(self, p: Principal, body: schemas.LayerIn) -> dict:
        p.require("editor")
        p.require_environment(body.environment)
        with self.db.session(p.tenant) as s:
            layer = self._get_or_create_layer(s, p, body.environment, body.key)
            return {"key": layer.key, "environment": layer.environment, "bucketCount": layer.bucket_count}

    def list_metrics(self, p: Principal, environment: str) -> list[dict]:
        p.require_environment(environment)
        with self.db.session(p.tenant) as s:
            return [metric_dict(m) for m in s.scalars(select(Metric).where(
                Metric.org_id == p.org_id, Metric.team_id == p.team_id,
                Metric.environment == environment).order_by(Metric.key)).all()]

    def create_metric(self, p: Principal, body: schemas.MetricIn) -> dict:
        p.require("editor")
        p.require_environment(body.environment)
        if body.kind == "RATIO" and not body.denominator_event:
            raise ApiError(422, "RATIO metrics need a denominatorEvent")
        with self.db.session(p.tenant) as s:
            if s.scalar(select(Metric.id).where(Metric.org_id == p.org_id, Metric.environment == body.environment,
                                                Metric.key == body.key)):
                raise ApiError(409, f"metric {body.key!r} already exists")
            m = Metric(**self._tenant(p), environment=body.environment, key=body.key,
                       name=body.name or body.key, kind=body.kind, event_name=body.event_name,
                       value_field=body.value_field, aggregation=body.aggregation,
                       window_hours=body.window_hours, direction=body.direction,
                       denominator_event=body.denominator_event)
            s.add(m)
            s.flush()
            out = metric_dict(m)
            self._audit(s, p, body.environment, "metric", body.key, "create", None, out)
            return out

    # ---------------------------------------------------------- experiments
    def list_experiments(self, p: Principal, environment: str | None = None) -> list[dict]:
        with self.db.session(p.tenant) as s:
            q = select(Experiment).where(Experiment.org_id == p.org_id, Experiment.team_id == p.team_id)
            env = environment or p.environment
            if env:
                p.require_environment(env)
                q = q.where(Experiment.environment == env)
            return [experiment_dict(s, e) for e in s.scalars(q.order_by(Experiment.id)).all()]

    def get_experiment(self, p: Principal, exp_id: str | int) -> dict:
        with self.db.session(p.tenant) as s:
            return experiment_dict(s, self._experiment(s, p, exp_id))

    def create_experiment(self, p: Principal, body: schemas.ExperimentIn) -> dict:
        p.require("editor")
        p.require_environment(body.environment)
        errors = []
        if len(body.variants) < 2:
            errors.append("an experiment needs at least two variants")
        total = sum(v.allocation_bp for v in body.variants)
        if total != 10_000:
            errors.append(f"variant allocations must sum to 10000 basis points (100%), got {total}")
        if sum(v.is_control for v in body.variants) != 1:
            errors.append("exactly one variant must be the control")
        if len({v.key for v in body.variants}) != len(body.variants):
            errors.append("variant keys must be unique")
        if errors:
            raise ApiError(422, "; ".join(errors), errors)
        with self.db.session(p.tenant) as s:
            if s.scalar(select(Experiment.id).where(Experiment.org_id == p.org_id,
                                                    Experiment.environment == body.environment,
                                                    Experiment.key == body.key)):
                raise ApiError(409, f"experiment {body.key!r} already exists")
            try:
                flag = self._flag(s, p, body.environment, body.flag)
            except ApiError:
                raise ApiError(422, f"flag {body.flag!r} does not exist in {body.environment}")
            primary = self._metric(s, p, body.environment, body.primary_metric)
            if body.mode == "bandit" and primary.kind != "CONVERSION":
                raise ApiError(422, "bandit mode needs a CONVERSION primary metric")
            secondary = [self._metric(s, p, body.environment, k) for k in body.secondary_metrics]
            guard_metrics = [self._metric(s, p, body.environment, g.metric) for g in body.guardrails]
            layer = self._get_or_create_layer(s, p, body.environment, body.layer)
            size = int(round(body.traffic_pct * layer.bucket_count / 100))
            rng = find_range(taken_ranges(s, layer.id), size, layer.bucket_count)
            if rng is None:
                raise ApiError(422, f"layer {body.layer!r} has no free range of {size} buckets "
                                    f"({body.traffic_pct}% traffic): the layer range is taken")
            e = Experiment(**self._tenant(p), environment=body.environment, key=body.key, flag_id=flag.id,
                           layer_id=layer.id, status="DRAFT", hypothesis=body.hypothesis,
                           salt=new_salt("e"), traffic_pct=body.traffic_pct, primary_metric_id=primary.id,
                           test_type=body.test.type, alpha=body.test.alpha,
                           pre_period_days=body.test.pre_period_days, cuped=body.test.cuped,
                           mde=body.test.mde, planned_sample_size=body.test.planned_sample_size,
                           correction=body.test.correction, mode=body.mode, sticky_hours=body.sticky_hours,
                           srm_action=body.srm_action, late_limit_hours=body.late_limit_hours,
                           created_by=p.actor)
            for i, v in enumerate(body.variants):
                payload = dict(v.payload or {})
                if v.value is not None:
                    payload["value"] = v.value
                e.variants.append(Variant(**self._tenant(p), environment=body.environment, key=v.key,
                                          position=i, allocation_bp=v.allocation_bp,
                                          planned_bp=v.allocation_bp, is_control=v.is_control,
                                          payload=payload))
            s.add(e)
            s.flush()
            s.add(LayerAllocation(**self._tenant(p), environment=body.environment, experiment_id=e.id,
                                  layer_id=layer.id, bucket_from=rng[0], bucket_to=rng[1]))
            for m in secondary:
                s.add(ExperimentMetric(**self._tenant(p), environment=body.environment,
                                       experiment_id=e.id, metric_id=m.id))
            for g, m in zip(body.guardrails, guard_metrics):
                s.add(Guardrail(**self._tenant(p), environment=body.environment, experiment_id=e.id,
                                metric_id=m.id, max_relative_drop=g.max_relative_drop,
                                min_samples=g.min_samples, action=g.action, alpha=g.alpha))
            s.flush()
            out = experiment_dict(s, e)
            self._audit(s, p, body.environment, "experiment", out["id"], "create", None, out)
        return out

    TRANSITIONS = {"start": (("DRAFT",), "RUNNING"), "pause": (("RUNNING",), "PAUSED"),
                   "resume": (("PAUSED",), "RUNNING"), "stop": (("RUNNING", "PAUSED"), "STOPPED")}

    def transition(self, p: Principal, exp_id: str | int, action: str, reason: str = "") -> dict:
        p.require("editor")
        allowed, target = self.TRANSITIONS[action]
        with self.db.session(p.tenant) as s:
            e = self._experiment(s, p, exp_id)
            self._check_prod_approval(s, p, e.environment)
            if e.status not in allowed:
                raise ApiError(409, f"cannot {action} an experiment that is {e.status}")
            if target == "RUNNING":
                other = s.scalar(select(Experiment).where(Experiment.flag_id == e.flag_id,
                                                          Experiment.status == "RUNNING",
                                                          Experiment.id != e.id))
                if other is not None:
                    raise ApiError(409, f"flag already runs experiment {other.key!r}")
            before = experiment_dict(s, e)
            e.status = target
            if action == "start" and e.start_at is None:
                e.start_at = utcnow()
            if action == "stop":
                e.end_at = utcnow()
                alloc = s.scalar(select(LayerAllocation).where(LayerAllocation.experiment_id == e.id))
                if alloc is not None:
                    alloc.active = False  # release the layer range
            s.flush()
            after = experiment_dict(s, e)
            self._audit(s, p, e.environment, "experiment", after["id"], action, before, after, reason)
            env, eid = e.environment, e.id
        after["configVersion"] = self.publisher.publish(p.org_id, p.team_id, env)
        if action == "stop":
            self.publisher.notify(bus.COMPUTE_CHANNEL, {"experiment_id": eid, "final": True})
        return after

    def update_experiment(self, p: Principal, exp_id: str | int, body: schemas.ExperimentPatch) -> dict:
        p.require("editor")
        with self.db.session(p.tenant) as s:
            e = self._experiment(s, p, exp_id)
            self._check_prod_approval(s, p, e.environment)
            before = experiment_dict(s, e)
            if body.hypothesis is not None:
                e.hypothesis = body.hypothesis
            if body.traffic_pct is not None and body.traffic_pct != e.traffic_pct:
                if e.status not in ("DRAFT", "RUNNING", "PAUSED"):
                    raise ApiError(409, "traffic can only change before the experiment stops")
                layer = s.get(Layer, e.layer_id)
                alloc = s.scalar(select(LayerAllocation).where(LayerAllocation.experiment_id == e.id))
                size = int(round(body.traffic_pct * layer.bucket_count / 100))
                rng = extend_range(taken_ranges(s, layer.id, exclude_experiment=e.id),
                                   (alloc.bucket_from, alloc.bucket_to), size, layer.bucket_count)
                if rng is None:
                    raise ApiError(422, "cannot resize: the neighbouring layer range is taken")
                alloc.bucket_from, alloc.bucket_to = rng
                e.traffic_pct = body.traffic_pct
            s.flush()
            after = experiment_dict(s, e)
            self._audit(s, p, e.environment, "experiment", after["id"], "update", before, after, body.reason)
            env, running = e.environment, e.status == "RUNNING"
        if running:
            after["configVersion"] = self.publisher.publish(p.org_id, p.team_id, env)
        return after

    def request_compute(self, p: Principal, exp_id: str | int) -> dict:
        p.require("editor")
        with self.db.session(p.tenant) as s:
            e = self._experiment(s, p, exp_id)
        self.publisher.notify(bus.COMPUTE_CHANNEL, {"experiment_id": e.id})
        return {"requested": True, "id": f"e-{e.id}"}

    def assignment(self, p: Principal, exp_id: str | int, user_id: str, attributes: dict) -> dict:
        """The Assignment entity: computed by the pure bucketing function, and as recorded by exposures."""
        with self.db.session(p.tenant) as s:
            e = self._experiment(s, p, exp_id)
            flag = s.get(Flag, e.flag_id)
            cfg = build_config(s, p.org_id, p.team_id, e.environment, 0, utcnow())
            exp_key, env = e.key, e.environment
        ev = evaluate_flag(cfg, flag.key, {**attributes, "user_id": user_id})
        computed = {"variant": ev.variant if ev.experiment == exp_key else None, "reason": ev.reason,
                    "value": ev.value}
        recorded = None
        if self.event_store is not None:
            try:
                recorded = self.event_store.assignment(p.org_id, env, exp_key, user_id)
            except Exception:  # the event store is optional for this endpoint
                recorded = None
        return {"experiment": exp_key, "userId": user_id, "computed": computed, "recorded": recorded}

    # -------------------------------------------------------------- rollouts
    def create_rollout(self, p: Principal, body: schemas.RolloutIn) -> dict:
        p.require("editor")
        p.require_environment(body.environment)
        if not body.steps:
            raise ApiError(422, "a rollout needs at least one step")
        now = utcnow()
        steps = []
        for st in body.steps:
            if st.at:
                at = aware(datetime.fromisoformat(st.at.replace("Z", "+00:00")))
            else:
                at = now + timedelta(hours=st.after_hours or 0, minutes=st.after_minutes or 0,
                                     seconds=st.after_seconds or 0)
            steps.append({"at": iso(at), "percent": st.percent, "applied": False})
        steps.sort(key=lambda x: x["at"])
        with self.db.session(p.tenant) as s:
            self._check_prod_approval(s, p, body.environment)
            f = self._flag(s, p, body.environment, body.flag)
            sched = RolloutSchedule(**self._tenant(p), environment=body.environment, flag_id=f.id,
                                    steps=steps, gated=body.gated)
            s.add(sched)
            s.flush()
            rule = Rule(**self._tenant(p), environment=body.environment, flag_id=f.id,
                        rule_key=f"rollout-{sched.id}", position=len(f.rules), conditions=None,
                        serve={"rollout": {"percent": 0, "value": body.value}}, schedule_id=sched.id)
            s.add(rule)
            s.flush()
            sched.rule_id = rule.id
            out = {"id": sched.id, "flag": f.key, "environment": f.environment, "steps": steps,
                   "gated": body.gated, "status": sched.status}
            self._audit(s, p, body.environment, "rollout_schedule", sched.id, "create", None, out)
        self.publisher.publish(p.org_id, p.team_id, body.environment)
        self.apply_due_rollouts(now)
        return out

    def list_rollouts(self, p: Principal, environment: str) -> list[dict]:
        p.require_environment(environment)
        with self.db.session(p.tenant) as s:
            rows = s.execute(select(RolloutSchedule, Flag).join(Flag, Flag.id == RolloutSchedule.flag_id)
                             .where(RolloutSchedule.org_id == p.org_id, RolloutSchedule.team_id == p.team_id,
                                    RolloutSchedule.environment == environment)).all()
            return [{"id": r.id, "flag": f.key, "environment": r.environment, "steps": r.steps,
                     "gated": r.gated, "status": r.status} for r, f in rows]

    @staticmethod
    def flag_healthy(s: Session, flag: Flag) -> tuple[bool, str]:
        """Rollout gate: the flag is not killed and its experiments' guardrails are healthy."""
        if flag.killed:
            return False, "flag is killed"
        exps = s.scalars(select(Experiment).where(Experiment.flag_id == flag.id,
                                                  Experiment.status.in_(("RUNNING", "PAUSED", "STOPPED")))).all()
        for e in exps:
            if e.health != "HEALTHY":
                return False, f"experiment {e.key} health is {e.health}"
            run = s.scalar(select(AnalysisRun).where(AnalysisRun.experiment_id == e.id)
                           .order_by(AnalysisRun.id.desc()).limit(1))
            if run is not None and any(g.get("breached") for g in run.guardrails or []):
                return False, f"guardrail breached on {e.key}"
        return True, "healthy"

    def apply_due_rollouts(self, now: datetime | None = None) -> int:
        """Scheduler tick (every 10 s): apply due steps, each as a normal audited, signed change."""
        now = now or utcnow()
        applied = 0
        publish: set[tuple[int, int, str]] = set()
        with self.worker_db.session() as s:
            q = select(RolloutSchedule).where(RolloutSchedule.status.in_(("ACTIVE", "BLOCKED")))
            if self.worker_db.is_postgres:
                q = q.with_for_update(skip_locked=True)
            for sched in s.scalars(q).all():
                steps = [dict(x) for x in sched.steps]
                due = [i for i, st in enumerate(steps)
                       if not st["applied"] and aware(datetime.fromisoformat(st["at"].replace("Z", "+00:00"))) <= now]
                if not due:
                    continue
                flag = s.get(Flag, sched.flag_id)
                if sched.gated:
                    ok, why = self.flag_healthy(s, flag)
                    if not ok:
                        if sched.status != "BLOCKED":
                            sched.status = "BLOCKED"
                            self._audit(s, SYSTEM, sched.environment, "rollout_schedule", sched.id, "blocked",
                                        None, {"reason": why}, why, sched.org_id, sched.team_id)
                        continue
                last = due[-1]
                rule = s.get(Rule, sched.rule_id)
                before = flag_dict(flag)
                serve = dict(rule.serve)
                serve["rollout"] = {**serve.get("rollout", {}), "percent": steps[last]["percent"]}
                rule.serve = serve
                for i in due:
                    steps[i]["applied"] = True
                    steps[i]["appliedAt"] = iso(now)
                sched.steps = steps
                sched.status = "DONE" if all(st["applied"] for st in steps) else "ACTIVE"
                flag.version += 1
                flag.updated_at = now
                s.flush()
                self._audit(s, SYSTEM, sched.environment, "flag", flag.key, "rollout_step", before,
                            flag_dict(flag), f"scheduled rollout {sched.id}: {steps[last]['percent']}%",
                            sched.org_id, sched.team_id)
                publish.add((sched.org_id, sched.team_id, sched.environment))
                applied += 1
        for org, team, env in publish:
            self.publisher.publish(org, team, env)
        return applied

    # ------------------------------------------------------------------ keys
    def create_key(self, p: Principal, body: schemas.KeyIn) -> dict:
        p.require("admin")
        p.require_environment(body.environment)
        if body.prod_approver and not p.prod_approver:
            raise Forbidden("only a prod-approver can create a prod-approver key")
        raw, prefix, h = new_api_key(body.kind, body.environment)
        with self.db.session(p.tenant) as s:
            k = ApiKey(**self._tenant(p), environment=body.environment, kind=body.kind, name=body.name,
                       prefix=prefix, hash=h, scope={"prodApprover": body.prod_approver})
            s.add(k)
            s.flush()
            meta = {"id": k.id, "kind": k.kind, "environment": k.environment, "name": k.name,
                    "prefix": prefix, "prodApprover": body.prod_approver}
            self._audit(s, p, body.environment, "api_key", k.id, "create", None, meta)
        self.publisher.notify(bus.KEYS_CHANNEL, {"created": meta["id"]})
        return {**meta, "key": raw}

    def list_keys(self, p: Principal) -> list[dict]:
        p.require("admin")
        with self.db.session(p.tenant) as s:
            return [{"id": k.id, "kind": k.kind, "environment": k.environment, "name": k.name,
                     "prefix": k.prefix, "revoked": k.revoked, "createdAt": iso(k.created_at)}
                    for k in s.scalars(select(ApiKey).where(ApiKey.org_id == p.org_id,
                                                            ApiKey.team_id == p.team_id)).all()]

    # ----------------------------------------------------------------- audit
    def list_audit(self, p: Principal, entity: str | None, entity_id: str | None, limit: int = 200) -> list[dict]:
        with self.db.session(p.tenant) as s:
            q = select(AuditLog).where(AuditLog.org_id == p.org_id, AuditLog.team_id == p.team_id)
            if entity:
                q = q.where(AuditLog.entity == entity)
            if entity_id:
                q = q.where(AuditLog.entity_id == entity_id)
            if p.environment:
                q = q.where(AuditLog.environment == p.environment)
            rows = s.scalars(q.order_by(AuditLog.id.desc()).limit(min(limit, 1000))).all()
            return [{"id": r.id, "at": iso(r.at), "actor": r.actor, "entity": r.entity,
                     "entityId": r.entity_id, "action": r.action, "environment": r.environment,
                     "before": r.before, "after": r.after, "reason": r.reason, "hash": r.hash,
                     "prevHash": r.prev_hash} for r in rows]

    def verify_audit(self, p: Principal) -> dict:
        with self.db.session(p.tenant) as s:
            return audit.verify_chain(s, p.org_id, p.team_id)

    def notifications(self, p: Principal, limit: int = 50) -> list[dict]:
        with self.db.session(p.tenant) as s:
            rows = s.scalars(select(Notification).where(Notification.org_id == p.org_id,
                                                        Notification.team_id == p.team_id)
                             .order_by(Notification.id.desc()).limit(limit)).all()
            return [{"id": n.id, "experimentId": f"e-{n.experiment_id}" if n.experiment_id else None,
                     "kind": n.kind, "message": n.message, "at": iso(n.at), "environment": n.environment}
                    for n in rows]

    def counts(self, p: Principal) -> dict:
        with self.db.session(p.tenant) as s:
            return {"flags": s.scalar(select(func.count(Flag.id))),
                    "experiments": s.scalar(select(func.count(Experiment.id)))}
