"""Statistics engine: sequential testing, CUPED, SRM, Bayes, bandit, engine facade."""
import math

import numpy as np
import pytest

from stats import bandit
from stats.bayes import beta_binomial, normal_means
from stats.cuped import cuped
from stats.engine import AnalysisConfig, ArmData, analyze
from stats.sequential import SequentialState, cs_half_width, log_lambda, msprt
from stats.srm import srm_breakdown, srm_check
from stats.ttest import Summary


def test_msprt_equals_design_doc_formula_for_equal_arms():
    sigma2, tau2, n, d = 4.0, 0.3, 500, 0.21
    doc = (math.sqrt(2 * sigma2 / (2 * sigma2 + n * tau2))
           * math.exp(n * n * tau2 * d * d / (4 * sigma2 * (2 * sigma2 + n * tau2))))
    assert math.exp(log_lambda(d, 2 * sigma2 / n, tau2)) == pytest.approx(doc, rel=1e-12)


def test_always_valid_pvalue_never_increases_and_cs_shrinks():
    rng = np.random.default_rng(1)
    state = SequentialState(tau2=0.01)
    last_p, last_w = 1.0, math.inf
    n = 0
    total_c = total_t = 0.0
    for _ in range(30):
        n += 200
        total_c += rng.normal(0, 1, 200).sum()
        total_t += rng.normal(0.05, 1, 200).sum()
        state = msprt(total_t / n - total_c / n, 2 / n, 0.05, state)
        assert state.p_value <= last_p + 1e-15
        width = state.ci_high - state.ci_low
        assert width <= last_w + 1e-12
        last_p, last_w = state.p_value, width
    assert state.looks == 30


def test_confidence_sequence_matches_lambda_threshold():
    v, tau2, alpha = 0.002, 0.01, 0.05
    hw = cs_half_width(v, tau2, alpha)
    assert log_lambda(hw, v, tau2) == pytest.approx(math.log(1 / alpha), rel=1e-9)


def test_cuped_reduction_matches_theory():
    rng = np.random.default_rng(2)
    n = 50_000
    for rho in (0.0, 0.5, 0.8):
        xc, xt = rng.normal(size=n), rng.normal(size=n)
        yc = rho * xc + math.sqrt(1 - rho ** 2) * rng.normal(size=n)
        yt = rho * xt + math.sqrt(1 - rho ** 2) * rng.normal(size=n)
        assert cuped(yc, xc, yt, xt).variance_reduction == pytest.approx(rho ** 2, abs=0.02)


def test_cuped_missing_pre_data_uses_mean_and_keeps_effect():
    rng = np.random.default_rng(3)
    n = 20_000
    xc, xt = rng.normal(5, 1, n), rng.normal(5, 1, n)
    yc = xc + rng.normal(0, 1, n)
    yt = xt + 0.1 + rng.normal(0, 1, n)
    xc[:2000] = np.nan
    r = cuped(yc, xc, yt, xt)
    assert r.treatment.mean() - r.control.mean() == pytest.approx(0.1, abs=0.03)
    assert np.isfinite(r.control).all()
    assert r.variance_reduction > 0.3


def test_srm_detects_mismatch_and_passes_healthy():
    assert srm_check({"control": 50_000, "treatment": 50_000}, {"control": 5000, "treatment": 5000}).ok
    bad = srm_check({"control": 52_000, "treatment": 48_000}, {"control": 5000, "treatment": 5000})
    assert not bad.ok and bad.p_value < 1e-30
    three = srm_check({"a": 3300, "b": 3400, "c": 3300}, {"a": 3334, "b": 3333, "c": 3333})
    assert three.df == 2 and three.ok
    assert srm_check({"c": 10, "t": 5}, {"c": 10_000, "t": 0}).p_value == 0.0


def test_srm_breakdown_points_at_the_broken_sdk_version():
    alloc = {"control": 5000, "treatment": 5000}
    segs = {("sdk_version", "2.4.0"): {"control": 30_000, "treatment": 30_050},
            ("sdk_version", "2.3.1"): {"control": 20_000, "treatment": 19_000},
            ("platform", "web"): {"control": 25_000, "treatment": 24_600}}
    top = srm_breakdown(segs, alloc)[0]
    assert (top.dimension, top.value) == ("sdk_version", "2.3.1")


def test_bayes_models_agree_with_intuition():
    b = beta_binomial(1000, 10_000, 1150, 10_000, seed=1)
    assert b.prob_treatment_better > 0.99 and b.decision() == "ship_treatment"
    assert b.ci_low > 0
    n = normal_means(Summary(5000, 10.0, 9.0), Summary(5000, 10.0, 9.0))
    assert n.prob_treatment_better == pytest.approx(0.5, abs=1e-9)
    worse = normal_means(Summary(5000, 100, 400), Summary(5000, 110, 400), higher_is_better=False)
    assert worse.prob_treatment_better < 0.01


def test_bandit_floor_and_basis_points():
    w = bandit.apply_floor([0.97, 0.03, 0.0], 0.05)
    assert w.min() >= 0.05 - 1e-12 and w.sum() == pytest.approx(1.0)
    bp = bandit.to_basis_points(w)
    assert sum(bp) == 10_000 and min(bp) >= 500
    alloc = bandit.thompson_allocation([50, 55, 80], [1000, 1000, 1000],
                                       rng=np.random.default_rng(0))
    assert alloc.argmax() == 2


def test_bandit_beats_fixed_split():
    fixed = bandit.simulate([0.05, 0.055, 0.065], 100_000, "fixed", seed=1)
    ts = bandit.simulate([0.05, 0.055, 0.065], 100_000, "thompson", seed=1)
    assert ts.conversions > fixed.conversions
    assert ts.expected_regret < 0.5 * fixed.expected_regret
    assert ts.best_arm_share[-1][1] > 0.7


@pytest.mark.parametrize("kind", ["CONVERSION", "SUM", "MEAN", "COUNT"])
@pytest.mark.parametrize("test_type", ["fixed", "sequential"])
def test_engine_detects_real_effect(kind, test_type):
    rng = np.random.default_rng(5)
    n = 40_000
    if kind == "CONVERSION":
        c = (rng.random(n) < 0.10).astype(float)
        t = (rng.random(n) < 0.12).astype(float)
    else:
        c = rng.gamma(2, 5, n)
        t = rng.gamma(2, 5.5, n)
    pre_c, pre_t = c + rng.normal(0, 1, n), t + rng.normal(0, 1, n)
    res = analyze(AnalysisConfig(kind, test_type=test_type, cuped=True, seed=1),
                  ArmData("control", c, pre_c), ArmData("treatment", t, pre_t))
    assert res.test.significant and res.test.effect > 0
    assert res.variance_reduction is not None and res.variance_reduction > 0
    assert res.bayes["prob_treatment_better"] > 0.95
    if test_type == "sequential":
        assert SequentialState.from_dict(res.seq_state).looks == 1


def test_engine_ratio_metric():
    rng = np.random.default_rng(6)
    s_c, s_t = rng.poisson(3, 20_000) + 1, rng.poisson(3, 20_000) + 1
    r_c, r_t = rng.gamma(2, 2, 20_000) * s_c, rng.gamma(2, 2.4, 20_000) * s_t
    res = analyze(AnalysisConfig("RATIO"), ArmData("c", r_c, denominators=s_c),
                  ArmData("t", r_t, denominators=s_t))
    assert res.method == "delta_ratio_z" and res.test.significant
    assert res.test.rel_effect == pytest.approx(0.2, abs=0.03)
