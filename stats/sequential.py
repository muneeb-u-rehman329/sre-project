"""Mixture sequential probability ratio test (mSPRT) with always-valid p-values.

For a difference-in-means estimate ``delta_hat`` whose variance is ``V`` and a
normal mixing distribution N(0, tau^2) over the true effect, the mixture
likelihood ratio against "no effect" is

    Lambda = sqrt(V / (V + tau^2)) * exp( tau^2 * delta_hat^2 / (2 V (V + tau^2)) )

With n users per arm and a common variance sigma^2 we have V = 2 sigma^2 / n,
and this reduces exactly to the formula in the design document (section 6.2):

    Lambda_n = sqrt(2s^2 / (2s^2 + n t^2)) * exp( n^2 t^2 d^2 / (4 s^2 (2 s^2 + n t^2)) )

We use the general V = s_T^2/n_T + s_C^2/n_C so unequal arm sizes are handled.

The always-valid p-value is p_n = min(1, 1 / max_{k<=n} Lambda_k). It can only
fall as data arrives, and P(ever p_n < alpha | no effect) <= alpha (Ville's
inequality). Inverting Lambda >= 1/alpha around a candidate effect gives a
confidence sequence; we report the running intersection of those intervals.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from .ttest import TestResult, relative_interval


@dataclass
class SequentialState:
    """What must be remembered between looks (stored with each result row)."""

    tau2: float
    looks: int = 0
    p_value: float = 1.0
    ci_low: float = -math.inf
    ci_high: float = math.inf
    max_log_lambda: float = -math.inf

    def to_dict(self) -> dict:
        def enc(x: float):
            return None if math.isinf(x) else x
        return {"tau2": self.tau2, "looks": self.looks, "p_value": self.p_value,
                "ci_low": enc(self.ci_low), "ci_high": enc(self.ci_high),
                "max_log_lambda": enc(self.max_log_lambda)}

    @classmethod
    def from_dict(cls, d: dict | None) -> "SequentialState | None":
        if not d:
            return None
        return cls(tau2=float(d["tau2"]), looks=int(d.get("looks", 0)),
                   p_value=float(d.get("p_value", 1.0)),
                   ci_low=-math.inf if d.get("ci_low") is None else float(d["ci_low"]),
                   ci_high=math.inf if d.get("ci_high") is None else float(d["ci_high"]),
                   max_log_lambda=-math.inf if d.get("max_log_lambda") is None
                   else float(d["max_log_lambda"]))


def tau2_from_mde(mde_abs: float) -> float:
    """Mixing variance from the planned minimum detectable effect (absolute units).

    Setting tau = MDE concentrates the test's power around effects of the
    size the team said it cares about (see docs/adr/0003-msprt-tau.md).
    """
    if mde_abs <= 0:
        raise ValueError("MDE must be positive")
    return mde_abs * mde_abs


def log_lambda(delta_hat: float, var: float, tau2: float) -> float:
    """log of the mixture likelihood ratio for one look."""
    if var <= 0 or not math.isfinite(var):
        return -math.inf if var > 0 or delta_hat == 0 else math.inf
    s = var + tau2
    return 0.5 * math.log(var / s) + tau2 * delta_hat * delta_hat / (2.0 * var * s)


def cs_half_width(var: float, tau2: float, alpha: float) -> float:
    """Half-width of the (1 - alpha) confidence sequence at one look."""
    if not math.isfinite(var):
        return math.inf
    if var <= 0:
        return 0.0
    s = var + tau2
    return math.sqrt(var * s / tau2 * (math.log(s / var) - 2.0 * math.log(alpha)))


def msprt(delta_hat: float, var: float, alpha: float, state: SequentialState) -> SequentialState:
    """Advance the sequential state by one look and return the new state."""
    ll = log_lambda(delta_hat, var, state.tau2)
    max_ll = max(state.max_log_lambda, ll)
    p = min(state.p_value, 1.0, math.exp(-max_ll) if max_ll > -700 else 1.0)
    hw = cs_half_width(var, state.tau2, alpha)
    lo = max(state.ci_low, delta_hat - hw)
    hi = min(state.ci_high, delta_hat + hw)
    if lo > hi:  # can only happen through variance-estimation noise; collapse to the estimate
        lo = hi = delta_hat
    return SequentialState(tau2=state.tau2, looks=state.looks + 1, p_value=p,
                           ci_low=lo, ci_high=hi, max_log_lambda=max_ll)


def sequential_result(method: str, n_c: int, n_t: int, mean_c: float, mean_t: float,
                      var_mean_c: float, var_mean_t: float, alpha: float,
                      state: SequentialState) -> tuple[TestResult, SequentialState]:
    """Run one mSPRT look and package it as a TestResult."""
    effect = mean_t - mean_c
    var = var_mean_c + var_mean_t
    new = msprt(effect, var, alpha, state)
    se = math.sqrt(var) if math.isfinite(var) else math.nan
    rel = rlo = rhi = None
    if mean_c != 0:
        rel = mean_t / mean_c - 1.0
        rlo = new.ci_low / abs(mean_c) if math.isfinite(new.ci_low) else None
        rhi = new.ci_high / abs(mean_c) if math.isfinite(new.ci_high) else None
    stat = effect / se if se and math.isfinite(se) and se > 0 else 0.0
    return (TestResult(method, n_c, n_t, mean_c, mean_t, effect, se, new.ci_low, new.ci_high,
                       rel, rlo, rhi, stat, None, new.p_value, alpha), new)


def default_tau2(mean_c: float, sd_pooled: float, mde_rel: float | None) -> float:
    """tau^2 from a relative MDE and the control mean; falls back to the pooled sd."""
    if mde_rel and mean_c:
        return tau2_from_mde(abs(mde_rel * mean_c))
    if sd_pooled > 0:
        return (0.1 * sd_pooled) ** 2
    return 1e-6


__all__ = ["SequentialState", "tau2_from_mde", "log_lambda", "cs_half_width", "msprt",
           "sequential_result", "default_tau2", "relative_interval"]
