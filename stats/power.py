"""Sample-size and power helpers (normal approximation, two-sided)."""

from __future__ import annotations

import math

from .distributions import norm_cdf, norm_ppf


def sample_size_per_arm(var: float, mde_abs: float, alpha: float = 0.05,
                        power: float = 0.8) -> int:
    """Users per arm to detect an absolute effect ``mde_abs`` for a metric with variance ``var``."""
    if mde_abs <= 0:
        raise ValueError("MDE must be positive")
    z = norm_ppf(1 - alpha / 2) + norm_ppf(power)
    return int(math.ceil(2.0 * var * z * z / (mde_abs * mde_abs)))


def sample_size_proportion(p: float, mde_rel: float, alpha: float = 0.05,
                           power: float = 0.8) -> int:
    return sample_size_per_arm(p * (1 - p), p * mde_rel, alpha, power)


def power_two_sample(n_per_arm: int, var: float, effect_abs: float, alpha: float = 0.05) -> float:
    if n_per_arm <= 0 or var <= 0:
        return 0.0
    se = math.sqrt(2.0 * var / n_per_arm)
    z = norm_ppf(1 - alpha / 2)
    shift = abs(effect_abs) / se
    return norm_cdf(shift - z) + norm_cdf(-shift - z)
