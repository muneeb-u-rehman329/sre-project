"""Our distribution functions against SciPy on 10,000 random inputs (agreement to 1e-8)."""
import numpy as np
import pytest
import scipy.stats as ss

from stats.distributions import chi2_sf, norm_cdf, norm_ppf, t_cdf, t_ppf, t_sf, t_two_sided_p

N = 10_000


def test_t_cdf_matches_scipy():
    rng = np.random.default_rng(11)
    df = np.exp(rng.uniform(0, 14, N))
    t = rng.normal(0, 4, N)
    ours = np.array([t_cdf(float(a), float(b)) for a, b in zip(t, df)])
    np.testing.assert_allclose(ours, ss.t.cdf(t, df), atol=1e-8, rtol=0)


def test_t_two_sided_p_matches_scipy():
    rng = np.random.default_rng(12)
    df = np.exp(rng.uniform(0, 12, N))
    t = rng.normal(0, 3, N)
    ours = np.array([t_two_sided_p(float(a), float(b)) for a, b in zip(t, df)])
    np.testing.assert_allclose(ours, 2 * ss.t.sf(np.abs(t), df), atol=1e-8, rtol=0)


def test_t_ppf_matches_scipy():
    rng = np.random.default_rng(13)
    for _ in range(2000):
        df = float(np.exp(rng.uniform(0, 12)))
        p = float(rng.uniform(1e-4, 1 - 1e-4))
        assert t_ppf(p, df) == pytest.approx(ss.t.ppf(p, df), rel=1e-8, abs=1e-8)


def test_chi2_and_normal_match_scipy():
    rng = np.random.default_rng(14)
    for _ in range(N):
        k = int(rng.integers(1, 40))
        x = float(rng.exponential(2 * k))
        assert abs(chi2_sf(x, k) - ss.chi2.sf(x, k)) < 1e-10
    p = rng.uniform(1e-12, 1 - 1e-12, N)
    np.testing.assert_allclose([norm_ppf(float(v)) for v in p], ss.norm.ppf(p), atol=1e-9)
    x = rng.normal(0, 3, N)
    np.testing.assert_allclose([norm_cdf(float(v)) for v in x], ss.norm.cdf(x), atol=1e-15)


def test_tiny_tail_probabilities_are_relative_accurate():
    assert chi2_sf(500, 1) == pytest.approx(ss.chi2.sf(500, 1), rel=1e-10)
    assert t_sf(40, 30) == pytest.approx(ss.t.sf(40, 30), rel=1e-8)
