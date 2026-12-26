"""Fixed-horizon tests: Welch's t-test, two-proportion z-test, delta-method ratio test.

All tests compare a treatment arm with a control arm and return a
:class:`TestResult` with the absolute effect, its confidence interval, the
relative effect (treatment / control - 1) with a delta-method interval, the
test statistic and a two-sided p-value.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass

import numpy as np

from .distributions import norm_ppf, norm_sf, t_ppf, t_two_sided_p


@dataclass(frozen=True)
class Summary:
    """Sufficient statistics of one arm: size, mean and unbiased variance."""

    n: int
    mean: float
    var: float

    @classmethod
    def of(cls, values) -> "Summary":
        arr = np.asarray(values, dtype=float)
        n = int(arr.size)
        if n == 0:
            return cls(0, 0.0, 0.0)
        mean = float(arr.mean())
        var = float(arr.var(ddof=1)) if n > 1 else 0.0
        return cls(n, mean, var)

    @classmethod
    def from_sums(cls, n: int, total: float, total_sq: float) -> "Summary":
        """Build from running sums (used by fast simulations)."""
        if n == 0:
            return cls(0, 0.0, 0.0)
        mean = total / n
        var = max(0.0, (total_sq - n * mean * mean) / (n - 1)) if n > 1 else 0.0
        return cls(int(n), float(mean), float(var))

    @property
    def var_of_mean(self) -> float:
        return self.var / self.n if self.n else math.inf


@dataclass(frozen=True)
class RatioSummary:
    """Per-user numerator/denominator pairs reduced for a ratio metric.

    ``var_ratio`` is the delta-method variance of the ratio *estimator*
    (already divided by n), so it plays the role of ``var / n``.
    """

    n: int
    num_mean: float
    den_mean: float
    ratio: float
    var_ratio: float

    @classmethod
    def of(cls, numerators, denominators) -> "RatioSummary":
        y = np.asarray(numerators, dtype=float)
        x = np.asarray(denominators, dtype=float)
        n = int(y.size)
        if n < 2 or x.mean() == 0:
            return cls(n, float(y.mean()) if n else 0.0, float(x.mean()) if n else 0.0,
                       0.0, math.inf)
        my, mx = float(y.mean()), float(x.mean())
        vy, vx = float(y.var(ddof=1)), float(x.var(ddof=1))
        cxy = float(np.cov(y, x, ddof=1)[0, 1])
        r = my / mx
        var_r = (vy - 2.0 * r * cxy + r * r * vx) / (n * mx * mx)
        return cls(n, my, mx, r, max(var_r, 0.0))


@dataclass(frozen=True)
class TestResult:
    method: str
    n_control: int
    n_treatment: int
    control_mean: float
    treatment_mean: float
    effect: float
    se: float
    ci_low: float
    ci_high: float
    rel_effect: float | None
    rel_ci_low: float | None
    rel_ci_high: float | None
    statistic: float
    df: float | None
    p_value: float
    alpha: float

    @property
    def significant(self) -> bool:
        return self.p_value < self.alpha

    def to_dict(self) -> dict:
        d = asdict(self)
        d["significant"] = self.significant
        return d


def relative_interval(mean_c: float, var_mean_c: float, mean_t: float, var_mean_t: float,
                      crit: float) -> tuple[float | None, float | None, float | None]:
    """Relative effect (mean_t / mean_c - 1) with a delta-method interval."""
    if mean_c == 0 or not math.isfinite(var_mean_c) or not math.isfinite(var_mean_t):
        return None, None, None
    rel = mean_t / mean_c - 1.0
    var_rel = var_mean_t / mean_c ** 2 + mean_t ** 2 * var_mean_c / mean_c ** 4
    se = math.sqrt(max(var_rel, 0.0))
    return rel, rel - crit * se, rel + crit * se


def _insufficient(method: str, nc: int, nt: int, mc: float, mt: float, alpha: float) -> TestResult:
    return TestResult(method, nc, nt, mc, mt, mt - mc, math.nan, -math.inf, math.inf,
                      None, None, None, 0.0, None, 1.0, alpha)


def welch_ttest(control: Summary, treatment: Summary, alpha: float = 0.05) -> TestResult:
    """Two-sided Welch t-test for a difference in means (unequal variances)."""
    method = "welch_t"
    if control.n < 2 or treatment.n < 2:
        return _insufficient(method, control.n, treatment.n, control.mean, treatment.mean, alpha)
    vc = control.var / control.n
    vt = treatment.var / treatment.n
    se2 = vc + vt
    effect = treatment.mean - control.mean
    if se2 <= 0.0:
        p = 1.0 if effect == 0 else 0.0
        return TestResult(method, control.n, treatment.n, control.mean, treatment.mean, effect,
                          0.0, effect, effect, *relative_interval(control.mean, 0.0, treatment.mean, 0.0, 0.0),
                          math.inf if effect else 0.0, None, p, alpha)
    se = math.sqrt(se2)
    t = effect / se
    df = se2 * se2 / (vt * vt / (treatment.n - 1) + vc * vc / (control.n - 1))
    p = t_two_sided_p(t, df)
    crit = t_ppf(1.0 - alpha / 2.0, df)
    rel, rlo, rhi = relative_interval(control.mean, vc, treatment.mean, vt, crit)
    return TestResult(method, control.n, treatment.n, control.mean, treatment.mean, effect, se,
                      effect - crit * se, effect + crit * se, rel, rlo, rhi, t, df, p, alpha)


def proportions_ztest(successes_c: int, n_c: int, successes_t: int, n_t: int,
                      alpha: float = 0.05) -> TestResult:
    """Two-proportion z-test. Pooled variance for the test, unpooled for the interval."""
    method = "two_proportion_z"
    if n_c == 0 or n_t == 0:
        return _insufficient(method, n_c, n_t, 0.0, 0.0, alpha)
    pc = successes_c / n_c
    pt = successes_t / n_t
    effect = pt - pc
    pooled = (successes_c + successes_t) / (n_c + n_t)
    se_pooled = math.sqrt(pooled * (1.0 - pooled) * (1.0 / n_c + 1.0 / n_t))
    if se_pooled == 0.0:
        z, p = 0.0, 1.0
    else:
        z = effect / se_pooled
        p = min(1.0, 2.0 * norm_sf(abs(z)))
    vc = pc * (1.0 - pc) / n_c
    vt = pt * (1.0 - pt) / n_t
    se = math.sqrt(vc + vt)
    crit = norm_ppf(1.0 - alpha / 2.0)
    rel, rlo, rhi = relative_interval(pc, vc, pt, vt, crit)
    return TestResult(method, n_c, n_t, pc, pt, effect, se, effect - crit * se,
                      effect + crit * se, rel, rlo, rhi, z, None, p, alpha)


def ratio_ztest(control: RatioSummary, treatment: RatioSummary, alpha: float = 0.05) -> TestResult:
    """z-test for a ratio metric (e.g. revenue per session) using delta-method variances."""
    method = "delta_ratio_z"
    if control.n < 2 or treatment.n < 2 or not math.isfinite(control.var_ratio + treatment.var_ratio):
        return _insufficient(method, control.n, treatment.n, control.ratio, treatment.ratio, alpha)
    effect = treatment.ratio - control.ratio
    se2 = control.var_ratio + treatment.var_ratio
    se = math.sqrt(se2)
    crit = norm_ppf(1.0 - alpha / 2.0)
    if se == 0.0:
        z, p = 0.0, (1.0 if effect == 0 else 0.0)
    else:
        z = effect / se
        p = min(1.0, 2.0 * norm_sf(abs(z)))
    rel, rlo, rhi = relative_interval(control.ratio, control.var_ratio, treatment.ratio,
                                      treatment.var_ratio, crit)
    return TestResult(method, control.n, treatment.n, control.ratio, treatment.ratio, effect, se,
                      effect - crit * se, effect + crit * se, rel, rlo, rhi, z, None, p, alpha)
