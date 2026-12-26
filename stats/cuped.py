"""CUPED: variance reduction with pre-experiment data.

    Y*_i = Y_i - theta (X_i - mean(X)),   theta = Cov(X, Y) / Var(X)

X is the same metric measured in the pre-period. theta is estimated on the
pooled data of both arms; because X is measured before assignment it is
independent of the treatment, so the adjusted difference in means stays
unbiased. Users without pre-period data get X = mean(X) (design doc 6.3),
which makes their adjustment zero.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass
class CupedResult:
    theta: float
    x_mean: float
    control: np.ndarray
    treatment: np.ndarray
    var_raw: float        # variance of the raw difference-in-means estimator
    var_adjusted: float   # variance of the adjusted difference-in-means estimator
    correlation: float

    @property
    def variance_reduction(self) -> float:
        if self.var_raw <= 0:
            return 0.0
        return 1.0 - self.var_adjusted / self.var_raw


def _fill_missing(x: np.ndarray, fill: float) -> np.ndarray:
    out = np.array(x, dtype=float, copy=True)
    out[np.isnan(out)] = fill
    return out


def _estimator_var(c: np.ndarray, t: np.ndarray) -> float:
    if c.size < 2 or t.size < 2:
        return float("nan")
    return float(c.var(ddof=1) / c.size + t.var(ddof=1) / t.size)


def cuped(y_c, x_c, y_t, x_t) -> CupedResult:
    """Adjust both arms. ``x_*`` may contain NaN for users with no pre-period data."""
    y_c = np.asarray(y_c, dtype=float)
    y_t = np.asarray(y_t, dtype=float)
    x_c = np.asarray(x_c, dtype=float)
    x_t = np.asarray(x_t, dtype=float)
    x_all_raw = np.concatenate([x_c, x_t])
    present = ~np.isnan(x_all_raw)
    x_mean = float(x_all_raw[present].mean()) if present.any() else 0.0
    xc = _fill_missing(x_c, x_mean)
    xt = _fill_missing(x_t, x_mean)
    x_all = np.concatenate([xc, xt])
    y_all = np.concatenate([y_c, y_t])
    var_x = float(x_all.var(ddof=1)) if x_all.size > 1 else 0.0
    if var_x > 0:
        cov = float(np.cov(x_all, y_all, ddof=1)[0, 1])
        theta = cov / var_x
        var_y = float(y_all.var(ddof=1))
        corr = cov / np.sqrt(var_x * var_y) if var_y > 0 else 0.0
    else:
        theta, corr = 0.0, 0.0
    adj_c = y_c - theta * (xc - x_mean)
    adj_t = y_t - theta * (xt - x_mean)
    return CupedResult(theta=theta, x_mean=x_mean, control=adj_c, treatment=adj_t,
                       var_raw=_estimator_var(y_c, y_t), var_adjusted=_estimator_var(adj_c, adj_t),
                       correlation=float(corr))
