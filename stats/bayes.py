"""Bayesian view of an experiment (design doc section 8.2).

* Conversions: Beta-Binomial with a weak Beta(1, 1) prior. We draw 100,000
  samples from each posterior and compare them.
* Means: normal approximation. The effect delta has posterior
  N(m, s^2) with a weak N(0, prior_var) prior, giving closed forms for
  P(treatment better) and the expected loss.

Expected loss of shipping treatment = E[max(0, control - treatment)], i.e.
what we expect to give up if we ship and we are wrong.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass

import numpy as np

from .distributions import norm_cdf, norm_pdf, norm_ppf
from .ttest import Summary


@dataclass
class BayesResult:
    model: str
    prob_treatment_better: float
    expected_loss_treatment: float
    expected_loss_control: float
    effect_mean: float
    ci_low: float
    ci_high: float
    rel_effect_mean: float | None = None
    rel_ci_low: float | None = None
    rel_ci_high: float | None = None

    def decision(self, prob_threshold: float = 0.95, loss_threshold: float | None = None) -> str:
        if self.prob_treatment_better > prob_threshold:
            return "ship_treatment"
        if self.prob_treatment_better < 1.0 - prob_threshold:
            return "keep_control"
        if loss_threshold is not None and self.expected_loss_treatment < loss_threshold:
            return "ship_treatment"
        return "keep_running"

    def to_dict(self) -> dict:
        return asdict(self)


def beta_binomial(successes_c: int, n_c: int, successes_t: int, n_t: int,
                  prior_a: float = 1.0, prior_b: float = 1.0, draws: int = 100_000,
                  credible: float = 0.95, seed: int | None = None,
                  higher_is_better: bool = True) -> BayesResult:
    rng = np.random.default_rng(seed)
    c = rng.beta(successes_c + prior_a, n_c - successes_c + prior_b, size=draws)
    t = rng.beta(successes_t + prior_a, n_t - successes_t + prior_b, size=draws)
    diff = t - c
    if not higher_is_better:
        diff_good = -diff
    else:
        diff_good = diff
    lo_q, hi_q = (1 - credible) / 2, 1 - (1 - credible) / 2
    rel = t / c - 1.0
    return BayesResult(
        model="beta_binomial",
        prob_treatment_better=float((diff_good > 0).mean()),
        expected_loss_treatment=float(np.maximum(-diff_good, 0).mean()),
        expected_loss_control=float(np.maximum(diff_good, 0).mean()),
        effect_mean=float(diff.mean()),
        ci_low=float(np.quantile(diff, lo_q)),
        ci_high=float(np.quantile(diff, hi_q)),
        rel_effect_mean=float(rel.mean()),
        rel_ci_low=float(np.quantile(rel, lo_q)),
        rel_ci_high=float(np.quantile(rel, hi_q)),
    )


def _normal_loss(mu: float, sd: float) -> tuple[float, float]:
    """(E[max(0, -d)], E[max(0, d)]) for d ~ N(mu, sd^2)."""
    if sd <= 0:
        return max(0.0, -mu), max(0.0, mu)
    z = mu / sd
    loss_ship = sd * norm_pdf(z) - mu * norm_cdf(-z)
    loss_keep = sd * norm_pdf(z) + mu * norm_cdf(z)
    return loss_ship, loss_keep


def normal_means(control: Summary, treatment: Summary, prior_var: float | None = None,
                 credible: float = 0.95, higher_is_better: bool = True) -> BayesResult:
    if control.n < 2 or treatment.n < 2:
        return BayesResult("normal", 0.5, math.nan, math.nan, 0.0, -math.inf, math.inf)
    v = control.var / control.n + treatment.var / treatment.n
    d_hat = treatment.mean - control.mean
    if prior_var is None:
        # Weak prior: an effect the size of one per-user standard deviation is
        # already enormous for an online experiment.
        prior_var = max(0.5 * (control.var + treatment.var), 1e-12)
    shrink = prior_var / (prior_var + v) if v > 0 else 1.0
    mu = shrink * d_hat
    sd = math.sqrt(v * shrink) if v > 0 else 0.0
    good_mu = mu if higher_is_better else -mu
    prob = norm_cdf(good_mu / sd) if sd > 0 else (1.0 if good_mu > 0 else 0.0)
    loss_ship, loss_keep = _normal_loss(good_mu, sd)
    z = norm_ppf(1 - (1 - credible) / 2)
    rel = rlo = rhi = None
    if control.mean != 0:
        rel = mu / control.mean
        rlo = (mu - z * sd) / abs(control.mean)
        rhi = (mu + z * sd) / abs(control.mean)
    return BayesResult("normal", prob, loss_ship, loss_keep, mu, mu - z * sd, mu + z * sd,
                       rel, rlo, rhi)
