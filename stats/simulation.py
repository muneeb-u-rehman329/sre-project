"""Simulations that prove the engine is honest (design doc 6.5, 8.1, 8.2, 8.3).

Every function runs the *same* test code as production (stats.engine,
stats.ttest, stats.sequential, ...); only the data is synthetic.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from typing import Sequence

import numpy as np

from . import bandit as bandit_mod
from .bayes import beta_binomial, normal_means
from .cuped import cuped
from .distributions import norm_ppf
from .power import power_two_sample, sample_size_proportion
from .sequential import SequentialState, default_tau2, sequential_result
from .srm import srm_check
from .ttest import Summary, proportions_ztest, welch_ttest

DISTRIBUTIONS = ("normal", "revenue", "conversion")


def draw(dist: str, rng: np.random.Generator, size: int, lift: float = 0.0) -> np.ndarray:
    """Per-user metric values. ``lift`` is a relative effect applied to the mean."""
    if dist == "normal":
        return rng.normal(10.0 * (1 + lift), 3.0, size)
    if dist == "revenue":  # heavily skewed: 8% buy, log-normal basket
        buys = rng.random(size) < 0.08 * (1 + lift)
        return buys * rng.lognormal(3.0, 1.0, size)
    if dist == "conversion":
        return (rng.random(size) < 0.05 * (1 + lift)).astype(float)
    raise ValueError(f"unknown distribution {dist}")


def binomial_range(n: int, p: float, level: float = 0.95) -> tuple[int, int]:
    """Central ``level`` range of Binomial(n, p) computed from the exact pmf."""
    lo_target, hi_target = (1 - level) / 2, 1 - (1 - level) / 2
    cdf = 0.0
    lo = hi = None
    for k in range(n + 1):
        log_pmf = (math.lgamma(n + 1) - math.lgamma(k + 1) - math.lgamma(n - k + 1)
                   + (k * math.log(p) if k else 0.0) + ((n - k) * math.log1p(-p) if n - k else 0.0))
        cdf += math.exp(log_pmf)
        if lo is None and cdf >= lo_target:
            lo = k
        if hi is None and cdf >= hi_target:
            hi = k
            break
    return int(lo or 0), int(hi if hi is not None else n)


def histogram(pvalues: Sequence[float], bins: int = 20) -> list[dict]:
    counts, edges = np.histogram(np.asarray(pvalues), bins=bins, range=(0.0, 1.0))
    return [{"from": float(edges[i]), "to": float(edges[i + 1]), "count": int(counts[i])}
            for i in range(bins)]


def qq_points(pvalues: Sequence[float], points: int = 50) -> list[dict]:
    """Observed p-value quantiles against the uniform distribution."""
    p = np.sort(np.asarray(pvalues))
    qs = (np.arange(1, points + 1) - 0.5) / points
    return [{"expected": float(q), "observed": float(np.quantile(p, q))} for q in qs]


def _fixed_test(dist: str, c: np.ndarray, t: np.ndarray, alpha: float) -> float:
    if dist == "conversion":
        return proportions_ztest(int(c.sum()), c.size, int(t.sum()), t.size, alpha).p_value
    return welch_ttest(Summary.of(c), Summary.of(t), alpha).p_value


@dataclass
class AAResult:
    name: str
    runs: int
    alpha: float
    false_positives: int
    rate: float
    expected_range: tuple[int, int]
    within_expected: bool
    pvalues: list[float] = field(default_factory=list, repr=False)

    def to_dict(self, with_plots: bool = True) -> dict:
        d = asdict(self)
        d.pop("pvalues")
        if with_plots and self.pvalues:
            d["histogram"] = histogram(self.pvalues)
            d["qq"] = qq_points(self.pvalues)
        return d


def aa_fixed(runs: int = 1000, n_per_arm: int = 2000, dist: str = "normal",
             alpha: float = 0.05, seed: int = 1) -> AAResult:
    """One look per experiment at the planned sample size."""
    rng = np.random.default_rng(seed)
    pvals = [_fixed_test(dist, draw(dist, rng, n_per_arm), draw(dist, rng, n_per_arm), alpha)
             for _ in range(runs)]
    fp = int(sum(p < alpha for p in pvals))
    rng_lo, rng_hi = binomial_range(runs, alpha)
    return AAResult(f"fixed_{dist}", runs, alpha, fp, fp / runs, (rng_lo, rng_hi),
                    rng_lo <= fp <= rng_hi, [float(p) for p in pvals])


def _arm_daily_sums(dist: str, rng: np.random.Generator, per_day: int, days: int) -> np.ndarray:
    """(days, 3) array of cumulative n, sum, sum of squares."""
    out = np.zeros((days, 3))
    n = s = ss = 0.0
    for d in range(days):
        x = draw(dist, rng, per_day)
        n += x.size
        s += float(x.sum())
        ss += float((x * x).sum())
        out[d] = (n, s, ss)
    return out


def aa_peeking(runs: int = 1000, per_day: int = 500, days: int = 20, dist: str = "normal",
               method: str = "naive", alpha: float = 0.05, mde_rel: float = 0.05,
               prob_threshold: float = 0.95, seed: int = 2) -> AAResult:
    """Look every day; the experiment is a false positive if *any* look is significant.

    method: ``naive`` (fixed-horizon test read daily), ``sequential`` (mSPRT)
    or ``bayes`` (stop when P(treatment better) > prob_threshold).
    """
    rng = np.random.default_rng(seed)
    hits = 0
    final_p: list[float] = []
    for _ in range(runs):
        c = _arm_daily_sums(dist, rng, per_day, days)
        t = _arm_daily_sums(dist, rng, per_day, days)
        state = None
        flagged = False
        p_last = 1.0
        for d in range(days):
            sc = Summary.from_sums(int(c[d, 0]), c[d, 1], c[d, 2])
            st = Summary.from_sums(int(t[d, 0]), t[d, 1], t[d, 2])
            if method == "naive":
                if dist == "conversion":
                    p = proportions_ztest(int(c[d, 1]), sc.n, int(t[d, 1]), st.n, alpha).p_value
                else:
                    p = welch_ttest(sc, st, alpha).p_value
                hit = p < alpha
            elif method == "sequential":
                if state is None:
                    sd = math.sqrt(max(0.5 * (sc.var + st.var), 1e-12))
                    state = SequentialState(tau2=default_tau2(sc.mean, sd, mde_rel))
                if dist == "conversion":
                    vmc = sc.mean * (1 - sc.mean) / sc.n
                    vmt = st.mean * (1 - st.mean) / st.n
                else:
                    vmc, vmt = sc.var_of_mean, st.var_of_mean
                res, state = sequential_result("msprt", sc.n, st.n, sc.mean, st.mean, vmc, vmt,
                                               alpha, state)
                p = res.p_value
                hit = p < alpha
            elif method == "bayes":
                if dist == "conversion":
                    b = beta_binomial(int(c[d, 1]), sc.n, int(t[d, 1]), st.n, draws=4000,
                                      seed=int(rng.integers(1 << 31)))
                else:
                    b = normal_means(sc, st)
                p = 1.0 - b.prob_treatment_better
                hit = b.prob_treatment_better > prob_threshold
            else:
                raise ValueError(method)
            p_last = p
            if hit:
                flagged = True
                break
        hits += flagged
        final_p.append(p_last)
    rng_lo, rng_hi = binomial_range(runs, alpha)
    return AAResult(f"peeking_{method}_{dist}", runs, alpha, hits, hits / runs, (rng_lo, rng_hi),
                    hits <= rng_hi, final_p)


@dataclass
class PowerResult:
    runs: int
    baseline: float
    lift: float
    n_per_arm: int
    expected_power: float
    detected: int
    rate: float
    expected_range: tuple[int, int]


def power_check(runs: int = 500, baseline: float = 0.10, lift: float = 0.05,
                alpha: float = 0.05, target_power: float = 0.8, seed: int = 3) -> PowerResult:
    """Inject a real relative lift and check the detection rate matches theory."""
    rng = np.random.default_rng(seed)
    n = sample_size_proportion(baseline, lift, alpha, target_power)
    pt = baseline * (1 + lift)
    var = 0.5 * (baseline * (1 - baseline) + pt * (1 - pt))
    expected = power_two_sample(n, var, pt - baseline, alpha)
    detected = 0
    for _ in range(runs):
        sc = int(rng.binomial(n, baseline))
        st = int(rng.binomial(n, pt))
        r = proportions_ztest(sc, n, st, n, alpha)
        detected += r.p_value < alpha and r.effect > 0
    return PowerResult(runs, baseline, lift, n, expected, detected, detected / runs,
                       binomial_range(runs, expected))


@dataclass
class CupedRow:
    rho: float
    theory_reduction: float
    measured_reduction: float
    measured_sd: float
    sample_size_saving: float


def cuped_sweep(rhos: Sequence[float] = (0.0, 0.3, 0.5, 0.8), n_per_arm: int = 5000,
                runs: int = 200, seed: int = 4) -> list[CupedRow]:
    """Measured variance reduction against the theoretical 1 - (1 - rho^2) = rho^2."""
    rng = np.random.default_rng(seed)
    rows = []
    for rho in rhos:
        reductions = []
        for _ in range(runs):
            xc, xt = rng.normal(size=n_per_arm), rng.normal(size=n_per_arm)
            yc = rho * xc + math.sqrt(1 - rho * rho) * rng.normal(size=n_per_arm)
            yt = rho * xt + math.sqrt(1 - rho * rho) * rng.normal(size=n_per_arm)
            reductions.append(cuped(yc, xc, yt, xt).variance_reduction)
        m = float(np.mean(reductions))
        rows.append(CupedRow(rho, rho * rho, m, float(np.std(reductions)), m))
    return rows


def cuped_aa(runs: int = 1000, n_per_arm: int = 2000, rho: float = 0.5, alpha: float = 0.05,
             seed: int = 5) -> AAResult:
    """CUPED must not change the A/A false-positive rate."""
    rng = np.random.default_rng(seed)
    pvals = []
    for _ in range(runs):
        xc, xt = rng.normal(size=n_per_arm), rng.normal(size=n_per_arm)
        yc = rho * xc + math.sqrt(1 - rho * rho) * rng.normal(size=n_per_arm)
        yt = rho * xt + math.sqrt(1 - rho * rho) * rng.normal(size=n_per_arm)
        cr = cuped(yc, xc, yt, xt)
        pvals.append(welch_ttest(Summary.of(cr.control), Summary.of(cr.treatment), alpha).p_value)
    fp = int(sum(p < alpha for p in pvals))
    lo, hi = binomial_range(runs, alpha)
    return AAResult("fixed_cuped_normal", runs, alpha, fp, fp / runs, (lo, hi), lo <= fp <= hi,
                    pvals)


@dataclass
class AgreementResult:
    experiments: int
    agreement_rate: float
    both_ship: int
    both_hold: int
    only_frequentist: int
    only_bayesian: int


def bayes_vs_frequentist(experiments: int = 1000, n_per_arm: int = 5000, baseline: float = 0.10,
                         effect_sd_rel: float = 0.04, alpha: float = 0.05,
                         prob_threshold: float = 0.95, seed: int = 6) -> AgreementResult:
    """How often do 'p < alpha with a positive effect' and 'P(win) > 95%' agree?"""
    rng = np.random.default_rng(seed)
    both_ship = both_hold = only_f = only_b = 0
    for _ in range(experiments):
        lift = rng.normal(0.0, effect_sd_rel)
        pt = min(max(baseline * (1 + lift), 1e-4), 1 - 1e-4)
        sc = int(rng.binomial(n_per_arm, baseline))
        st = int(rng.binomial(n_per_arm, pt))
        f = proportions_ztest(sc, n_per_arm, st, n_per_arm, alpha)
        f_ship = f.p_value < alpha and f.effect > 0
        b = beta_binomial(sc, n_per_arm, st, n_per_arm, draws=20_000,
                          seed=int(rng.integers(1 << 31)))
        b_ship = b.prob_treatment_better > prob_threshold
        if f_ship and b_ship:
            both_ship += 1
        elif not f_ship and not b_ship:
            both_hold += 1
        elif f_ship:
            only_f += 1
        else:
            only_b += 1
    return AgreementResult(experiments, (both_ship + both_hold) / experiments, both_ship,
                           both_hold, only_f, only_b)


def bandit_comparison(rates: Sequence[float] = (0.05, 0.055, 0.065), users: int = 100_000,
                      update_every: int = 1000, floor: float = 0.05, seed: int = 7) -> dict:
    fixed = bandit_mod.simulate(rates, users, "fixed", update_every, floor, seed=seed)
    ts = bandit_mod.simulate(rates, users, "thompson", update_every, floor, seed=seed)
    return {"fixed": asdict(fixed), "thompson": asdict(ts),
            "extra_conversions": ts.conversions - fixed.conversions}


def srm_false_alarms(runs: int = 10_000, users: int = 20_000, seed: int = 8) -> dict:
    """Healthy 50/50 experiments: SRM should fire on about 0.1% of them."""
    rng = np.random.default_rng(seed)
    alerts = 0
    for _ in range(runs):
        a = int(rng.binomial(users, 0.5))
        alerts += not srm_check({"control": a, "treatment": users - a},
                                {"control": 5000, "treatment": 5000}).ok
    return {"runs": runs, "alerts": alerts, "rate": alerts / runs,
            "expected_range": binomial_range(runs, 0.001)}


def z_for(alpha: float) -> float:
    return norm_ppf(1 - alpha / 2)
