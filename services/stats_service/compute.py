"""One computation run of one experiment (design doc 5.3, 5.4, 6, 7, 8).

Every run recomputes per-user values from raw events (never increments), so
re-running cannot double count. Steps:

1. SRM: unique exposed users per variant vs the *planned* allocation (chi-squared,
   p < 0.001 -> SRM DETECTED, results hidden, owner alerted, optional pause),
   plus a per-segment breakdown (platform, country, SDK version).
2. Metrics: per-user rows from the event store -> stats.engine (Welch / z /
   delta method, or mSPRT; CUPED; Bayesian view). Sequential state is carried
   from the previous run.
3. Holm (or BH) over the secondary metrics; the primary is tested at full alpha.
4. Guardrails: one-sided sequential test against the limit; a breach with
   AUTO_STOP stops the experiment (same propagation path as the kill switch).
5. Bandit mode: Thompson sampling sets new allocations.
6. Write an analysis_run and one result row per metric and variant. Stopped
   experiments get a final result frozen at a data cutoff, never recomputed.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from datetime import datetime, timezone

import numpy as np
from sqlalchemy import select

from stats import bandit as bandit_mod
from stats.engine import AnalysisConfig, ArmData, analyze
from stats.multiple_testing import adjust
from stats.srm import srm_breakdown, srm_check

from ..common import audit
from ..common.db import Database
from ..common.eventstore import ExperimentQuery, MetricSpec, UserRow, from_ms
from ..common.models import (AnalysisRun, Experiment, ExperimentMetric, Guardrail, LayerAllocation, Metric,
                             Notification, Result)
from ..common.publisher import Publisher, RemotePublisher, mark_needs_publish

log = logging.getLogger("trialrun.stats")
SYSTEM_ACTOR = "system:stats-service"
BANDIT_FLOOR = 0.05


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def aware(dt: datetime | None) -> datetime | None:
    return None if dt is None else (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc))


def clean(obj):
    """JSON-safe copy: non-finite floats -> None, numpy scalars -> Python (JSONB rejects NaN)."""
    if isinstance(obj, dict):
        return {str(k): clean(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [clean(v) for v in obj]
    if isinstance(obj, (np.floating, float)):
        f = float(obj)
        return f if math.isfinite(f) else None
    if isinstance(obj, np.integer):
        return int(obj)
    if isinstance(obj, np.bool_):
        return bool(obj)
    return obj


def _num(x):
    if x is None:
        return None
    x = float(x)
    return x if math.isfinite(x) else None


@dataclass
class ComputeOutcome:
    experiment_id: int
    run_id: int | None
    srm: dict
    metrics: list[dict]
    guardrails: list[dict]
    decision: str
    warnings: list[str]
    actions: list[str]
    seq_states: dict
    data_quality: dict
    bandit: dict | None = None
    hidden: bool = False
    extra: dict = field(default_factory=dict)


def arm_data(rows: list[UserRow], kind: str, key: str) -> ArmData:
    """Per-user values for one variant. Users without pre-period data get NaN
    (CUPED replaces it by the mean of X); for conversions X is a 0/1 indicator."""
    if kind == "CONVERSION":
        vals = [1.0 if r.value_count > 0 else 0.0 for r in rows]
        pre = [1.0 if r.pre_count > 0 else 0.0 for r in rows]
        return ArmData(key, np.array(vals), np.array(pre))
    if kind == "COUNT":
        return ArmData(key, np.array([float(r.value_count) for r in rows]),
                       np.array([float(r.pre_count) if r.pre_count else np.nan for r in rows]))
    if kind == "SUM":
        return ArmData(key, np.array([r.value_sum for r in rows]),
                       np.array([r.pre_sum if r.pre_count else np.nan for r in rows]))
    if kind == "MEAN":
        have = [r for r in rows if r.value_count > 0]
        return ArmData(key, np.array([r.value_sum / r.value_count for r in have]),
                       np.array([r.pre_sum / r.pre_count if r.pre_count else np.nan for r in have]))
    if kind == "RATIO":
        return ArmData(key, np.array([r.value_sum for r in rows]),
                       denominators=np.array([float(r.den_count) for r in rows]))
    raise ValueError(kind)


class Computer:
    def __init__(self, db: Database, store, publisher: Publisher | RemotePublisher | None = None,
                 bayes_draws: int = 100_000, seed: int | None = None):
        self.db = db
        self.store = store
        self.publisher = publisher
        self.bayes_draws = bayes_draws
        self.seed = seed

    # ----------------------------------------------------------- scheduling
    def due_experiments(self) -> list[int]:
        with self.db.session() as s:
            ids = list(s.scalars(select(Experiment.id).where(Experiment.status.in_(("RUNNING", "PAUSED")))))
            for e in s.scalars(select(Experiment).where(Experiment.status == "STOPPED")):
                if not s.scalar(select(AnalysisRun.id).where(AnalysisRun.experiment_id == e.id,
                                                             AnalysisRun.is_final.is_(True))):
                    ids.append(e.id)
        return sorted(ids)

    def run_due(self) -> list[ComputeOutcome]:
        out = []
        for eid in self.due_experiments():
            try:
                out.append(self.compute(eid))
            except Exception:
                log.exception("computation failed for experiment %s", eid)
        return out

    # ------------------------------------------------------------- compute
    def compute(self, experiment_id: int, *, as_of: datetime | None = None, final: bool | None = None,
                persist: bool = True, prev_states: dict | None = None) -> ComputeOutcome:
        publish: set[tuple[int, int, str]] = set()
        with self.db.session() as s:
            e = s.get(Experiment, experiment_id)
            if e is None:
                raise LookupError(experiment_id)
            if final is None:
                final = e.status == "STOPPED" and as_of is None
            if final and s.scalar(select(AnalysisRun.id).where(AnalysisRun.experiment_id == e.id,
                                                               AnalysisRun.is_final.is_(True))):
                raise RuntimeError("final result already written; it is never recomputed")
            variants = sorted(e.variants, key=lambda v: v.position)
            control = next(v for v in variants if v.is_control)
            treatments = [v for v in variants if not v.is_control]
            primary = s.get(Metric, e.primary_metric_id)
            secondary = list(s.scalars(select(Metric).join(ExperimentMetric, ExperimentMetric.metric_id == Metric.id)
                                       .where(ExperimentMetric.experiment_id == e.id)))
            guards = list(s.execute(select(Guardrail, Metric).join(Metric, Metric.id == Guardrail.metric_id)
                                    .where(Guardrail.experiment_id == e.id)))
            start = aware(e.start_at) or aware(e.created_at)
            now = utcnow()
            q = ExperimentQuery(e.org_id, e.environment, e.key, start=start,
                                end=as_of or aware(e.end_at), cutoff=now if final else None,
                                late_limit_hours=e.late_limit_hours,
                                pre_period_days=e.pre_period_days if e.cuped else 0)
            if prev_states is None:
                prev_states = self._previous_states(s, e.id)
            warnings: list[str] = []
            actions: list[str] = []

            # 1. SRM ------------------------------------------------------
            counts = self.store.exposure_counts(q)
            planned = {v.key: (v.planned_bp or v.allocation_bp) for v in variants}
            unknown = {k: n for k, n in counts.items() if k not in planned}
            if unknown:
                warnings.append(f"exposures for unknown variants ignored: {unknown}")
            if e.mode == "bandit":
                srm = {"ok": True, "pValue": None, "observed": {k: counts.get(k, 0) for k in planned},
                       "skipped": "allocation changes over time in bandit mode"}
            else:
                res = srm_check(counts, planned)
                segs = srm_breakdown(self.store.exposure_segments(q), planned)
                srm = {"ok": res.ok, "pValue": res.p_value, "chi2": res.chi2, "df": res.df,
                       "threshold": res.threshold, "observed": res.observed, "expected": res.expected,
                       "breakdown": [{"dimension": f.dimension, "value": f.value, "pValue": f.p_value,
                                      "users": f.total, "observedShare": f.observed_share,
                                      "expectedShare": f.expected_share} for f in segs]}
            srm_ok = bool(srm["ok"])

            # 2. metrics --------------------------------------------------
            metric_plan = [(primary, "PRIMARY", None)] + [(m, "SECONDARY", None) for m in secondary] + \
                          [(m, "GUARDRAIL", g) for g, m in guards]
            rows_out: list[dict] = []
            seq_out: dict = {}
            guard_out: list[dict] = []
            for m, role, g in metric_plan:
                spec = MetricSpec(m.key, m.kind, m.event_name, m.window_hours, m.denominator_event)
                rows = self.store.user_rows(q, spec)
                by_var: dict[str, list[UserRow]] = {v.key: [] for v in variants}
                for r in rows:
                    if r.variant in by_var:
                        by_var[r.variant].append(r)
                arms = {k: arm_data(v, m.kind, k) for k, v in by_var.items()}
                c_arm = arms[control.key]
                rows_out.append(self._summary_row(m, role, control, c_arm, None))
                for t in treatments:
                    t_arm = arms[t.key]
                    state_key = f"{m.id}:{t.id}:{role}"
                    if c_arm.values.size < 2 or t_arm.values.size < 2:
                        rows_out.append(self._summary_row(m, role, t, t_arm, None, status="INSUFFICIENT"))
                        if g is not None:
                            guard_out.append(self._guard_dict(g, m, t, None, c_arm, t_arm))
                        continue
                    if e.mode == "bandit" and role != "GUARDRAIL":
                        rows_out.append(self._summary_row(m, role, t, t_arm, None, status="BANDIT"))
                        continue
                    cfg = AnalysisConfig(
                        kind=m.kind,
                        test_type="sequential" if g is not None else e.test_type,
                        alpha=2 * g.alpha if g is not None else e.alpha,   # one-sided guardrail level
                        cuped=bool(e.cuped) and g is None,
                        higher_is_better=m.direction == "increase",
                        mde_rel=e.mde, bayes=g is None, bayes_draws=self.bayes_draws, seed=self.seed)
                    ma = analyze(cfg, c_arm, t_arm, seq_state=prev_states.get(state_key))
                    if ma.seq_state:
                        seq_out[state_key] = ma.seq_state
                    rows_out.append(self._summary_row(m, role, t, t_arm, ma))
                    if g is not None:
                        guard_out.append(self._guard_dict(g, m, t, ma, c_arm, t_arm))

            # 3. multiple testing over secondary metrics ---------------------
            for t in treatments:
                sec = [r for r in rows_out if r["role"] == "SECONDARY" and r["variantKey"] == t.key
                       and r.get("pValue") is not None]
                if sec:
                    for r, adj in zip(sec, adjust([r["pValue"] for r in sec], e.correction)):
                        r["pValueAdjusted"] = adj
                        r["significant"] = adj < e.alpha
            for r in rows_out:
                if r["role"] == "PRIMARY" and r.get("pValue") is not None:
                    r["pValueAdjusted"] = r["pValue"]

            # 5. bandit -----------------------------------------------------
            bandit_info = None
            if e.mode == "bandit":
                bandit_info = self._bandit(rows_out, variants, primary)

            # data quality, decision, warnings
            dq = self.store.data_quality(q, {m.event_name for m, _, _ in metric_plan} |
                                         {m.denominator_event for m, _, _ in metric_plan if m.denominator_event})
            dq["exposedUsers"] = {k: counts.get(k, 0) for k in planned}
            if unknown:
                dq["unknownVariants"] = unknown
            data_cutoff = from_ms(dq["maxIngestMs"]) if dq.get("maxIngestMs") else None
            if e.test_type == "fixed" and e.planned_sample_size and e.mode == "ab":
                n_min = min(counts.get(v.key, 0) for v in variants)
                if n_min < e.planned_sample_size:
                    warnings.append(f"Fixed-horizon test read early: {n_min} of the planned "
                                    f"{e.planned_sample_size} users per variant. p-values are only valid at "
                                    f"the planned sample size; use a sequential test to look any time.")
            breached = [g for g in guard_out if g["breached"]]
            decision = self._decision(srm_ok, breached, bandit_info, rows_out, primary, final)

            outcome = ComputeOutcome(e.id, None, srm, rows_out, guard_out, decision, warnings, actions,
                                     seq_out, dq, bandit_info, hidden=not srm_ok)
            if not persist:
                return outcome

            # actions -------------------------------------------------------
            if not srm_ok and e.health != "SRM_DETECTED":
                e.health = "SRM_DETECTED"
                actions.append("srm_detected")
                top = srm["breakdown"][0] if srm.get("breakdown") else None
                hint = f" Largest mismatch: {top['dimension']}={top['value']} (p={top['pValue']:.2g})." if top else ""
                msg = f"SRM detected on {e.key}: p={srm['pValue']:.3g} < 0.001.{hint} Results are hidden."
                self._notify(s, e, "SRM_DETECTED", msg)
                audit.record(s, org_id=e.org_id, team_id=e.team_id, environment=e.environment,
                             actor=SYSTEM_ACTOR, entity="experiment", entity_id=f"e-{e.id}",
                             action="srm_detected", before=None, after={"srm": clean(srm)}, reason=msg)
                if e.srm_action == "PAUSE" and e.status == "RUNNING":
                    e.status = "PAUSED"
                    actions.append("paused")
                    publish.add((e.org_id, e.team_id, e.environment))
            if breached and e.status == "RUNNING":
                stop = [g for g in breached if g["action"] == "AUTO_STOP"]
                if stop:
                    self._auto_stop(s, e, stop, now)
                    actions.append("auto_stopped")
                    publish.add((e.org_id, e.team_id, e.environment))
                elif e.health == "HEALTHY":
                    e.health = "GUARDRAIL_BREACHED"
                    msg = "Guardrail breached: " + ", ".join(f"{g['metric']} on {g['variant']}" for g in breached)
                    self._notify(s, e, "GUARDRAIL_ALERT", msg)
                    audit.record(s, org_id=e.org_id, team_id=e.team_id, environment=e.environment,
                                 actor=SYSTEM_ACTOR, entity="experiment", entity_id=f"e-{e.id}",
                                 action="guardrail_alert", after={"guardrails": clean(breached)}, reason=msg)
                    actions.append("guardrail_alert")
            if bandit_info and e.status == "RUNNING" and not final and bandit_info.get("reallocate"):
                before = {v.key: v.allocation_bp for v in variants}
                for v in variants:
                    v.allocation_bp = bandit_info["allocationBp"][v.key]
                audit.record(s, org_id=e.org_id, team_id=e.team_id, environment=e.environment,
                             actor=SYSTEM_ACTOR, entity="experiment", entity_id=f"e-{e.id}",
                             action="bandit_reallocate", before=before, after=bandit_info["allocationBp"],
                             reason="Thompson sampling update")
                actions.append("bandit_reallocated")
                publish.add((e.org_id, e.team_id, e.environment))

            run = AnalysisRun(org_id=e.org_id, team_id=e.team_id, environment=e.environment,
                              experiment_id=e.id, computed_at=now, as_of=as_of, data_cutoff=data_cutoff,
                              is_final=bool(final), srm_p_value=_num(srm.get("pValue")), srm_ok=srm_ok,
                              srm=clean(srm), guardrails=clean(guard_out), data_quality=clean(dq),
                              bandit=clean(bandit_info), decision=decision, warnings=warnings)
            s.add(run)
            s.flush()
            for r in rows_out:
                s.add(Result(org_id=e.org_id, team_id=e.team_id, environment=e.environment,
                             experiment_id=e.id, run_id=run.id, metric_id=r["metricId"],
                             variant_id=r["variantId"], role=r["role"], computed_at=now, n=r["n"],
                             mean=_num(r["mean"]), variance=_num(r["variance"]), effect=_num(r.get("effect")),
                             rel_effect=_num(r.get("relEffect")), ci_low=_num(r.get("ciLow")),
                             ci_high=_num(r.get("ciHigh")), rel_ci_low=_num(r.get("relCiLow")),
                             rel_ci_high=_num(r.get("relCiHigh")), p_value=_num(r.get("pValue")),
                             p_value_adjusted=_num(r.get("pValueAdjusted")), srm_p_value=_num(srm.get("pValue")),
                             method=r.get("method", ""), status=r["status"],
                             variance_reduction=_num(r.get("varianceReduction")),
                             var_raw=_num(r.get("varRaw")), var_adjusted=_num(r.get("varAdjusted")),
                             seq_state=clean(r.get("seqState")), bayes=clean(r.get("bayes")),
                             data_cutoff=data_cutoff,
                             is_final=bool(final)))
            if final:
                e.status = "COMPLETED"
                actions.append("completed")
            for org, team, env in publish:
                mark_needs_publish(s, org, team, env)
            outcome.run_id = run.id
        if self.publisher is not None:
            for org, team, env in publish:
                self.publisher.publish(org, team, env)
        return outcome

    # -------------------------------------------------------------- helpers
    @staticmethod
    def _previous_states(s, experiment_id: int) -> dict:
        run = s.scalar(select(AnalysisRun).where(AnalysisRun.experiment_id == experiment_id,
                                                 AnalysisRun.as_of.is_(None))
                       .order_by(AnalysisRun.id.desc()).limit(1))
        if run is None:
            return {}
        out = {}
        for r in s.scalars(select(Result).where(Result.run_id == run.id, Result.seq_state.is_not(None))):
            out[f"{r.metric_id}:{r.variant_id}:{r.role}"] = r.seq_state
        return out

    @staticmethod
    def _summary_row(m: Metric, role: str, v, arm: ArmData, ma, status: str = "OK") -> dict:
        vals = arm.values
        if m.kind == "RATIO" and arm.denominators is not None and arm.denominators.sum() > 0:
            mean = float(vals.sum() / arm.denominators.sum())
        else:
            mean = float(vals.mean()) if vals.size else None
        row = {"metricId": m.id, "metric": m.key, "kind": m.kind, "direction": m.direction, "role": role,
               "variantId": v.id, "variantKey": v.key, "isControl": v.is_control, "n": int(vals.size),
               "mean": mean, "variance": float(vals.var(ddof=1)) if vals.size > 1 else None, "status": status}
        if ma is not None:
            t = ma.test
            row.update({"effect": t.effect, "relEffect": t.rel_effect, "ciLow": t.ci_low, "ciHigh": t.ci_high,
                        "relCiLow": t.rel_ci_low, "relCiHigh": t.rel_ci_high, "pValue": t.p_value,
                        "significant": t.significant, "method": ma.method,
                        "varianceReduction": ma.variance_reduction, "varRaw": ma.var_raw,
                        "varAdjusted": ma.var_adjusted, "seqState": ma.seq_state, "bayes": ma.bayes,
                        "controlMean": t.control_mean, "treatmentMean": t.treatment_mean})
        return row

    @staticmethod
    def _guard_dict(g: Guardrail, m: Metric, t, ma, c_arm: ArmData, t_arm: ArmData) -> dict:
        nc, nt = int(c_arm.values.size), int(t_arm.values.size)
        enough = nc >= g.min_samples and nt >= g.min_samples
        harm_lo = rel = None
        if ma is not None:
            rel = ma.test.rel_effect
            lo, hi = ma.test.rel_ci_low, ma.test.rel_ci_high
            # Relative harm = how much worse the treatment is. Its lower confidence bound
            # must exceed the limit for a (one-sided, sequential) significant breach.
            if m.direction == "increase":
                harm_lo = -hi if hi is not None else None
            else:
                harm_lo = lo
        breached = bool(enough and harm_lo is not None and harm_lo > g.max_relative_drop)
        status = "BREACHED" if breached else ("INSUFFICIENT" if not enough else "OK")
        return {"metric": m.key, "variant": t.key, "action": g.action, "limit": g.max_relative_drop,
                "alpha": g.alpha, "relativeEffect": rel, "harmLowerBound": harm_lo, "nControl": nc,
                "nTreatment": nt, "minSamples": g.min_samples, "breached": breached, "status": status}

    def _bandit(self, rows_out: list[dict], variants, primary: Metric) -> dict:
        prim = {r["variantKey"]: r for r in rows_out if r["role"] == "PRIMARY"}
        trials = [prim[v.key]["n"] for v in variants]
        succ = [int(round((prim[v.key]["mean"] or 0.0) * prim[v.key]["n"])) for v in variants]
        rng = np.random.default_rng(self.seed)
        probs = bandit_mod.win_probabilities(succ, trials, draws=10_000, rng=rng)
        weights = bandit_mod.apply_floor(probs, BANDIT_FLOOR)
        bp = bandit_mod.to_basis_points(weights)
        means = [(s_ + 1) / (n + 2) for s_, n in zip(succ, trials)]
        best = max(means)
        regret = float(sum(n * (best - mu) for n, mu in zip(trials, means)))
        new = {v.key: b for v, b in zip(variants, bp)}
        realloc = any(abs(new[v.key] - v.allocation_bp) >= 50 for v in variants) and sum(trials) > 0
        return {"probBest": {v.key: float(p) for v, p in zip(variants, probs)}, "allocationBp": new,
                "previousAllocationBp": {v.key: v.allocation_bp for v in variants},
                "posteriorMean": {v.key: mu for v, mu in zip(variants, means)},
                "conversions": {v.key: s_ for v, s_ in zip(variants, succ)},
                "users": {v.key: n for v, n in zip(variants, trials)}, "estimatedRegret": regret,
                "floor": BANDIT_FLOOR, "reallocate": realloc,
                "note": "Adaptive allocation breaks the t-test assumptions: p-values are not shown in bandit mode."}

    @staticmethod
    def _decision(srm_ok: bool, breached: list, bandit_info, rows_out: list[dict], primary: Metric,
                  final: bool) -> str:
        if not srm_ok:
            return "investigate_srm"
        if breached:
            return "stop_guardrail_breached"
        if bandit_info:
            best = max(bandit_info["probBest"], key=bandit_info["probBest"].get)
            return f"leading:{best}"
        prim = [r for r in rows_out if r["role"] == "PRIMARY" and not r["isControl"] and r.get("pValue") is not None]
        good = [r for r in prim if r["significant"] and (r["effect"] > 0) == (primary.direction == "increase")]
        bad = [r for r in prim if r["significant"] and r not in good]
        if good:
            best = max(good, key=lambda r: abs(r["relEffect"] or r["effect"]))
            return f"ship:{best['variantKey']}"
        if bad and len(bad) == len(prim):
            return "keep_control"
        return "no_significant_difference" if final else "keep_running"

    @staticmethod
    def _notify(s, e: Experiment, kind: str, message: str) -> None:
        s.add(Notification(org_id=e.org_id, team_id=e.team_id, environment=e.environment,
                           experiment_id=e.id, kind=kind, message=message))

    def _auto_stop(self, s, e: Experiment, breached: list[dict], now: datetime) -> None:
        """Stop, send everyone to control (treatment allocation 0), release the range, audit with evidence."""
        before = {"status": e.status, "allocationBp": {v.key: v.allocation_bp for v in e.variants}}
        e.status = "STOPPED"
        e.end_at = now
        e.health = "GUARDRAIL_BREACHED"
        for v in e.variants:
            v.allocation_bp = 10_000 if v.is_control else 0
        alloc = s.scalar(select(LayerAllocation).where(LayerAllocation.experiment_id == e.id))
        if alloc is not None:
            alloc.active = False
        msg = "Auto-stopped: " + "; ".join(
            f"{g['metric']} on {g['variant']} is worse by at least {g['harmLowerBound']:.1%} "
            f"(limit {g['limit']:.0%}, n={g['nControl']}/{g['nTreatment']})" for g in breached)
        audit.record(s, org_id=e.org_id, team_id=e.team_id, environment=e.environment, actor=SYSTEM_ACTOR,
                     entity="experiment", entity_id=f"e-{e.id}", action="auto_stop", before=before,
                     after={"status": "STOPPED", "allocationBp": {v.key: v.allocation_bp for v in e.variants},
                            "evidence": clean(breached)}, reason=msg)
        self._notify(s, e, "AUTO_STOP", msg)
