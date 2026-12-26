"""Shape stored results for GET /api/experiments/{id}/results, /health and /history."""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..common.models import AnalysisRun, Experiment, Metric, Result, Variant
from .service import iso

ROLE_ORDER = {"PRIMARY": 0, "SECONDARY": 1, "GUARDRAIL": 2}


def latest_run(s: Session, e: Experiment) -> AnalysisRun | None:
    final = s.scalar(select(AnalysisRun).where(AnalysisRun.experiment_id == e.id, AnalysisRun.is_final.is_(True))
                     .order_by(AnalysisRun.id.desc()).limit(1))
    if final is not None:
        return final
    return s.scalar(select(AnalysisRun).where(AnalysisRun.experiment_id == e.id, AnalysisRun.as_of.is_(None))
                    .order_by(AnalysisRun.id.desc()).limit(1))


def health_payload(e: Experiment, run: AnalysisRun | None) -> dict:
    if run is None:
        return {"status": e.health, "srm": None, "guardrails": [], "dataQuality": None}
    srm = dict(run.srm or {})
    return {"status": e.health,
            "srm": {"pValue": srm.get("pValue"), "ok": run.srm_ok, "chi2": srm.get("chi2"),
                    "observed": srm.get("observed"), "expected": srm.get("expected"),
                    "breakdown": srm.get("breakdown", []), "skipped": srm.get("skipped")},
            "guardrails": run.guardrails or [], "dataQuality": run.data_quality or {}}


def _comparison(r: Result, control: Result, alpha: float, bandit: bool) -> dict:
    sig_p = r.p_value_adjusted if r.p_value_adjusted is not None else r.p_value
    out = {"variant": None, "control": control.mean, "treatment": r.mean, "nControl": control.n,
           "nTreatment": r.n, "relativeEffect": r.rel_effect, "ci": [r.rel_ci_low, r.rel_ci_high],
           "absoluteEffect": r.effect, "absoluteCi": [r.ci_low, r.ci_high], "pValue": r.p_value,
           "pValueAdjusted": r.p_value_adjusted,
           "significant": bool(sig_p is not None and sig_p < alpha),
           "varianceReduction": r.variance_reduction, "varRaw": r.var_raw, "varAdjusted": r.var_adjusted,
           "method": r.method, "status": r.status, "bayes": r.bayes,
           "sequential": r.seq_state}
    if bandit:
        for k in ("pValue", "pValueAdjusted", "ci", "absoluteCi", "significant"):
            out[k] = None
    return out


def results_payload(s: Session, e: Experiment) -> dict:
    run = latest_run(s, e)
    base = {"id": f"e-{e.id}", "key": e.key, "status": e.status, "mode": e.mode, "testType": e.test_type,
            "alpha": e.alpha, "health": health_payload(e, run)}
    if run is None:
        return {**base, "computedAt": None, "metrics": [], "decision": "waiting_for_data", "warnings": []}
    rows = s.execute(select(Result, Metric, Variant).join(Metric, Metric.id == Result.metric_id)
                     .join(Variant, Variant.id == Result.variant_id).where(Result.run_id == run.id)).all()
    by_metric: dict[int, list] = {}
    for r, m, v in rows:
        if r.role == "GUARDRAIL":
            continue
        by_metric.setdefault(m.id, []).append((r, m, v))
    metrics = []
    bandit = e.mode == "bandit"
    for items in sorted(by_metric.values(), key=lambda it: (ROLE_ORDER[it[0][0].role], it[0][1].key)):
        m = items[0][1]
        items.sort(key=lambda x: x[2].position)
        control = next((r for r, _, v in items if v.is_control), None)
        comparisons = []
        for r, _, v in items:
            if v.is_control or control is None:
                continue
            c = _comparison(r, control, e.alpha, bandit)
            c["variant"] = v.key
            comparisons.append(c)
        entry = {"metric": m.key, "name": m.name, "kind": m.kind, "role": items[0][0].role,
                 "direction": m.direction,
                 "variants": [{"variant": v.key, "isControl": v.is_control, "n": r.n, "mean": r.mean,
                               "variance": r.variance} for r, _, v in items],
                 "comparisons": comparisons}
        if comparisons:  # the design doc's flat shape, for the first treatment
            first = comparisons[0]
            entry.update({k: first[k] for k in ("control", "treatment", "relativeEffect", "ci", "pValue",
                                                 "pValueAdjusted", "significant", "varianceReduction",
                                                 "method", "bayes")})
        metrics.append(entry)
    out = {**base, "computedAt": iso(run.computed_at), "dataCutoff": iso(run.data_cutoff),
           "isFinal": run.is_final, "decision": run.decision, "warnings": list(run.warnings or []),
           "metrics": metrics, "bandit": run.bandit}
    if not run.srm_ok:
        out["metrics"] = []
        out["hiddenReason"] = ("Sample ratio mismatch detected: the groups are not the configured split, "
                               "so every metric is untrustworthy. Results are hidden until the cause is fixed.")
    return out


def history_payload(s: Session, e: Experiment, limit: int = 200) -> list[dict]:
    runs = s.scalars(select(AnalysisRun).where(AnalysisRun.experiment_id == e.id, AnalysisRun.as_of.is_(None))
                     .order_by(AnalysisRun.id.desc()).limit(limit)).all()
    out = []
    for run in reversed(runs):
        rows = s.execute(select(Result, Variant).join(Variant, Variant.id == Result.variant_id)
                         .where(Result.run_id == run.id, Result.role == "PRIMARY")).all()
        out.append({"computedAt": iso(run.computed_at), "srmPValue": run.srm_p_value, "srmOk": run.srm_ok,
                    "decision": run.decision,
                    "variants": [{"variant": v.key, "n": r.n, "mean": r.mean, "relativeEffect": r.rel_effect,
                                  "ci": [r.rel_ci_low, r.rel_ci_high], "pValue": r.p_value,
                                  "probBetter": (r.bayes or {}).get("prob_treatment_better")}
                                 for r, v in rows],
                    "bandit": (run.bandit or {}).get("allocationBp")})
    return out
