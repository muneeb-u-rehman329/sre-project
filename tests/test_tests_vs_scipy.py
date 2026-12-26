"""Welch t, two-proportion z, Holm and Benjamini-Hochberg against SciPy / statsmodels."""
import numpy as np
import pytest
import scipy.stats as ss
from statsmodels.stats.multitest import multipletests
from statsmodels.stats.proportion import proportions_ztest as sm_ztest

from stats.multiple_testing import benjamini_hochberg, holm
from stats.ttest import RatioSummary, Summary, proportions_ztest, ratio_ztest, welch_ttest


def test_welch_matches_scipy_on_10000_cases():
    rng = np.random.default_rng(21)
    for _ in range(10_000):
        nc, nt = (int(x) for x in rng.integers(3, 400, 2))
        c = rng.normal(rng.normal(0, 2), rng.uniform(0.1, 5), nc)
        t = rng.normal(rng.normal(0, 2), rng.uniform(0.1, 5), nt)
        ours = welch_ttest(Summary.of(c), Summary.of(t))
        ref = ss.ttest_ind(t, c, equal_var=False)
        assert ours.statistic == pytest.approx(ref.statistic, rel=1e-9, abs=1e-12)
        assert ours.p_value == pytest.approx(ref.pvalue, abs=1e-8)
        assert ours.df == pytest.approx(ref.df, rel=1e-9)
        ci = ref.confidence_interval(0.95)
        assert ours.ci_low == pytest.approx(ci.low, rel=1e-7, abs=1e-9)
        assert ours.ci_high == pytest.approx(ci.high, rel=1e-7, abs=1e-9)


def test_two_proportion_z_matches_statsmodels():
    rng = np.random.default_rng(22)
    for _ in range(10_000):
        nc, nt = (int(x) for x in rng.integers(50, 50_000, 2))
        pc, pt = rng.uniform(0.01, 0.5, 2)
        sc, st = int(rng.binomial(nc, pc)), int(rng.binomial(nt, pt))
        if sc + st in (0, nc + nt):
            continue
        ours = proportions_ztest(sc, nc, st, nt)
        z, p = sm_ztest([st, sc], [nt, nc])
        assert ours.statistic == pytest.approx(z, rel=1e-9, abs=1e-12)
        assert ours.p_value == pytest.approx(p, abs=1e-10)


def _holm_by_definition(p):
    """Independent O(m^2) textbook Holm: adj(i) = max_{j <= rank(i)} min(1, (m - j + 1) p_(j))."""
    m = len(p)
    srt = sorted(p)
    out = []
    for x in p:
        rank = sorted(range(m), key=lambda k: (p[k], k)).index(list(p).index(x))
        out.append(max(min(1.0, (m - j) * srt[j]) for j in range(rank + 1)))
    return out


def test_holm_and_bh_match_reference_on_10000_cases():
    rng = np.random.default_rng(23)
    for i in range(10_000):
        m = int(rng.integers(1, 15))
        p = rng.uniform(0, 1, m) ** rng.uniform(0.5, 4)
        np.testing.assert_allclose(benjamini_hochberg(list(p)), ss.false_discovery_control(p),
                                   atol=1e-12)
        np.testing.assert_allclose(holm(list(p)), _holm_by_definition(list(p)), atol=1e-12)
        if i < 500:  # statsmodels is ~90 ms per call, so a 500-case sample
            np.testing.assert_allclose(holm(list(p)), multipletests(p, method="holm")[1], atol=1e-12)


def test_ratio_delta_method_is_calibrated():
    """Delta-method z-test on revenue/session keeps ~5% false positives."""
    rng = np.random.default_rng(24)
    hits = 0
    runs = 2000
    for _ in range(runs):
        def arm():
            sessions = rng.poisson(3, 1500) + 1
            revenue = rng.gamma(2.0, 4.0, 1500) * sessions
            return RatioSummary.of(revenue, sessions)
        hits += ratio_ztest(arm(), arm()).p_value < 0.05
    assert 0.035 < hits / runs < 0.065
