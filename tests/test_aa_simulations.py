"""A/A simulations: the evidence that the engine's error rates are honest (design 6.5)."""
import pytest

from stats import simulation as sim


@pytest.mark.parametrize("dist", ["normal", "revenue", "conversion"])
def test_1000_aa_tests_fixed_horizon_near_nominal_5_percent(dist):
    r = sim.aa_fixed(runs=1000, n_per_arm=2000, dist=dist, seed=101)
    assert r.expected_range == (37, 64) or r.expected_range[0] <= 40
    assert r.within_expected, r.to_dict(with_plots=False)


def test_peeking_inflates_naive_but_not_sequential():
    naive = sim.aa_peeking(runs=600, per_day=400, days=20, method="naive", seed=7)
    seq = sim.aa_peeking(runs=600, per_day=400, days=20, method="sequential", seed=7)
    assert naive.rate > 0.15, naive.rate          # peeking breaks the fixed test
    assert seq.rate <= 0.05 + 0.02, seq.rate        # mSPRT stays at or under alpha (MC slack)


def test_pvalues_are_uniform_under_null():
    r = sim.aa_fixed(runs=1000, n_per_arm=1000, dist="normal", seed=9)
    counts = [b["count"] for b in sim.histogram(r.pvalues, bins=10)]
    assert all(60 <= c <= 140 for c in counts), counts


def test_power_check_detects_5_percent_lift_at_expected_rate():
    r = sim.power_check(runs=400, baseline=0.10, lift=0.05, seed=3)
    lo, hi = r.expected_range
    assert lo <= r.detected <= hi, r


def test_cuped_keeps_aa_false_positive_rate():
    r = sim.cuped_aa(runs=1000, n_per_arm=1500, rho=0.6, seed=4)
    assert r.within_expected, r.to_dict(with_plots=False)


def test_srm_false_alarm_rate_about_0_1_percent():
    r = sim.srm_false_alarms(runs=10_000, users=20_000, seed=5)
    assert r["rate"] <= 0.0025, r
