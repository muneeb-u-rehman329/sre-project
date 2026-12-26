"""The statistics engine: per-user values in, effect + interval + p-value out.

This is the single entry point used by the stats service, the A/A simulator
and the API's simulation endpoint, so every number shown anywhere goes
through the same code.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field

import numpy as np

from . import bayes as bayes_mod
from .cuped import cuped as cuped_adjust
from .sequential import SequentialState, default_tau2, sequential_result
from .ttest import RatioSummary, Summary, TestResult, proportions_ztest, ratio_ztest, welch_ttest

KINDS = ("CONVERSION", "COUNT", "SUM", "MEAN", "RATIO")


@dataclass
class ArmData:
    key: str
    values: np.ndarray
    pre: np.ndarray | None = None            # pre-period values, NaN = no data
    denominators: np.ndarray | None = None   # ratio metrics only


@dataclass
class AnalysisConfig:
    kind: str
    test_type: str = "fixed"         # fixed | sequential
    alpha: float = 0.05
    cuped: bool = False
    higher_is_better: bool = True
    mde_rel: float | None = 0.05     # used to choose tau^2 for the sequential test
    bayes: bool = True
    bayes_draws: int = 100_000
    seed: int | None = None


@dataclass
class MetricAnalysis:
    test: TestResult
    method: str
    control_var: float
    treatment_var: float
    variance_reduction: float | None = None
    var_raw: float | None = None
    var_adjusted: float | None = None
    theta: float | None = None
    seq_state: dict | None = None
    bayes: dict | None = None
    notes: list[str] = field(default_factory=list)

    @property
    def good_direction(self) -> bool:
        return self.test.effect > 0

    def to_dict(self) -> dict:
        d = asdict(self)
        d["test"] = self.test.to_dict()
        return d


def _arr(x) -> np.ndarray:
    return np.asarray(x, dtype=float)


def analyze(cfg: AnalysisConfig, control: ArmData, treatment: ArmData,
            seq_state: dict | None = None) -> MetricAnalysis:
    kind = cfg.kind.upper()
    if kind not in KINDS:
        raise ValueError(f"unknown metric kind {cfg.kind}")
    if cfg.test_type not in ("fixed", "sequential"):
        raise ValueError(f"unknown test type {cfg.test_type}")
    yc, yt = _arr(control.values), _arr(treatment.values)
    notes: list[str] = []

    # ---------------------------------------------------------------- ratio
    if kind == "RATIO":
        if control.denominators is None or treatment.denominators is None:
            raise ValueError("ratio metrics need denominators")
        rc = RatioSummary.of(yc, control.denominators)
        rt = RatioSummary.of(yt, treatment.denominators)
        if cfg.cuped:
            notes.append("CUPED is not applied to ratio metrics")
        state_out = None
        if cfg.test_type == "sequential":
            state = SequentialState.from_dict(seq_state) or SequentialState(
                tau2=default_tau2(rc.ratio, math.sqrt(rc.var_ratio * max(rc.n, 1)), cfg.mde_rel))
            res, st = sequential_result("msprt_delta_ratio", rc.n, rt.n, rc.ratio, rt.ratio,
                                        rc.var_ratio, rt.var_ratio, cfg.alpha, state)
            state_out = st.to_dict()
        else:
            res = ratio_ztest(rc, rt, cfg.alpha)
        bay = None
        if cfg.bayes and rc.n > 1 and rt.n > 1:
            bay = bayes_mod.normal_means(Summary(rc.n, rc.ratio, rc.var_ratio * rc.n),
                                         Summary(rt.n, rt.ratio, rt.var_ratio * rt.n),
                                         higher_is_better=cfg.higher_is_better).to_dict()
        return MetricAnalysis(res, res.method, rc.var_ratio * rc.n, rt.var_ratio * rt.n,
                              seq_state=state_out, bayes=bay, notes=notes)

    # ------------------------------------------------------- CUPED (optional)
    var_raw = var_adj = theta = reduction = None
    method_suffix = ""
    if cfg.cuped and control.pre is not None and treatment.pre is not None:
        cr = cuped_adjust(yc, control.pre, yt, treatment.pre)
        ac, at = cr.control, cr.treatment
        var_raw, var_adj, theta = cr.var_raw, cr.var_adjusted, cr.theta
        reduction = cr.variance_reduction
        method_suffix = "+cuped"
    else:
        if cfg.cuped:
            notes.append("CUPED requested but no pre-period data was available")
        ac, at = yc, yt

    sc, st_ = Summary.of(ac), Summary.of(at)
    raw_c = Summary.of(yc)
    state_out = None
    use_z = kind == "CONVERSION" and not method_suffix

    if cfg.test_type == "sequential":
        if use_z:
            pc, pt = sc.mean, st_.mean
            vmc = pc * (1 - pc) / sc.n if sc.n else math.inf
            vmt = pt * (1 - pt) / st_.n if st_.n else math.inf
        else:
            vmc, vmt = sc.var_of_mean, st_.var_of_mean
        sd_pooled = math.sqrt(max(0.5 * (sc.var + st_.var), 0.0))
        state = SequentialState.from_dict(seq_state) or SequentialState(
            tau2=default_tau2(raw_c.mean, sd_pooled, cfg.mde_rel))
        res, st = sequential_result("msprt" + method_suffix, sc.n, st_.n, sc.mean, st_.mean,
                                    vmc, vmt, cfg.alpha, state)
        state_out = st.to_dict()
    elif use_z:
        res = proportions_ztest(int(round(yc.sum())), yc.size, int(round(yt.sum())), yt.size,
                                cfg.alpha)
    else:
        res = welch_ttest(sc, st_, cfg.alpha)
        if method_suffix:
            res = TestResult(**{**res.__dict__, "method": res.method + method_suffix})

    bay = None
    if cfg.bayes and sc.n > 1 and st_.n > 1:
        if kind == "CONVERSION":
            bay = bayes_mod.beta_binomial(int(round(yc.sum())), yc.size, int(round(yt.sum())),
                                          yt.size, draws=cfg.bayes_draws, seed=cfg.seed,
                                          higher_is_better=cfg.higher_is_better).to_dict()
        else:
            bay = bayes_mod.normal_means(sc, st_, higher_is_better=cfg.higher_is_better).to_dict()

    return MetricAnalysis(res, res.method, sc.var, st_.var, variance_reduction=reduction,
                          var_raw=var_raw, var_adjusted=var_adj, theta=theta,
                          seq_state=state_out, bayes=bay, notes=notes)
